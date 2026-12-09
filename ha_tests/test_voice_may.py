"""hearth.voice_may (voice_may.py, docs/home-assistant-integration.md, Voice may): each role at each risk, a login
skipping the confidence floor, a weak or missing identity falling back to the most restrictive role at home, voice
is permission off and on, screen time for a kid, the stricter risk class winning, who may call it, the event and the
log line, and that it never changes anything."""

from __future__ import annotations

import logging

import pytest
import voluptuous as vol

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.hearth import voice_may
from custom_components.hearth.const import CONF_ROLES, DOMAIN
from test_init import _set_up

ALEX, SAM, JO = "person.alex", "person.sam", "person.jo"
ALEX_USER = "alex-user-id"
LOW, MEDIUM, HIGH = "light.turn_on", "climate.set_temperature", "alarm_control_panel.alarm_disarm"


async def _hearth(hass: HomeAssistant, *, home=(ALEX, SAM, JO), voice=None, alex_user=ALEX_USER) -> None:
    for person in (ALEX, SAM, JO):
        attrs = {"friendly_name": person.split(".")[1].title()}
        if person == ALEX and alex_user:
            attrs["user_id"] = alex_user
        hass.states.async_set(person, "home" if person in home else "not_home", attrs)
    entry = await _set_up(hass)
    options = {**entry.options, CONF_ROLES: {ALEX: "adult", SAM: "kid"}}
    if voice is not None:
        options[voice_may.CONF_VOICE] = voice
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()


def _everyone_on(**extra) -> dict:
    return {"people": {p: {"voice_is_permission": True} for p in (ALEX, SAM, JO)}, **extra}


async def _ask(hass: HomeAssistant, context: Context | None = None, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN, voice_may.SERVICE_VOICE_MAY, data, blocking=True, return_response=True, context=context
    )


def _answer(response: dict) -> tuple:
    return response["allowed"], response["step_up"]


@pytest.mark.parametrize(
    ("person", "role", "expected"),
    [
        (ALEX, "adult", [(True, None), (True, None), (False, "confirm")]),
        (SAM, "kid", [(True, None), (True, None), (False, None)]),
        (JO, "guest", [(True, None), (False, None), (False, None)]),
        (None, "guest", [(True, None), (False, None), (False, None)]),
    ],
)
async def test_each_role_at_each_risk(hass: HomeAssistant, person, role, expected) -> None:
    # Nobody home: a missing person falls back to guest; everyone's voice is permission, so the role decides
    await _hearth(hass, home=(), voice=_everyone_on())
    for action, risk, want in zip((LOW, MEDIUM, HIGH), ("low", "medium", "high"), expected):
        response = await _ask(hass, person=person, source="login", action=action)
        assert _answer(response) == want, (person, action)
        assert response["role"] == role and response["risk"] == risk and response["mode"] == "log_only"
        assert response["would_allow"] is want[0]


async def test_a_login_skips_the_floor_and_a_voice_id_needs_it(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(), voice=_everyone_on())
    login = await _ask(hass, person=ALEX, source="login", confidence=0.1, action=MEDIUM)
    assert login["allowed"] and login["role"] == "adult" and login["run_as_user_id"] == ALEX_USER
    low = await _ask(hass, person=ALEX, confidence=0.5, action=MEDIUM)
    assert not low["allowed"] and low["role"] == "guest" and low["reason"] == "below_threshold"
    assert low["run_as_user_id"] is None
    # The default source is a voice id; the floor follows the risk (medium 0.8, high 0.9)
    assert (await _ask(hass, person=ALEX, confidence=0.8, action=MEDIUM))["allowed"]
    high = await _ask(hass, person=ALEX, confidence=0.85, action=HIGH)
    assert high["reason"] == "below_threshold" and high["step_up"] is None
    assert (await _ask(hass, person=ALEX, confidence=0.9, action=HIGH))["step_up"] == "confirm"
    # No confidence is below any floor
    assert (await _ask(hass, person=ALEX, action=LOW))["reason"] == "below_threshold"


async def test_a_person_s_own_floor(hass: HomeAssistant) -> None:
    voice = _everyone_on()
    voice["people"][ALEX]["floor"] = 0.5
    voice["people"][SAM]["floor"] = {"low": 0.99}
    voice["floors"] = {"medium": 0.7, "high": "lots"}
    await _hearth(hass, home=(), voice=voice)
    assert (await _ask(hass, person=ALEX, confidence=0.55, action=HIGH))["step_up"] == "confirm"
    assert (await _ask(hass, person=SAM, confidence=0.9, action=LOW))["reason"] == "below_threshold"
    # The household's medium floor is 0.7 now; a malformed high one stays 0.9
    assert (await _ask(hass, person=SAM, confidence=0.75, action=MEDIUM))["reason"] == "allowed"
    assert (await _ask(hass, person=SAM, confidence=0.85, action=HIGH))["reason"] == "below_threshold"


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"person": None, "confidence": 0.99}, "unknown_speaker"),
        ({}, "unknown_speaker"),
        ({"person": ALEX, "source": "room_owner", "confidence": 0.99}, "weak_source"),
        ({"person": ALEX, "source": "none"}, "weak_source"),
        ({"person": ALEX, "confidence": 0.3}, "below_threshold"),
        ({"person": None, "source": "login"}, "unknown_speaker"),
    ],
)
async def test_no_identity_is_the_most_restrictive_role_at_home(hass: HomeAssistant, data, reason) -> None:
    # A kid home: kid rules
    await _hearth(hass, home=(ALEX, SAM), voice=_everyone_on())
    response = await _ask(hass, action=HIGH, **data)
    assert (response["role"], _answer(response), response["reason"]) == ("kid", (False, None), reason)
    assert response["run_as_user_id"] is None and response["would_allow"] is False
    # Only an adult home: adult rules (Jo, home without a role, is no one known)
    hass.states.async_set(SAM, "not_home")
    hass.states.async_set(JO, "home")
    response = await _ask(hass, action=HIGH, **data)
    assert response["role"] == "adult" and response["step_up"] == "confirm" and response["run_as_user_id"] is None
    # Nobody known home: guest
    hass.states.async_set(ALEX, "not_home", {"user_id": ALEX_USER})
    response = await _ask(hass, action=MEDIUM, **data)
    assert response["role"] == "guest" and _answer(response) == (False, None)


async def test_voice_is_permission_off_never_elevates(hass: HomeAssistant) -> None:
    # Off by default: Alex's voice is heard, but Sam is home, so a high action gets the kid's answer
    await _hearth(hass, home=(ALEX, SAM))
    off = await _ask(hass, person=ALEX, confidence=0.95, action=HIGH)
    assert _answer(off) == (False, None) and off["reason"] == "voice_permission_off" and off["role"] == "kid"
    assert off["run_as_user_id"] is None
    # Nobody with a role home: a medium action gets the guest's answer, though Alex's would allow it
    hass.states.async_set(ALEX, "not_home", {"user_id": ALEX_USER})
    hass.states.async_set(SAM, "not_home")
    away = await _ask(hass, person=ALEX, confidence=0.95, action=MEDIUM)
    assert _answer(away) == (False, None) and away["reason"] == "voice_permission_off" and away["role"] == "guest"
    assert away["would_allow"] is True
    hass.states.async_set(ALEX, "home", {"user_id": ALEX_USER})
    hass.states.async_set(SAM, "home")
    # A low action is the same either way
    low = await _ask(hass, person=ALEX, confidence=0.95, action=LOW)
    assert low["allowed"] and low["reason"] == "allowed" and low["role"] == "adult" and low["run_as_user_id"] is None
    # Identity still restricts: Sam's voice gets the kid's answer
    kid = await _ask(hass, person=SAM, confidence=0.95, action=HIGH)
    assert _answer(kid) == (False, None) and kid["role"] == "kid" and kid["reason"] == "not_allowed"
    # Only Alex home: nothing to restrict, and still no run-as user while the switch is off
    hass.states.async_set(SAM, "not_home")
    alone = await _ask(hass, person=ALEX, confidence=0.95, action=MEDIUM)
    assert alone["allowed"] and alone["reason"] == "allowed" and alone["run_as_user_id"] is None
    hass.states.async_set(SAM, "home")

    # On for Alex: the adult's answer, run as Alex's user
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    version_off = off["policy_version"]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "voice": {"people": {ALEX: {"voice_is_permission": True}}}}
    )
    await hass.async_block_till_done()
    on = await _ask(hass, person=ALEX, confidence=0.95, action=MEDIUM)
    assert on["allowed"] and on["step_up"] is None and on["role"] == "adult" and on["reason"] == "allowed"
    assert on["would_allow"] is True and on["run_as_user_id"] == ALEX_USER
    assert on["policy_version"] != version_off
    high = await _ask(hass, person=ALEX, confidence=0.95, action=HIGH)
    assert high["step_up"] == "confirm" and high["run_as_user_id"] == ALEX_USER
    # ...but a weak identity is still the role at home, never Alex's user
    weak = await _ask(hass, person=ALEX, source="room_owner", action=HIGH)
    assert _answer(weak) == (False, None) and weak["run_as_user_id"] is None and weak["reason"] == "weak_source"


async def test_screen_time_for_a_kid_asks_for_approval(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(SAM,), voice=_everyone_on())
    for action, entities in (
        ("hearth.add_time", []),
        ("familylink.set_daily_limit", []),
        ("microsoft_family_safety.add_screen_time", []),
        ("nintendo_parental_controls.add_bonus_time", []),
        ("number.set_value", ["number.hearth_sam_bonus"]),
    ):
        if entities:
            er.async_get(hass).async_get_or_create(
                "number", DOMAIN, "sam_bonus", suggested_object_id="hearth_sam_bonus"
            )
        response = await _ask(hass, person=SAM, source="login", action=action, entity_ids=entities)
        assert response["risk"] == "high", action
        assert _answer(response) == (False, "approval") and response["reason"] == "screen_time_approval", action
    # An adult confirms it; a guest can't
    adult = await _ask(hass, person=ALEX, source="login", action="hearth.add_time")
    assert adult["step_up"] == "confirm"
    guest = await _ask(hass, person=JO, source="login", action="hearth.add_time")
    assert _answer(guest) == (False, None)
    # Not screen time: an alarm disarm is denied to a kid, a lock is fine
    assert _answer(await _ask(hass, person=SAM, source="login", action=HIGH)) == (False, None)
    assert _answer(await _ask(hass, person=SAM, source="login", action="lock.unlock")) == (True, None)


async def test_the_stricter_risk_class_wins(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(), voice=_everyone_on())

    async def risk(action, **data) -> str:
        return (await _ask(hass, person=ALEX, source="login", action=action, **data))["risk"]

    assert await risk(LOW, action_class="high") == "high"
    assert await risk(LOW, action_class="medium") == "medium"
    assert await risk(HIGH, action_class="low") == "high"
    assert await risk(MEDIUM, action_class="low") == "medium"
    # Unknown domains and services are medium
    assert await risk("frobnicator.spin") == "medium"
    # A generic action takes its risk from what it targets
    assert await risk("homeassistant.turn_on", entity_ids=["light.kitchen"]) == "low"
    assert await risk("homeassistant.turn_on") == "medium"
    # An entity's own domain counts too
    assert await risk("homeassistant.turn_on", entity_ids=["lock.front_door"]) == "medium"
    assert await risk("homeassistant.turn_on", entity_ids=["alarm_control_panel.home"]) == "high"
    assert await risk("input_boolean.turn_on") == "medium"
    assert await risk("todo.add_item") == "low"
    assert await risk("calendar.get_events") == "low"
    # Locks and garage doors are medium; cameras, alarms, network, system changes and purchases high
    hass.states.async_set("cover.side_door", "closed", {"device_class": "garage"})
    assert await risk("lock.unlock") == "medium"
    assert await risk("cover.open_cover", entity_ids=["cover.side_door"]) == "medium"
    assert await risk("eero.pause_device") == "high"
    assert await risk("homeassistant.restart") == "high"
    assert await risk("backup.create") == "high"
    assert await risk("camera.turn_on") == "high"
    assert await risk("alarm_control_panel.alarm_disarm") == "high"
    assert await risk("media_player.buy_album") == "high"
    assert await risk("shop.purchase") == "high"


async def test_who_may_call_it(hass: HomeAssistant, hass_admin_user, hass_read_only_user) -> None:
    # Even a non-admin user whose person is an adult on Hearth's page is refused
    await _hearth(hass, alex_user=hass_read_only_user.id)
    with pytest.raises(Unauthorized):
        await _ask(hass, Context(user_id=hass_read_only_user.id), action=LOW)
    with pytest.raises(Unauthorized):
        await _ask(hass, Context(user_id="no-such-user"), action=LOW)
    assert (await _ask(hass, Context(user_id=hass_admin_user.id), action=LOW))["allowed"]
    assert (await _ask(hass, Context(), action=LOW))["allowed"]

async def test_docket_s_lists(hass: HomeAssistant) -> None:
    """An item is as light as todo's; making, renaming or moving a list is medium; deleting or emptying one is high."""
    await _hearth(hass, home=(), voice=_everyone_on())

    async def risk(action, **data) -> str:
        return (await _ask(hass, person=ALEX, source="login", action=action, **data))["risk"]

    # Docket's phase 1 services, pinned
    assert await risk("docket.lists") == "low"
    assert await risk("docket.may") == "low"
    assert await risk("docket.journal") == "low"
    assert await risk("docket.sync_now") == "medium"
    assert await risk("docket.apply_held") == "high"
    for low in ("docket.add_item", "docket.update_item", "docket.remove_item", "docket.delete_item", "docket.may"):
        assert await risk(low, entity_ids=["todo.groceries"]) == "low", low
    for medium in (
        "docket.create_list", "docket.rename_list", "docket.set_kind", "docket.set_location", "docket.place_set",
        "docket.place_remove", "docket.restore_list", "docket.undo", "docket.something_new",
    ):
        assert await risk(medium) == "medium", medium
    for high in ("docket.delete_list", "docket.empty_list", "docket.clear_completed_items", "docket.purge"):
        assert await risk(high) == "high", high
    # A Hearth list is screen time, whoever's service touches it
    er.async_get(hass).async_get_or_create("todo", DOMAIN, "sam_todo", suggested_object_id="sam_s_to_do")
    assert await risk("docket.add_item", entity_ids=["todo.sam_s_to_do"]) == "high"


async def test_bad_requests_are_refused(hass: HomeAssistant) -> None:
    await _hearth(hass)
    for data in (
        {},
        {"action": "nope"},
        {"action": LOW, "confidence": 1.5},
        {"action": LOW, "source": "guess"},
        {"action": LOW, "action_class": "extreme"},
        {"action": LOW, "person": "light.kitchen"},
        {"action": LOW, "entity_ids": ["not an entity"]},
        {"action": LOW, "surprise": 1},
    ):
        with pytest.raises((vol.Invalid, HomeAssistantError)):
            await _ask(hass, **data)


async def test_the_event_and_the_log_line_and_nothing_changes(hass: HomeAssistant, caplog) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.hearth.voice_may")
    await _hearth(hass, home=(ALEX,), voice={"people": {ALEX: {"voice_is_permission": True}}})
    events = async_capture_events(hass, voice_may.EVENT_VOICE_DECISION)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    options = dict(entry.options)
    await hass.async_block_till_done()
    before = {s.entity_id: (s.state, dict(s.attributes)) for s in hass.states.async_all()}

    data = {
        "person": ALEX, "confidence": 0.97, "source": "voice_id", "action": HIGH, "entity_ids": ["lock.front_door"],
        "satellite": "assist_satellite.hall", "turn_id": "t-1", "utterance_id": "u-1", "shadow": True,
        "action_class": "medium",
    }
    response = await _ask(hass, **data)
    await hass.async_block_till_done()

    assert len(response["decision_id"]) == 32 and int(response["decision_id"], 16) >= 0
    assert len(response["policy_version"]) == 12
    assert set(response) == {
        "allowed", "step_up", "run_as_user_id", "reason", "role", "risk", "mode", "would_allow", "decision_id",
        "policy_version",
    }
    [event] = events
    assert event.data["response"] == response
    assert event.data["request"] == data
    # The same policy, the same version; every decision its own id
    again = await _ask(hass, action=LOW)
    assert again["policy_version"] == response["policy_version"] and again["decision_id"] != response["decision_id"]
    assert len(events) == 2 and events[1].data["request"]["source"] == "voice_id"

    lines = [r for r in caplog.records if r.name == "custom_components.hearth.voice_may"]
    assert len(lines) == 2 and lines[0].levelno == logging.INFO and response["decision_id"] in lines[0].getMessage()

    await hass.async_block_till_done()
    after = {s.entity_id: (s.state, dict(s.attributes)) for s in hass.states.async_all()}
    assert after == before
    assert dict(entry.options) == options


def test_the_policy_defaults_and_its_version() -> None:
    default = voice_may.effective_policy({})
    assert default == {"mode": "log_only", "floors": {"low": 0.6, "medium": 0.8, "high": 0.9}, "people": {}}
    # Malformed is the default; enforce is reserved and read as log_only
    for raw in ("x", None, {"floors": "x", "people": ["x"], "mode": "enforce"}, {"floors": {"low": True}}):
        assert voice_may.effective_policy({"voice": raw}) == default
    assert voice_may.policy_version(default) == voice_may.policy_version(voice_may.effective_policy({"voice": {}}))
    assert voice_may.policy_version(default) != voice_may.policy_version(
        voice_may.effective_policy({"voice": {"floors": {"low": 0.5}}})
    )
