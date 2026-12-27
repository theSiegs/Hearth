"""hearth.voice_may (voice_may.py, docs/home-assistant-integration.md, Voice may; docs/contracts/assurance-levels.md):
each role at each risk, a login skipping the confidence floor, a weak or missing identity falling back to the
household's strictest role (or a guest's, as Whereabouts says), the levels (a login 3, a voice 2, high risk needing 3:
"do it on your phone"), a passed assure for kids_limits, voice is permission off and on, screen time for a kid, the
stricter risk class winning, who may call it, the event and the log line, and that it never changes anything; the
kids' controls rule for anyone not known to be an adult, enforced (kid_controls.py); Whereabouts' "sure" putting an
adult's voice at the floor below high risk (T-175); the policy as a live administrator's setting; a passed
assure for purchases on a purchase only (T-177)."""

from __future__ import annotations

import logging

import pytest
import voluptuous as vol

from homeassistant.core import Context, EventOrigin, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.hearth import voice_may
from custom_components.hearth.const import CONF_ROLES, DOMAIN
from helpers.init import _set_up

ALEX, SAM, JO = "person.alex", "person.sam", "person.jo"
ALEX_USER = "alex-user-id"
LOW, MEDIUM, HIGH = "light.turn_on", "climate.set_temperature", "alarm_control_panel.alarm_disarm"


async def _hearth(
    hass: HomeAssistant, *, home=(ALEX, SAM, JO), voice=None, alex_user=ALEX_USER, kid_blocked_label: bool = True
) -> None:
    # The kids' controls rule needs its label to allow anything for a kid (kid_controls.py)
    if kid_blocked_label:
        lr.async_get(hass).async_create("Kid blocked")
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
        # A login is level 3: an adult does high risk on their own login
        (ALEX, "adult", [(True, None), (True, None), (True, None)]),
        (SAM, "kid", [(True, None), (True, None), (False, None)]),
        (JO, "guest", [(True, None), (False, None), (False, None)]),
        # Nobody named: the household's strictest role (a kid), at level 0: medium needs level 2
        (None, "kid", [(True, None), (False, "phone"), (False, None)]),
    ],
)
async def test_each_role_at_each_risk(hass: HomeAssistant, person, role, expected) -> None:
    # Everyone's voice is permission, so the role and the level decide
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
    low = await _ask(hass, person=ALEX, confidence=0.4, action=MEDIUM)
    # Below the floor: unrecognised; a voice naming an adult is an unknown speaker, and a thermostat is serious
    assert not low["allowed"] and low["role"] == "unknown" and low["reason"] == "serious" and low["enforced"]
    assert (low["level"], low["level_needed"], low["speaker"], low["step_up"]) == (1, 2, "household", "phone")
    assert low["run_as_user_id"] is None
    # A kid's voice below the floor: a likely kid, kid rules (a hint, level 1, is short of 2)
    sam = await _ask(hass, person=SAM, confidence=0.4, action=MEDIUM)
    assert (sam["role"], sam["reason"], sam["enforced"]) == ("kid", "level_too_low", False)
    # The default source is a voice id; the floor follows the risk (medium 0.55, high 0.65)
    assert (await _ask(hass, person=ALEX, confidence=0.55, action=MEDIUM))["allowed"]
    high = await _ask(hass, person=ALEX, confidence=0.6, action=HIGH)
    assert (high["role"], high["reason"], high["step_up"], high["enforced"]) == ("unknown", "serious", "phone", True)
    # At the floor a voice is level 2; high needs 3: "do it on your phone", and no spoken confirm passes it
    voiced = await _ask(hass, person=ALEX, confidence=0.65, action=HIGH)
    assert _answer(voiced) == (False, "phone") and voiced["reason"] == "level_too_low"
    assert (voiced["level"], voiced["level_needed"], voiced["speaker"]) == (2, 3, "person")
    # No confidence is below any floor
    assert (await _ask(hass, person=ALEX, action=LOW))["reason"] == "below_threshold"


async def test_a_person_s_own_floor(hass: HomeAssistant) -> None:
    voice = _everyone_on()
    voice["people"][ALEX]["floor"] = 0.5
    voice["people"][SAM]["floor"] = {"low": 0.99}
    voice["floors"] = {"medium": 0.7, "high": "lots"}
    await _hearth(hass, home=(), voice=voice)
    assert (await _ask(hass, person=ALEX, confidence=0.55, action=HIGH))["level"] == 2
    assert (await _ask(hass, person=SAM, confidence=0.9, action=LOW))["reason"] == "below_threshold"
    # The household's medium floor is 0.7 now; a malformed high one stays 0.65
    assert (await _ask(hass, person=SAM, confidence=0.75, action=MEDIUM))["reason"] == "allowed"
    assert (await _ask(hass, person=SAM, confidence=0.6, action=HIGH))["reason"] == "below_threshold"


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"person": None, "confidence": 0.99}, "unknown_speaker"),
        ({}, "unknown_speaker"),
        ({"person": ALEX, "source": "room_owner", "confidence": 0.99}, "weak_source"),
        ({"person": ALEX, "source": "none"}, "weak_source"),
        ({"person": None, "source": "login"}, "unknown_speaker"),
    ],
)
async def test_no_identity_is_the_household_s_strictest_role_or_a_guest(hass: HomeAssistant, data, reason) -> None:
    # Whereabouts didn't say: every member could have spoken, so it fails closed to kid rules (who's home doesn't
    # matter); a room's owner is no voice: an adult's room says nothing
    await _hearth(hass, home=(ALEX,), voice=_everyone_on())
    response = await _ask(hass, action=HIGH, **data)
    assert (response["role"], _answer(response), response["reason"]) == ("kid", (False, None), reason)
    assert response["run_as_user_id"] is None and response["would_allow"] is False
    assert response["speaker"] == "household" and response["level_needed"] == 3
    # The household, an adult could have spoken (Alex only, or Alex and Sam): an unknown speaker, and high risk
    # needs a known adult: "do it on your phone", enforced
    for could_be in ([ALEX], [ALEX, SAM]):
        response = await _ask(hass, action=HIGH, unrecognised="household", could_be=could_be, **data)
        assert (response["role"], _answer(response), response["reason"], response["enforced"]) == (
            "unknown", (False, "phone"), "serious", True
        )
        assert response["run_as_user_id"] is None
    # Only Sam could have: a likely kid; nobody with a role among them: every member's, the strictest
    assert (await _ask(hass, action=HIGH, unrecognised="household", could_be=[SAM], **data))["role"] == "kid"
    assert (await _ask(hass, action=HIGH, unrecognised="household", could_be=[JO], **data))["role"] == "kid"
    # A guest, as Whereabouts says: guest rules
    response = await _ask(hass, action=MEDIUM, unrecognised="guest", **data)
    assert response["role"] == "guest" and _answer(response) == (False, None) and response["speaker"] == "guest"
    assert (await _ask(hass, action=LOW, unrecognised="guest", **data))["allowed"]


async def test_voice_is_permission_off_never_elevates(hass: HomeAssistant) -> None:
    # Off by default: Alex's voice is heard, but it's no better than an unrecognised one (the household's strictest
    # role, a kid), so a high action gets the kid's answer
    await _hearth(hass, home=(ALEX, SAM))
    off = await _ask(hass, person=ALEX, confidence=0.95, action=HIGH)
    assert _answer(off) == (False, None) and off["reason"] == "voice_permission_off" and off["role"] == "kid"
    assert off["run_as_user_id"] is None and off["speaker"] == "person" and off["level"] == 2
    # A low action is the same either way
    low = await _ask(hass, person=ALEX, confidence=0.95, action=LOW)
    assert low["allowed"] and low["reason"] == "allowed" and low["role"] == "adult" and low["run_as_user_id"] is None
    # Identity still restricts: Sam's voice gets the kid's answer
    kid = await _ask(hass, person=SAM, confidence=0.95, action=HIGH)
    assert _answer(kid) == (False, None) and kid["role"] == "kid" and kid["reason"] == "not_allowed"
    # A medium action: a kid's would be allowed too, so nothing to restrict, and still no run-as user while it's off
    medium = await _ask(hass, person=ALEX, confidence=0.95, action=MEDIUM)
    assert medium["allowed"] and medium["reason"] == "allowed" and medium["run_as_user_id"] is None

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
    assert high["step_up"] == "phone" and high["reason"] == "level_too_low" and high["run_as_user_id"] == ALEX_USER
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
    # An adult does it on their own login (level 3); by voice it's "do it on your phone"; a guest can't
    adult = await _ask(hass, person=ALEX, source="login", action="hearth.add_time")
    assert _answer(adult) == (True, None) and adult["level"] == 3
    voiced = await _ask(hass, person=ALEX, confidence=0.95, action="hearth.add_time")
    assert _answer(voiced) == (False, "phone") and voiced["reason"] == "level_too_low"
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
        {"action": LOW, "unrecognised": "stranger"},
        {"action": LOW, "could_be": ["light.kitchen"]},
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
        "policy_version", "level", "level_needed", "speaker", "enforced", "ready", "contract",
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
    assert default == {"mode": "log_only", "floors": {"low": 0.5, "medium": 0.55, "high": 0.65}, "people": {}}
    # Malformed is the default; enforce is reserved and read as log_only
    for raw in ("x", None, {"floors": "x", "people": ["x"], "mode": "enforce"}, {"floors": {"low": True}}):
        assert voice_may.effective_policy({"voice": raw}) == default
    assert voice_may.policy_version(default) == voice_may.policy_version(voice_may.effective_policy({"voice": {}}))
    assert voice_may.policy_version(default) != voice_may.policy_version(
        voice_may.effective_policy({"voice": {"floors": {"low": 0.45}}})
    )


async def test_a_passed_assure_raises_a_voice_for_screen_time_only(hass: HomeAssistant) -> None:
    """A whereabouts.assure check for kids_limits that passed out of shadow mode, of the speaker's own voice, makes a
    recognised voice level 3 for screen time (an adult's extra time by voice); a shadow one, another purpose or
    person, one that doesn't say, an old one or another action don't."""
    await _hearth(hass, home=(ALEX, SAM), voice=_everyone_on())

    def assurance(check_id: str, **result) -> None:
        hass.bus.async_fire(
            voice_may.ASSURANCE_EVENT,
            {"id": check_id, "purpose": "kids_limits", "ok": True, "shadow": False, "person": ALEX, **result},
        )

    async def ask(check_id: str, action: str = "hearth.add_time", **data) -> dict:
        await hass.async_block_till_done()
        return await _ask(hass, person=ALEX, confidence=0.95, action=action, assure_id=check_id, **data)

    # Nothing kept before the first call (Hearth listens from its first voice_may): ask once to start listening
    await _ask(hass, action=LOW)
    assurance("a1")
    passed = await ask("a1")
    assert _answer(passed) == (True, None) and passed["level"] == 3 and passed["reason"] == "allowed"
    # Shadow, failed, another purpose, unknown: still level 2
    assurance("a2", shadow=True)
    assurance("a3", ok=False)
    assurance("a4", purpose="security")
    # Another person's check, or one that doesn't say whose or for what, never counts
    assurance("a5", person="person.river")
    assurance("a6", person=None)
    hass.bus.async_fire(voice_may.ASSURANCE_EVENT, {"id": "a7", "ok": True, "shadow": False, "person": ALEX})
    # Only whereabouts' own events count
    passing = {"purpose": "kids_limits", "ok": True, "shadow": False, "person": ALEX}
    hass.bus.async_fire(voice_may.ASSURANCE_EVENT, {"id": "a8", **passing}, EventOrigin.remote)
    hass.bus.async_fire(voice_may.ASSURANCE_EVENT, {"id": "a3", **passing}, EventOrigin.remote)
    for check_id in ("a2", "a3", "a4", "a5", "a6", "a7", "a8", "nope"):
        response = await ask(check_id)
        assert (_answer(response), response["level"]) == ((False, "phone"), 2), check_id
    # Not screen time: an assure never raises an alarm disarm
    assert (await ask("a1", action=HIGH))["level"] == 2
    # A below-floor voice isn't raised by it
    assert (await _ask(hass, person=ALEX, confidence=0.5, action="hearth.add_time", assure_id="a1"))["level"] == 1


async def test_the_level_of_each_source(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(), voice=_everyone_on())
    for data, level in (
        ({"person": ALEX, "source": "login"}, 3),
        ({"person": ALEX, "confidence": 0.85}, 2),
        ({"person": ALEX, "confidence": 0.5}, 1),
        ({"person": ALEX, "source": "room_owner"}, 1),
        ({"person": ALEX, "source": "none"}, 0),
        ({}, 0),
    ):
        response = await _ask(hass, action=MEDIUM, **data)
        assert (response["level"], response["level_needed"]) == (level, 2), data
    assert (await _ask(hass, action=LOW))["level_needed"] == 0
    assert (await _ask(hass, action=HIGH))["level_needed"] == 3


async def _fireplace(hass: HomeAssistant) -> None:
    entry = er.async_get(hass).async_get_or_create("switch", "demo", "fireplace", suggested_object_id="fireplace")
    er.async_get(hass).async_update_entity(entry.entity_id, labels={"kid_blocked"})
    hass.states.async_set(entry.entity_id, "off")
    hass.states.async_set("light.kitchen", "off")


async def test_the_kids_controls_rule_is_enforced_for_anyone_not_known_to_be_an_adult(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(), voice=_everyone_on())
    await _fireplace(hass)
    fire = {"action": "switch.turn_on", "entity_ids": ["switch.fireplace"]}
    # A kid, on their login: refused by the rule, and enforced
    kid = await _ask(hass, person=SAM, source="login", **fire)
    assert (_answer(kid), kid["reason"], kid["enforced"], kid["would_allow"]) == (
        (False, None), "kid_blocked", True, False
    )
    # The household's strictest role (a kid) for an unrecognised voice, and a guest: the same
    for data in ({}, {"unrecognised": "guest"}):
        response = await _ask(hass, **fire, **data)
        assert (response["allowed"], response["reason"], response["enforced"]) == (False, "kid_blocked", True), data
    # An adult on their login: allowed, nothing enforced
    adult = await _ask(hass, person=ALEX, source="login", **fire)
    assert (_answer(adult), adult["enforced"]) == ((True, None), False)
    # A kid on anything else: as before
    lamp = await _ask(hass, person=SAM, source="login", action="light.turn_on", entity_ids=["light.kitchen"])
    assert (_answer(lamp), lamp["reason"], lamp["enforced"]) == ((True, None), "allowed", False)


async def test_a_kids_ask_for_an_adults_approval_is_left_alone(hass: HomeAssistant) -> None:
    # Hearth's own services are refused by the rule, but a kid's ask for more time goes to an adult, who decides
    await _hearth(hass, home=(), voice=_everyone_on())
    response = await _ask(hass, person=SAM, source="login", action="hearth.add_time")
    assert (_answer(response), response["reason"], response["enforced"]) == (
        (False, "approval"), "screen_time_approval", False
    )


async def test_without_the_kid_blocked_label_only_an_adult_may(hass: HomeAssistant) -> None:
    await _hearth(hass, home=(), voice=_everyone_on(), kid_blocked_label=False)
    hass.states.async_set("light.kitchen", "off")
    lamp = {"action": "light.turn_on", "entity_ids": ["light.kitchen"]}
    kid = await _ask(hass, person=SAM, source="login", **lamp)
    assert (kid["allowed"], kid["reason"], kid["enforced"]) == (False, "not_ready", True)
    adult = await _ask(hass, person=ALEX, source="login", **lamp)
    assert (adult["allowed"], adult["enforced"]) == (True, False)


async def test_known_or_likely_kids_are_blocked_unknown_speakers_do_everyday_things(hass: HomeAssistant) -> None:
    """T-170 (owner, 2026-12-18): a known or likely kid is held to the kids' rule as before; an unknown speaker (an
    adult could have spoken, Whereabouts says) does everyday things, and serious ones need a known adult; a known adult
    as before. Whereabouts not saying fails closed to kid rules."""
    await _hearth(hass, home=(), voice=_everyone_on())
    lr.async_get(hass).async_create("Voice everyday")
    registry = er.async_get(hass)

    def add(entity_id: str, labels=(), attrs=None) -> None:
        domain, object_id = entity_id.split(".")
        entry = registry.async_get_or_create(domain, "demo", object_id, suggested_object_id=object_id)
        registry.async_update_entity(entry.entity_id, labels=set(labels))
        hass.states.async_set(entry.entity_id, "off", attrs or {})

    add("switch.floor", labels=("kid_blocked", "voice_everyday"))
    add("switch.fireplace", labels=("kid_blocked",))
    add("fan.kitchen")
    add("light.kitchen")
    add("lock.front")
    add("cover.garage", attrs={"device_class": "garage"})
    add("climate.hall")

    def on(entity_id: str, action: str = "homeassistant.turn_on") -> dict:
        return {"action": action, "entity_ids": [entity_id]}

    floor, fire, fan, light = on("switch.floor"), on("switch.fireplace"), on("fan.kitchen"), on("light.kitchen")
    lock, garage = on("lock.front", "lock.unlock"), on("cover.garage", "cover.open_cover")
    thermostat = on("climate.hall", "climate.set_temperature")
    alarm = {"action": HIGH}
    more_time = {"action": "hearth.add_time"}

    def cell(response: dict) -> tuple:
        return response["role"], response["allowed"], response["step_up"], response["reason"], response["enforced"]

    # A known adult: as before
    adult = {"person": ALEX, "source": "login"}
    for ask in (floor, fire, fan, lock, garage, thermostat):
        assert cell(await _ask(hass, **adult, **ask)) == ("adult", True, None, "allowed", False), ask
    # A known kid: as before (the floor and the fireplace refused by the kids' rule, enforced; locks allowed)
    kid = {"person": SAM, "source": "login"}
    for ask in (floor, fire):
        assert cell(await _ask(hass, **kid, **ask)) == ("kid", False, None, "kid_blocked", True), ask
    for ask in (fan, lock, garage):
        assert cell(await _ask(hass, **kid, **ask)) == ("kid", True, None, "allowed", False), ask

    # A likely kid: only kids could have spoken, or a kid's voice below the floor
    for likely in ({"unrecognised": "household", "could_be": [SAM]}, {"person": SAM, "confidence": 0.5}):
        for ask in (floor, fire):
            response = await _ask(hass, **likely, **ask)
            assert cell(response)[:2] == ("kid", False) and response["reason"] == "kid_blocked", (likely, ask)
            assert response["enforced"] and not response["would_allow"]
        # Anything else as before for a kid at level 0 or 1: medium needs level 2 (log only)
        response = await _ask(hass, **likely, **fan)
        assert cell(response) == ("kid", False, "phone", "level_too_low", False), likely
        assert cell(await _ask(hass, **likely, **light))[:3] == ("kid", True, None), likely

    # An unknown speaker: an adult could have spoken (an adult and a kid, or Whereabouts naming nobody it can rule out)
    for unknown in (
        {"unrecognised": "household", "could_be": [ALEX, SAM]},
        {"unrecognised": "household", "could_be": [ALEX, SAM, JO]},
        {"could_be": [ALEX]},
    ):
        # Everyday: the floor (kid_blocked, but voice_everyday), a fan, a light, at level 0
        for ask in (floor, fan, light):
            response = await _ask(hass, **unknown, **ask)
            assert cell(response) == ("unknown", True, None, "unknown_speaker", False), (unknown, ask)
            assert (response["level"], response["would_allow"], response["speaker"]) == (0, True, "household")
            assert response["level_needed"] == 0 or ask is light
        # kid_blocked and not everyday: refused, enforced
        response = await _ask(hass, **unknown, **fire)
        assert cell(response) == ("unknown", False, None, "kid_blocked", True), unknown
        assert response["would_allow"] is False
        # Serious: needs a known adult, "do it on your phone", enforced
        for ask in (lock, garage, thermostat, alarm):
            response = await _ask(hass, **unknown, **ask)
            assert cell(response) == ("unknown", False, "phone", "serious", True), (unknown, ask)
            assert response["would_allow"] is False and response["level_needed"] >= 2
        # Screen time: an adult decides, as for a kid
        response = await _ask(hass, **unknown, **more_time)
        assert cell(response) == ("unknown", False, "approval", "unknown_speaker", False), unknown

    # A voice id naming an adult below the floor: an unknown speaker too
    response = await _ask(hass, person=ALEX, confidence=0.5, **floor)
    assert cell(response) == ("unknown", True, None, "below_threshold", False)
    assert cell(await _ask(hass, person=ALEX, confidence=0.5, **lock))[:4] == ("unknown", False, "phone", "serious")

    # Whereabouts didn't say (nobody named, no could_be): fails closed to kid rules, as before
    for unsaid in ({}, {"source": "none"}, {"unrecognised": "household"}, {"person": ALEX, "source": "room_owner"}):
        response = await _ask(hass, **unsaid, **floor)
        assert cell(response)[:2] == ("kid", False) and response["reason"] == "kid_blocked", unsaid
        assert response["enforced"]
    # A guest, as Whereabouts says: as before (low only, the kids' rule)
    assert cell(await _ask(hass, unrecognised="guest", **floor))[:4] == ("guest", False, None, "kid_blocked")
    assert cell(await _ask(hass, unrecognised="guest", **fan))[:3] == ("guest", False, None)


async def test_whereabouts_sure_puts_an_adult_s_voice_at_the_floor_below_high_risk(hass: HomeAssistant, caplog) -> None:
    """T-175 (owner, 2026-12-20): an adult's voice id below the floor counts as at it for low and medium risk when
    Whereabouts graded the turn sure for that same person; never at high risk, never for a kid, and any other grade or
    another person changes nothing."""
    caplog.set_level(logging.INFO, logger="custom_components.hearth.voice_may")
    await _hearth(hass, home=(), voice=_everyone_on())
    await _fireplace(hass)
    fire = {"action": "switch.turn_on", "entity_ids": ["switch.fireplace"]}

    def cell(response: dict) -> tuple:
        return response["role"], response["level"], response["allowed"], response["reason"], response["enforced"]

    # A turn below medium's floor (0.5 against 0.55): an unknown speaker, the fireplace refused
    refused = ("unknown", 1, False, "kid_blocked", True)
    assert cell(await _ask(hass, person=ALEX, confidence=0.5, **fire)) == refused
    # Whereabouts sure for Alex: as a voice at the floor
    sure = {"voice_level": "sure", "voice_level_person": ALEX}
    at_floor = cell(await _ask(hass, person=ALEX, confidence=0.8, **fire))
    assert at_floor == ("adult", 2, True, "allowed", False)
    assert cell(await _ask(hass, person=ALEX, confidence=0.5, **fire, **sure)) == at_floor
    assert (await _ask(hass, person=ALEX, confidence=0.5, **fire, **sure))["speaker"] == "person"
    # With no confidence at all, too (the grade already rests on the voice naming them)
    assert cell(await _ask(hass, person=ALEX, **fire, **sure)) == at_floor
    # Low risk: the role is the adult's
    lamp = await _ask(hass, person=ALEX, confidence=0.3, action=LOW, **sure)
    assert (lamp["role"], lamp["level"], lamp["allowed"]) == ("adult", 2, True)
    # Any other grade, another person, or no person graded: as before
    for other in (
        {"voice_level": "fused", "voice_level_person": ALEX},
        {"voice_level": "unsure", "voice_level_person": ALEX},
        {"voice_level": "nobody", "voice_level_person": ALEX},
        {"voice_level": None, "voice_level_person": ALEX},
        {"voice_level": "sure", "voice_level_person": SAM},
        {"voice_level": "sure", "voice_level_person": None},
        {"voice_level": "sure"},
    ):
        assert cell(await _ask(hass, person=ALEX, confidence=0.5, **fire, **other)) == refused, other
    # Only a voice id: a room owner stays a hint
    owner = {"person": ALEX, "source": "room_owner", "confidence": 0.5, **fire}
    assert cell(await _ask(hass, **owner, **sure)) == cell(await _ask(hass, **owner))
    assert not (await _ask(hass, **owner, **sure))["allowed"]
    # High risk: unchanged (a voice at 0.61 is no adult for the alarm; at 0.9 it's still "do it on your phone")
    high = await _ask(hass, person=ALEX, confidence=0.5, action=HIGH, **sure)
    assert (high["role"], high["allowed"], high["step_up"], high["reason"]) == ("unknown", False, "phone", "serious")
    # A kid is never raised: Sam graded sure is still a likely kid below the floor, the fireplace refused
    kid = await _ask(hass, person=SAM, confidence=0.5, **fire, voice_level="sure", voice_level_person=SAM)
    assert cell(kid) == ("kid", 1, False, "kid_blocked", True)
    # A guest (no role) neither
    jo = await _ask(hass, person=JO, confidence=0.4, action=LOW, voice_level="sure", voice_level_person=JO)
    assert jo["level"] == 1 and jo["speaker"] == "household"
    # An unknown grade is refused outright
    with pytest.raises((vol.Invalid, HomeAssistantError)):
        await _ask(hass, person=ALEX, confidence=0.5, **fire, voice_level="certain", voice_level_person=ALEX)
    with pytest.raises((vol.Invalid, HomeAssistantError)):
        await _ask(hass, person=ALEX, confidence=0.5, **fire, voice_level="sure", voice_level_person="light.kitchen")
    # The log line says what Whereabouts said
    assert any("whereabouts sure" in r.getMessage() for r in caplog.records if r.name.endswith("voice_may"))


async def test_the_voice_policy_is_an_administrator_s_live_setting(hass: HomeAssistant, hass_ws_client) -> None:
    """hearth/config/set "voice": applied on the next ask, without a reload (an adult's own floor put back, T-175)."""
    await _hearth(hass, home=(), voice=_everyone_on())
    await _fireplace(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hub = entry.runtime_data
    fire = {"action": "switch.turn_on", "entity_ids": ["switch.fireplace"], "person": ALEX, "confidence": 0.5}
    assert not (await _ask(hass, **fire))["allowed"]
    ws = await hass_ws_client(hass)
    voice = _everyone_on()
    voice["people"][ALEX]["floor"] = {"medium": 0.45}
    await ws.send_json({"id": 1, "type": "hearth/config/set", "key": "voice", "value": voice})
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    assert entry.runtime_data is hub
    assert (await _ask(hass, **fire))["allowed"]
    # Back to the household's floor
    del voice["people"][ALEX]["floor"]
    await ws.send_json({"id": 2, "type": "hearth/config/set", "key": "voice", "value": voice})
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    assert entry.runtime_data is hub and not (await _ask(hass, **fire))["allowed"]
    # A malformed floor is refused, the policy kept
    for bad in ({"floors": {"medium": 1.5}}, {"floors": {"medium": True}}, {"people": {"light.x": {}}}, {"x": 1}):
        await ws.send_json({"id": 3, "type": "hearth/config/set", "key": "voice", "value": bad})
        assert not (await ws.receive_json())["success"], bad
        await ws.send_json({"id": 4, "type": "ping"})
        await ws.receive_json()
    assert entry.options["voice"] == voice


async def test_a_passed_assure_for_purchases_raises_a_voice_for_a_purchase_only(hass: HomeAssistant) -> None:
    """T-177 (owner, 2026-12-20): a whereabouts.assure check for purchases (two agreeing biometrics, Whereabouts'
    rule) makes an adult's recognised voice level 3 for a purchase that nothing else makes high; never for screen time,
    the alarm, cameras, the system or Docket's deletes, and never for a kid."""
    await _hearth(hass, home=(ALEX, SAM), voice=_everyone_on())
    camera = er.async_get(hass).async_get_or_create("camera", "demo", "door", suggested_object_id="door")
    hass.states.async_set(camera.entity_id, "idle")

    def assurance(check_id: str, **result) -> None:
        hass.bus.async_fire(
            voice_may.ASSURANCE_EVENT,
            {"id": check_id, "purpose": "purchases", "ok": True, "shadow": False, "person": ALEX, **result},
        )

    async def ask(check_id: str, action: str = "shop.buy_item", person: str = ALEX, **data) -> dict:
        await hass.async_block_till_done()
        return await _ask(hass, person=person, confidence=0.95, action=action, assure_id=check_id, **data)

    await _ask(hass, action=LOW)
    assurance("p1")
    assurance("k1", purpose="kids_limits")
    assurance("s1", person=SAM)
    passed = await ask("p1")
    assert (_answer(passed), passed["level"], passed["risk"]) == ((True, None), 3, "high")
    assert (await ask("p1", action="shop.purchase"))["level"] == 3
    # Without it, or with a shadow or another purpose's check: "do it on your phone"
    assurance("p2", shadow=True)
    for check_id in ("nope", "p2", "k1"):
        response = await ask(check_id)
        assert (_answer(response), response["level"], response["reason"]) == ((False, "phone"), 2, "level_too_low")
    # A purchases check doesn't raise screen time, the alarm, a camera, the system or a Docket delete
    for action, entity_ids in (
        ("hearth.add_time", []),
        (HIGH, []),
        ("alarm_control_panel.buy_time", []),
        ("shop.buy_item", [camera.entity_id]),
        ("homeassistant.restart", []),
        ("docket.delete_list", []),
    ):
        assert (await ask("p1", action=action, entity_ids=entity_ids))["level"] == 2, action
    # A kid: a passed check of their own still leaves a purchase refused
    kid = await ask("s1", person=SAM)
    assert (kid["role"], kid["allowed"]) == ("kid", False)
    # Below high's floor (0.65) a voice isn't raised by it
    low = await _ask(hass, person=ALEX, confidence=0.6, action="shop.buy_item", assure_id="p1")
    assert low["level"] == 1 and not low["allowed"]
