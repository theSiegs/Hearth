"""What Hearth gives Mantel (mantel.py, docs/home-assistant-integration.md, Mantel): the Parent PIN check as an
in-process signal (the panel path's check and lockout, never a service, never the PIN in a log, answer or exception),
hearth.kids_time and its event (userless only), the hand-off option (Hearth dormant for the panels, their store
kept), Mantel's panels as another kind of device, their logins never offered as an adult, and the role labels taken
off when Hearth is deleted."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import adult_offer, async_remove_config_entry_device, mantel, parent_pin
from custom_components.hearth.const import DOMAIN, KIND_MOBILE, KIND_PANEL, KIND_TV
from custom_components.hearth.hub import pin_lockout
from test_glint_panel import _displays  # noqa: F401 - the panels' login, autouse
from test_glint_panel import PANEL_ID, PIN, _device, _household, _pair_panel

KEY = f"panel:{PANEL_ID}"
WRONG = "0000"


def _entry(hass: HomeAssistant):
    return hass.config_entries.async_entries(DOMAIN)[0]


async def _options(hass: HomeAssistant, **changes) -> None:
    entry = _entry(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, **changes})
    await hass.async_block_till_done()


async def _with_pin(hass: HomeAssistant) -> None:
    await _options(
        hass, roles={"person.alex": "adult"}, **{parent_pin.CONF_PARENT_PINS: {"person.alex": parent_pin.make(PIN)}}
    )


async def _check(hass: HomeAssistant, key, pin) -> dict:
    """Mantel's side: the signal with a future of its own, answered within 5 s."""
    future = hass.loop.create_future()
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, key, pin, future)
    return await asyncio.wait_for(future, 5)


# The Parent PIN check


async def test_the_pin_check_names_the_adult_or_says_wrong_and_is_no_service(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    await _household(hass, hass_client_no_auth)
    assert await _check(hass, KEY, PIN) == {"error": "no_pin"}
    await _with_pin(hass)
    right = await _check(hass, KEY, PIN)
    assert right["person"] == "person.alex" and set(right) == {"person", "step_up_token"}
    assert await _check(hass, KEY, WRONG) == {"error": "wrong_pin", "retry_in": 0}
    # No service takes a PIN: its data would be a call_service event the recorder keeps
    assert not hass.services.has_service(DOMAIN, "check_parent_pin")
    assert PIN not in caplog.text


async def test_the_pin_check_shares_the_panel_s_lockout_both_ways(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_ws_client, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    _entry_, client = await _household(hass, hass_client_no_auth)
    body = await _pair_panel(hass, client, area_id="kitchen")
    await _with_pin(hass)
    ws = await hass_ws_client(hass, access_token=body["ha_token"])
    for n in range(parent_pin.FREE_TRIES):
        await ws.send_json(
            {"id": n + 1, "type": "hearth/panel/verify_pin", "device_id": PANEL_ID, "secret": body["secret"],
             "pin": WRONG}
        )
        assert (await ws.receive_json())["error"]["code"] == "wrong_pin"
    # The guesses on the panel's socket locked out the key Mantel asks with
    locked = await _check(hass, KEY, PIN)
    assert locked["error"] == "locked_out" and locked["retry_in"] > 0
    # ...and the signal's guesses count in the panel's lockout
    pin_lockout(hass, KEY).locked_until = None
    wrong = await _check(hass, KEY, WRONG)
    assert wrong["error"] == "wrong_pin" and wrong["retry_in"] > 0
    await ws.send_json(
        {"id": 99, "type": "hearth/panel/verify_pin", "device_id": PANEL_ID, "secret": body["secret"], "pin": PIN}
    )
    assert (await ws.receive_json())["error"]["code"] == "locked_out"
    # Never a TV's or a phone's lockout
    assert pin_lockout(hass, PANEL_ID).failures == 0
    # Hearth logs neither PIN (Home Assistant's own websocket debug log shows what the panel's socket sent)
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.hearth")]
    assert not any(PIN in m or WRONG in m for m in ours)


async def test_the_pin_check_refuses_odd_keys_and_pins_unchecked(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _household(hass, hass_client_no_auth)
    await _with_pin(hass)
    bad = {"error": "bad_request", "retry_in": 0}
    # A TV's or a phone's key (their lockout), a bare prefix, too long, not a string
    for key in (PANEL_ID, "tv-0123456789abcdef", "panel:", "panel:" + "x" * 200, None, 7):
        assert await _check(hass, key, PIN) == bad, key
    for pin in (None, 4826, ["4826"], "1" * 33):
        assert await _check(hass, KEY, pin) == bad, pin
    assert pin_lockout(hass, PANEL_ID).failures == 0
    assert pin_lockout(hass, KEY).failures == 0


async def test_a_future_already_done_or_cancelled_is_skipped(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _household(hass, hass_client_no_auth)
    await _with_pin(hass)
    # Cancelled before Hearth saw it
    gone = hass.loop.create_future()
    gone.cancel()
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, PIN, gone)
    await hass.async_block_till_done()
    assert gone.cancelled()
    assert pin_lockout(hass, KEY).failures == 0
    # Cancelled while the PIN was being checked (Mantel gave up after 5 s): no InvalidStateError, the check still counts
    slow = hass.loop.create_future()
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, WRONG, slow)
    slow.cancel()
    assert pin_lockout(hass, KEY).checking == 1
    # The check is a background task with the hash in the executor, which async_block_till_done doesn't wait for
    # by itself: waited for by name, or the test moves on (and may end) before the check reaches the cancelled future
    await hass.async_block_till_done(wait_background_tasks=True)
    assert slow.cancelled()
    assert pin_lockout(hass, KEY).checking == 0
    assert pin_lockout(hass, KEY).failures == 1
    # One already answered
    done = hass.loop.create_future()
    done.set_result({"mine": True})
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, PIN, done)
    await hass.async_block_till_done()
    assert done.result() == {"mine": True}
    # Not a future at all: nothing (and nothing raised)
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, PIN, None)
    await hass.async_block_till_done()


async def test_a_failed_check_is_an_answer_never_an_exception_or_a_log_of_the_pin(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    await _household(hass, hass_client_no_auth)
    await _with_pin(hass)

    async def broken(_hass, _hub, _key, pin):
        raise RuntimeError(f"check of {pin} broke")

    with patch.object(mantel, "async_verify_parent_pin", broken):
        future = hass.loop.create_future()
        async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, PIN, future)
        answer = await asyncio.wait_for(future, 5)
    assert answer == {"error": "unavailable", "retry_in": 0}
    assert future.exception() is None
    assert PIN not in caplog.text


async def test_nothing_answers_while_hearth_isn_t_loaded(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    entry, _client = await _household(hass, hass_client_no_auth)
    await _with_pin(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    future = hass.loop.create_future()
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, KEY, PIN, future)
    await hass.async_block_till_done()
    # The caller times out and takes that as unavailable
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(future, 0.05)


# Kids' time


async def test_kids_time_is_the_kids_document_for_userless_calls_only(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    from custom_components.hearth.kid_time import kids_document

    await _household(hass, hass_client_no_auth)
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    await _options(hass, roles={"person.alex": "adult", "person.sam": "kid"})
    answer = await hass.services.async_call(DOMAIN, "kids_time", {}, blocking=True, return_response=True)
    expected = kids_document(_entry(hass).runtime_data.household)
    assert answer["version"] == expected["version"] and answer["kids"] == expected["kids"]
    assert [k["person"] for k in answer["kids"]] == ["person.sam"]
    # A signed-in user's call is refused, an administrator's too
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "kids_time", {}, blocking=True, return_response=True, context=Context(user_id=hass_admin_user.id)
        )


async def test_kids_time_changed_fires_when_the_version_changes_only(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    from custom_components.hearth.kid_time import kids_document

    await _household(hass, hass_client_no_auth)
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    await _options(hass, roles={"person.alex": "adult", "person.sam": "kid"})
    fired = []
    hass.bus.async_listen(mantel.EVENT_KIDS_TIME_CHANGED, lambda e: fired.append(e.data))
    household = _entry(hass).runtime_data.household
    household.recompute()
    await hass.async_block_till_done()
    # The first recompute after a load fires once, so a reader catches up after a reload
    assert len(fired) <= 1
    fired.clear()
    household.recompute()
    await hass.async_block_till_done()
    # Nothing changed for a kid: no event
    assert fired == []
    await hass.services.async_call(
        DOMAIN, "add_bonus", {"person": "person.sam", "minutes": 15}, blocking=True
    )
    await hass.async_block_till_done()
    assert fired == [{"version": kids_document(household)["version"]}]
    assert len(fired[0]["version"]) == 16


# The hand-off: Hearth dormant for the panels


async def test_handed_to_mantel_hearth_serves_no_panel_and_keeps_their_store(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_ws_client, hass_storage
) -> None:
    entry, client = await _household(hass, hass_client_no_auth)
    await _pair_panel(hass, client, area_id="kitchen")
    device = _device(hass)
    panel_entities = [
        e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.unique_id.startswith("panel_")
    ]
    assert panel_entities
    await _options(hass, **{mantel.CONF_PANELS_BY_MANTEL: True})
    hub = _entry(hass).runtime_data
    assert hub.glint_panel is None and KIND_PANEL not in hub.pairing_kinds
    # No panel entity is loaded (Mantel moves them while unloaded)
    for entity_id in panel_entities:
        assert hass.states.get(entity_id) is None or hass.states.get(entity_id).state == "unavailable"
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "hearth/config"})
    assert (await ws.receive_json())["result"]["panel_hellos"] == []
    await ws.send_json({"id": 2, "type": "hearth/panel_hello", "device_id": PANEL_ID, "answer": "deny"})
    assert (await ws.receive_json())["error"]["code"] == "not_set_up"
    # Deleting a panel device or Hearth itself never touches the panels' store: Mantel adopts them from it
    assert not await async_remove_config_entry_device(hass, entry, device)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert PANEL_ID in hass_storage["hearth.panels"]["data"]["panels"]


async def test_a_run_that_starts_dormant_registers_no_panel_command_or_service(
    hass: HomeAssistant, hass_ws_client
) -> None:
    from homeassistant.setup import async_setup_component

    from custom_components.hearth.limits import CONF_POOLS, POOLS_VERSION

    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(
        domain=DOMAIN, title="Home", data={"name": "Home"},
        options={CONF_POOLS: POOLS_VERSION, mantel.CONF_PANELS_BY_MANTEL: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.glint_panel is None
    assert not hass.services.has_service(DOMAIN, "set_panel")
    assert hass.services.has_service(DOMAIN, "kids_time")
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "hearth/panel/subscribe", "device_id": PANEL_ID, "secret": "x"})
    assert (await ws.receive_json())["error"]["code"] == "unknown_command"
    # Turned off again: Hearth serves the panels, and registers their commands then
    hass.config_entries.async_update_entry(entry, options={**entry.options, mantel.CONF_PANELS_BY_MANTEL: False})
    await hass.async_block_till_done()
    assert entry.runtime_data.glint_panel is not None
    assert hass.services.has_service(DOMAIN, "set_panel")


async def test_the_option_is_offered_only_once_mantel_is_installed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    entry, _client = await _household(hass, hass_client_no_auth)
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert "panels_by_mantel" not in menu["menu_options"]
    MockConfigEntry(domain=mantel.MANTEL, title="Mantel").add_to_hass(hass)
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert "panels_by_mantel" in menu["menu_options"]
    form = await hass.config_entries.options.async_configure(menu["flow_id"], {"next_step_id": "panels_by_mantel"})
    assert form["type"] is FlowResultType.FORM
    done = await hass.config_entries.options.async_configure(form["flow_id"], {"enabled": True})
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert _entry(hass).options[mantel.CONF_PANELS_BY_MANTEL] is True


# Mantel's panels: another kind of device, and their logins never an adult


async def test_a_mantel_panel_s_id_is_never_a_tv_s_or_a_phone_s(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _household(hass, hass_client_no_auth)
    hub = _entry(hass).runtime_data
    other = MockConfigEntry(domain=mantel.MANTEL, title="Mantel")
    other.add_to_hass(hass)
    assert not hub.owned_by_another_kind(PANEL_ID, KIND_TV)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(mantel.MANTEL, f"panel:{PANEL_ID}")}, name="Hall panel"
    )
    for kind in (KIND_TV, KIND_MOBILE, KIND_PANEL):
        assert hub.owned_by_another_kind(PANEL_ID, kind)


async def test_mantel_s_panel_logins_are_never_offered_as_an_adult(hass: HomeAssistant) -> None:
    from test_adult_offer import _household as _with_jordan
    from test_adult_offer import _long_lived

    _alex, jordan, _sent = await _with_jordan(hass)
    hub = _entry(hass).runtime_data
    other = MockConfigEntry(domain=mantel.MANTEL, title="Mantel", options={"panel_logins": [jordan.id]})
    other.add_to_hass(hass)
    # Not before the hand-off: Hearth serves the panels then
    assert adult_offer.device_login(hass, hub, jordan) is None
    await _options(hass, **{mantel.CONF_PANELS_BY_MANTEL: True})
    hub = _entry(hass).runtime_data
    assert adult_offer.device_login(hass, hub, jordan) == "a Glint Panel"
    assert adult_offer.qualifying_person(hass, hub, jordan) is None
    # A token named as one of Mantel's panel devices
    hass.config_entries.async_update_entry(other, options={})
    assert adult_offer.device_login(hass, hub, jordan) is None
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(mantel.MANTEL, f"panel:{PANEL_ID}")}, name="Hall panel"
    )
    await _long_lived(hass, jordan, "hall panel")
    assert adult_offer.device_login(hass, hub, jordan) == "Hall panel"


# Deleting Hearth takes its role labels off


async def test_deleting_hearth_takes_the_role_labels_off_the_people_only(hass: HomeAssistant) -> None:
    from test_init import _set_up

    entities = er.async_get(hass)
    alex = entities.async_get_or_create("person", "person", "alex", suggested_object_id="alex").entity_id
    sam = entities.async_get_or_create("person", "person", "sam", suggested_object_id="sam").entity_id
    lamp = entities.async_get_or_create("light", "demo", "lamp", suggested_object_id="lamp").entity_id
    labels = lr.async_get(hass)
    other = labels.async_create("Basement").label_id
    entry = await _set_up(hass)
    await _options(hass, roles={alex: "adult", sam: "kid"})
    entities.async_update_entity(sam, labels={"kid", other})
    # Someone else uses the kid label on a light: that label stays
    entities.async_update_entity(lamp, labels={"kid"})
    await hass.async_block_till_done()

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert set(entities.async_get(alex).labels) == set()
    assert set(entities.async_get(sam).labels) == {other}
    assert set(entities.async_get(lamp).labels) == {"kid"}
    assert labels.async_get_label("adult") is None
    assert labels.async_get_label("kid") is not None and labels.async_get_label(other) is not None
