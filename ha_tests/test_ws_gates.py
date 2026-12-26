"""Every Hearth websocket command, called by a login that isn't an adult's: only the ones about the caller answer."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from helpers.people import _household_with_sam

# About the caller's own person only; a login with no person gets not_found
OWN = {"hearth/ask", "hearth/me", "hearth/me/subscribe"}
SAM, ROBIN, ALEX = "person.sam", "person.robin", "person.alex"


def _filled(schema) -> dict:
    """What the command must have, with something in each field: the gate comes before any of it is looked at."""
    given = {"person": ROBIN, "people": [ROBIN], "device_id": "phone1", "minutes": 15, "group": "games"}
    fields = getattr(schema, "schema", schema)
    if not isinstance(fields, dict):
        return {}
    names = {getattr(k, "schema", k): k for k in fields}
    return {n: given.get(n, "x") for n, k in names.items() if n not in ("id", "type") and (isinstance(k, vol.Required) or n in given)}


async def _house(hass: HomeAssistant, client: ClientSessionGenerator):
    await _household_with_sam(hass, client)
    for person, name in ((ROBIN, "Robin"), (ALEX, "Alex")):
        hass.states.async_set(person, "home", {"friendly_name": name})
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await _roles(hass, {SAM: "kid", ROBIN: "kid", ALEX: "adult"})
    return entry


async def _roles(hass: HomeAssistant, roles: dict[str, str]) -> None:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "roles": roles})
    await hass.async_block_till_done()


def _connection(user, sent: list) -> MagicMock:
    connection = MagicMock()
    connection.user, connection.subscriptions = user, {}
    connection.context = lambda msg: Context(user_id=user.id)
    connection.send_error = lambda _id, code, _message, **_kw: sent.append(("error", code))
    connection.send_result = lambda _id, result=None: sent.append(("result", result))
    connection.send_message = lambda message: sent.append(("message", message))
    return connection


@pytest.mark.parametrize("who", ["kid", "guest", "unmarked", "inactive_adult"])
async def test_a_login_that_isn_t_an_adult_s_gets_only_its_own(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth: ClientSessionGenerator, who: str
) -> None:
    await _house(hass, hass_client_no_auth)
    user = await hass.auth.async_create_user(who, group_ids=["system-users"])
    assert not user.is_admin  # the first login ever made is the owner: hass_admin_user
    person = {"kid": SAM, "unmarked": "person.someone", "inactive_adult": ALEX}.get(who)
    if person:
        hass.states.async_set(person, "home", {"user_id": user.id})
    if who == "inactive_adult":
        await hass.auth.async_deactivate_user(user)
    commands = {n: c for n, c in hass.data[websocket_api.DOMAIN].items() if n.startswith("hearth/")}
    assert len(commands) > 40 and OWN <= set(commands)
    answered = set()
    for name, (handler, schema) in commands.items():
        sent: list = []
        connection = _connection(user, sent)
        try:
            handler(hass, connection, {"id": 1, "type": name, **_filled(schema)})
            await hass.async_block_till_done()
        except Unauthorized:
            continue
        finally:
            for unsubscribe in connection.subscriptions.values():
                unsubscribe()
        if ("error", websocket_api.ERR_UNAUTHORIZED) not in sent:
            answered.add(name)
            assert ROBIN not in str(sent) and ALEX not in str(sent) or who == "inactive_adult", name
        else:
            assert not [s for s in sent if s[0] != "error"], name
    assert answered == OWN


async def test_the_household_isn_t_sent_to_someone_no_longer_an_adult(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _house(hass, hass_client_no_auth)
    user = await hass.auth.async_create_user("Alex", group_ids=["system-users"])
    hass.states.async_set(ALEX, "home", {"friendly_name": "Alex", "user_id": user.id})
    sent: list = []
    handler, _schema = hass.data[websocket_api.DOMAIN]["hearth/household/subscribe"]
    handler(hass, _connection(user, sent), {"id": 1, "type": "hearth/household/subscribe"})

    async def bonus(minutes: int) -> int:
        """The messages a change brings."""
        before = len(sent)
        await hass.services.async_call(DOMAIN, "add_bonus", {"person": SAM, "group": "games", "minutes": minutes}, blocking=True)
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        return len(sent) - before

    assert await bonus(10) >= 1
    await _roles(hass, {SAM: "kid", ROBIN: "kid", ALEX: "kid"})
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert await bonus(20) == 0
    # An adult again: it goes on
    await _roles(hass, {SAM: "kid", ROBIN: "kid", ALEX: "adult"})
    assert await bonus(30) >= 1
