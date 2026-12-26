"""Who may call each hearth.* service (auth.py's tiers): one table, every registered service, each kind of caller.

The gate is the first thing every handler does, before it reads its data: a handler called with no data either
refuses the caller (Unauthorized) or has let them through (anything else it raises after, or its answer).
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized

from custom_components.hearth import auth
from custom_components.hearth.auth import ADMIN, ADMIN_OR_SYSTEM, ADULTS, ANYONE, SYSTEM
from custom_components.hearth.const import CONF_ROLES, DOMAIN
from helpers.init import _set_up

# Every service is ADULTS unless named here
TIERS = {
    "voice_may": ADMIN_OR_SYSTEM,
    "assurance_table": ADMIN_OR_SYSTEM,
    "may_act_as": ADMIN_OR_SYSTEM,
    "tv_duck": ADMIN_OR_SYSTEM,
    "tv_duck_end": ADMIN_OR_SYSTEM,
    "get_tv_bluetooth": ADMIN,
    "adult_offer_answer": ADMIN,
    "pairing_answer": ADMIN,
    "set_play_area": ADMIN,
    "glint_ask": ADMIN,
    "kids_time": SYSTEM,
    "kid_may_control": ANYONE,
}
CALLERS = ("admin", "adult", "kid", "guest", "unmarked", "inactive_admin", "system_admin", "gone", "no_user")
ALLOWED = {
    ADULTS: {"admin", "adult", "system_admin", "no_user"},
    ADMIN_OR_SYSTEM: {"admin", "system_admin", "no_user"},
    ADMIN: {"admin"},
    SYSTEM: {"no_user"},
    ANYONE: set(CALLERS),
}


async def _callers(hass: HomeAssistant, admin) -> dict[str, str | None]:
    adult = await hass.auth.async_create_user("Alex", group_ids=["system-users"])
    kid = await hass.auth.async_create_user("Sam", group_ids=["system-users"])
    inactive = await hass.auth.async_create_user("Old admin", group_ids=["system-admin"])
    await hass.auth.async_deactivate_user(inactive)
    # The voice assistant's login (no person at all), and someone nobody has marked as an adult or a kid
    guest = await hass.auth.async_create_user("Voice guest", group_ids=["system-users"])
    unmarked = await hass.auth.async_create_user("Robin", group_ids=["system-users"])
    hass.states.async_set("person.robin", "home", {"user_id": unmarked.id})
    system = await hass.auth.async_create_system_user("Supervisor", group_ids=["system-admin"])
    hass.states.async_set("person.alex", "home", {"user_id": adult.id})
    hass.states.async_set("person.sam", "home", {"user_id": kid.id})
    entry = await _set_up(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ROLES: {"person.alex": "adult", "person.sam": "kid"}}
    )
    await hass.async_block_till_done()
    return {
        "admin": admin.id, "adult": adult.id, "kid": kid.id, "guest": guest.id, "unmarked": unmarked.id,
        "inactive_admin": inactive.id,
        "system_admin": system.id, "gone": "0" * 32, "no_user": None,
    }


async def _passes(hass: HomeAssistant, name: str, user_id: str | None) -> bool:
    service = hass.services._services[DOMAIN][name]  # noqa: SLF001 - the handler itself, before its schema
    call = ServiceCall(hass, DOMAIN, name, {}, Context(user_id=user_id))
    try:
        result = service.job.target(call)
        if inspect.isawaitable(result):
            await asyncio.wait_for(result, 5)
    except Unauthorized:
        return False
    except Exception:  # noqa: BLE001 - past the gate: what it does with no data doesn't matter here
        return True
    return True


async def test_each_service_lets_in_exactly_its_tier(hass: HomeAssistant, hass_admin_user) -> None:
    users = await _callers(hass, hass_admin_user)
    services = sorted(hass.services.async_services()[DOMAIN])
    assert set(TIERS) <= set(services), set(TIERS) - set(services)
    wrong = []
    for name in services:
        tier = TIERS.get(name, ADULTS)
        for caller in CALLERS:
            if await _passes(hass, name, users[caller]) != (caller in ALLOWED[tier]):
                wrong.append(f"{name} ({tier}): {caller}")
    assert not wrong, "\n".join(wrong)


async def test_an_unknown_tier_is_refused_at_registration(hass: HomeAssistant) -> None:
    with pytest.raises(ValueError):
        auth.register_service(hass, DOMAIN, "nothing", lambda call: None, tier="everyone")
    with pytest.raises(ValueError):
        await auth.async_check_tier(hass, Context(), "everyone")


# Probes (hardened-components: auth.py)


async def test_a_deactivated_adult_is_refused_and_the_role_alone_never_lets_in(
    hass: HomeAssistant, hass_admin_user
) -> None:
    users = await _callers(hass, hass_admin_user)
    hub = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data
    adult = await hass.auth.async_get_user(users["adult"])
    assert auth.is_adult_user(hass, hub, adult)
    await hass.auth.async_deactivate_user(adult)
    assert not auth.is_adult_user(hass, hub, adult)
    with pytest.raises(Unauthorized):
        await auth.async_check_tier(hass, Context(user_id=adult.id), ADULTS)
    # A role on a person with no user, or someone else's user, lets nobody in
    other = await hass.auth.async_create_user("Robin", group_ids=["system-users"])
    hass.states.async_set("person.alex", "home", {"user_id": None})
    assert not auth.is_adult_user(hass, hub, other)
    hass.states.async_set("person.alex", "home", {"user_id": users["kid"]})
    assert not auth.is_adult_user(hass, hub, other)


async def test_a_role_kept_after_its_person_is_renamed_lets_nobody_in(hass: HomeAssistant, hass_admin_user) -> None:
    users = await _callers(hass, hass_admin_user)
    hub = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data
    adult = await hass.auth.async_get_user(users["adult"])
    hass.states.async_remove("person.alex")
    hass.states.async_set("person.alex_r", "home", {"user_id": adult.id})
    assert not auth.is_adult_user(hass, hub, adult)


async def test_the_websocket_gate_refuses_a_deactivated_adult(hass: HomeAssistant, hass_admin_user) -> None:
    from unittest.mock import MagicMock

    users = await _callers(hass, hass_admin_user)
    adult = await hass.auth.async_get_user(users["adult"])
    ran = []
    handler = auth.ws_adults_only(lambda hass, connection, msg: ran.append(msg["id"]))
    connection = MagicMock(user=adult, refresh_token_id=None)
    handler(hass, connection, {"id": 1})
    await hass.auth.async_deactivate_user(adult)
    handler(hass, connection, {"id": 2})
    assert ran == [1]
    connection.send_error.assert_called_once()
