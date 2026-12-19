"""What Hearth gives Mantel (mantel.py, docs/home-assistant-integration.md, Mantel): the Parent PIN check as an
in-process signal (the check and lockout Hearth's panel path used, never a service, never the PIN in a log, answer or
exception), hearth.kids_time and its event (userless only), the permanent hand-off (Hearth serves no panel whatever an
old entry's options say; its old panel store and panel devices go once Mantel has every panel, never before), Mantel's
panels as another kind of device, their logins never offered as an adult, and the role labels taken off when Hearth is
deleted."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import adult_offer, async_remove_config_entry_device, mantel, parent_pin
from custom_components.hearth.const import DOMAIN, KIND_MOBILE, KIND_PANEL, KIND_TV
from custom_components.hearth.hub import pin_lockout
from helpers.init import _set_up

PANEL_ID = "panel-0123456789ab"
OTHER_ID = "panel-ba9876543210"
PIN = "4826"
KEY = f"panel:{PANEL_ID}"
WRONG = "0000"


async def _household(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator):
    entry = await _set_up(hass)
    ar.async_get(hass).async_create("Kitchen")
    hass.states.async_set("person.alex", "home", {"friendly_name": "Alex"})
    return entry, await hass_client_no_auth()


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


async def test_the_pin_check_keeps_the_panel_s_lockout_and_logs_no_pin(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    await _household(hass, hass_client_no_auth)
    await _with_pin(hass)
    for _ in range(parent_pin.FREE_TRIES):
        assert (await _check(hass, KEY, WRONG))["error"] == "wrong_pin"
    # The free tries are used: the panel's key is locked out, even for the right PIN
    locked = await _check(hass, KEY, PIN)
    assert locked["error"] == "locked_out" and locked["retry_in"] > 0
    # Once the lockout ends a wrong PIN says how long the next one waits
    pin_lockout(hass, KEY).locked_until = None
    wrong = await _check(hass, KEY, WRONG)
    assert wrong["error"] == "wrong_pin" and wrong["retry_in"] > 0
    # Another panel's key, and a TV's or a phone's lockout, are untouched
    passed = await _check(hass, f"panel:{OTHER_ID}", PIN)
    # A passed check answers a one-use step-up token for hearth.may_act_as (act_as.py)
    assert set(passed) == {"person", "step_up_token"} and passed["person"] == "person.alex"
    assert pin_lockout(hass, PANEL_ID).failures == 0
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
    # On a busy machine (the overnight lab) the check can answer before the cancel: then the cancel doesn't take
    gave_up = slow.cancel()
    # Mid-check the counters depend on how far the background task got (it starts eagerly on some Home Assistant
    # versions, and counts the failure before it lets go of the check): only never more than the one check
    await asyncio.sleep(0)
    lock = pin_lockout(hass, KEY)
    assert lock.checking in (0, 1) and lock.failures in (0, 1)
    # The check is a background task with the hash in the executor, which async_block_till_done doesn't wait for
    # by itself: waited for by name, or the test moves on (and may end) before the check reaches the cancelled future
    await hass.async_block_till_done(wait_background_tasks=True)
    if gave_up:
        assert slow.cancelled()
    else:
        assert slow.result() == {"error": "wrong_pin", "retry_in": 0}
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


# The hand-off is permanent: Hearth serves no panel


def _old_store(hass_storage, *panel_ids: str) -> None:
    """Hearth's old panel store, as its panel code left it."""
    hass_storage[mantel.PANELS_STORE] = {
        "version": 1, "minor_version": 1, "key": mantel.PANELS_STORE,
        "data": {"panels": {p: {"name": "Hall panel", "secret_hash": "0" * 64} for p in panel_ids}, "house": {}},
    }


def _hearth_entry(hass: HomeAssistant, **options) -> MockConfigEntry:
    """A household from before: a panel among its devices, and the hand-off option as it was stored (off)."""
    from custom_components.hearth.limits import CONF_POOLS, POOLS_VERSION

    entry = MockConfigEntry(
        domain=DOMAIN, title="Home",
        data={"name": "Home", "devices": {OTHER_ID: {"name": "Old panel", "kind": KIND_PANEL, "secret_hash": "0" * 64}}},
        options={CONF_POOLS: POOLS_VERSION, "panels_by_mantel": False, **options},
    )
    entry.add_to_hass(hass)
    return entry


def _hearth_panel_device(hass: HomeAssistant, entry, device_id: str = PANEL_ID) -> dr.DeviceEntry:
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"panel:{device_id}")}, name="Hall panel"
    )


def _mantel_panel(hass: HomeAssistant, device_id: str = PANEL_ID) -> None:
    other = hass.config_entries.async_entries(mantel.MANTEL)
    if not other:
        other = [MockConfigEntry(domain=mantel.MANTEL, title="Mantel")]
        other[0].add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other[0].entry_id, identifiers={(mantel.MANTEL, f"panel:{device_id}")}, name="Hall panel"
    )


async def test_hearth_serves_no_panel_whatever_old_options_say(
    hass: HomeAssistant, hass_ws_client, hass_client_no_auth: ClientSessionGenerator
) -> None:
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    MockConfigEntry(domain=mantel.MANTEL, title="Mantel").add_to_hass(hass)
    entry = _hearth_entry(hass)
    # A panel kind device in the entry and the option stored off: setup still works
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hub = entry.runtime_data
    assert hub.pairing_kinds == {} and not hasattr(hub, "glint_panel")
    for service in ("set_panel", "set_panel_defaults", "get_panel", "change_panel_start", "undo_panel_start"):
        assert not hass.services.has_service(DOMAIN, service)
    assert hass.services.has_service(DOMAIN, "kids_time")
    ws = await hass_ws_client(hass)
    for n, command in enumerate(("hearth/panel/subscribe", "hearth/panel/hello", "hearth/panel_hello"), start=1):
        await ws.send_json({"id": n, "type": command, "device_id": PANEL_ID, "secret": "x", "answer": "deny"})
        assert (await ws.receive_json())["error"]["code"] == "unknown_command", command
    await ws.send_json({"id": 9, "type": "hearth/config"})
    config = (await ws.receive_json())["result"]
    assert "panel_hellos" not in config and "panels_offline" not in config
    # No panel entity of Hearth's
    assert not [
        e for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id) if e.unique_id.startswith("panel_")
    ]
    # Configure has no hand-off any more, with Mantel installed too
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert "panels_by_mantel" not in menu["menu_options"]
    # A panel that asks to pair here is told to say hello (to Mantel) instead
    client = await hass_client_no_auth()
    answer = await client.post(
        "/api/hearth/pair",
        json={"device_id": PANEL_ID, "kind": "panel", "name": "panel", "nonce": "p" * 40, "version": "1"},
    )
    assert answer.status == 410 and (await answer.json())["error"] == "use_hello"


async def test_the_old_panel_store_and_devices_go_once_mantel_has_every_panel(
    hass: HomeAssistant, hass_storage
) -> None:
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    _old_store(hass_storage, PANEL_ID, OTHER_ID)
    entry = _hearth_entry(hass)
    stray = _hearth_panel_device(hass, entry, "panel-left-behind")
    _mantel_panel(hass, PANEL_ID)
    _mantel_panel(hass, OTHER_ID)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert mantel.PANELS_STORE not in hass_storage
    assert dr.async_get(hass).async_get(stray.id) is None
    # Mantel's own panel devices stay
    assert mantel.mantel_panel_id(hass, PANEL_ID) and mantel.mantel_panel_id(hass, OTHER_ID)
    # Once a run: a reload doesn't look again (and a store that's gone needs nothing)
    with patch.object(mantel, "Store") as store:
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    store.assert_not_called()


async def test_the_old_panel_store_stays_while_mantel_lacks_a_panel(
    hass: HomeAssistant, hass_storage, caplog
) -> None:
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    _old_store(hass_storage, PANEL_ID, OTHER_ID)
    entry = _hearth_entry(hass)
    device = _hearth_panel_device(hass, entry, OTHER_ID)
    _mantel_panel(hass, PANEL_ID)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # OTHER_ID isn't Mantel's yet: its store and its device wait for Mantel to adopt them
    assert set(hass_storage[mantel.PANELS_STORE]["data"]["panels"]) == {PANEL_ID, OTHER_ID}
    assert dr.async_get(hass).async_get(device.id) is not None
    assert "aren't Mantel's yet" in caplog.text
    # The device can be deleted by hand (Hearth serves no panel), and that never touches the store; nor does deleting
    # Hearth
    assert await async_remove_config_entry_device(hass, entry, device)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert set(hass_storage[mantel.PANELS_STORE]["data"]["panels"]) == {PANEL_ID, OTHER_ID}


async def test_an_unreadable_old_store_never_stops_setup(hass: HomeAssistant) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    entry = _hearth_entry(hass)
    broken = MagicMock()
    broken.return_value.async_load = AsyncMock(side_effect=ValueError("broken"))
    with patch.object(mantel, "Store", broken):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.runtime_data is not None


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
    assert adult_offer.device_login(hass, hub, jordan) is None
    other = MockConfigEntry(domain=mantel.MANTEL, title="Mantel", options={"panel_logins": [jordan.id]})
    other.add_to_hass(hass)
    assert adult_offer.device_login(hass, hub, jordan) == "a Glint Panel"
    assert adult_offer.qualifying_person(hass, hub, jordan) is None
    # Mantel's options cleared, or Mantel taken out: a login once seen as a panel's stays a device's
    hass.config_entries.async_update_entry(other, options={})
    assert adult_offer.device_login(hass, hub, jordan) == "a Glint Panel"
    assert await hass.config_entries.async_remove(other.entry_id)
    assert adult_offer.qualifying_person(hass, hub, jordan) is None
    await hub.adult_offers.async_flush()
    hub.adult_offers.panels = []
    await hub.adult_offers.async_load()
    assert adult_offer.device_login(hass, hub, jordan) == "a Glint Panel"  # kept across a restart
    # A token named as one of Mantel's panel devices (a household that never saw that panel's login)
    hub.adult_offers.panels = []
    other = MockConfigEntry(domain=mantel.MANTEL, title="Mantel", options={})
    other.add_to_hass(hass)
    assert adult_offer.device_login(hass, hub, jordan) is None
    dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={(mantel.MANTEL, f"panel:{PANEL_ID}")}, name="Hall panel"
    )
    await _long_lived(hass, jordan, "hall panel")
    assert adult_offer.device_login(hass, hub, jordan) == "Hall panel"


# Deleting Hearth takes its role labels off


async def test_deleting_hearth_takes_the_role_labels_off_the_people_only(hass: HomeAssistant) -> None:
    from helpers.init import _set_up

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
