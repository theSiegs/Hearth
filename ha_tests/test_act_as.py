"""hearth.may_act_as (act_as.py, docs/contracts/mantel.md, Acting as someone): self, an adult for a kid, never a kid
for anyone else or an adult for another adult, an unknown actor, a panel's adult check by a one-use step-up token
from Mantel's Parent PIN signal only (never Whereabouts), who may call it, and that the event never carries the token."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers.dispatcher import async_dispatcher_send
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.hearth import act_as, mantel, parent_pin
from custom_components.hearth.const import CONF_ROLES, DOMAIN
from helpers.init import _set_up

ALEX, RIVER, SAM, KIT, JO = "person.alex", "person.river", "person.sam", "person.kit", "person.jo"
PIN = "4711"
PLAY = "mantel.play_audiobook"
# A normal-stakes action, for the full rules
ACT = "mantel.read_calendar"


async def _hearth(hass: HomeAssistant) -> None:
    for person in (ALEX, RIVER, SAM, KIT, JO):
        hass.states.async_set(person, "home", {"friendly_name": person.split(".")[1].title()})
    entry = await _set_up(hass)
    options = {
        **entry.options,
        CONF_ROLES: {ALEX: "adult", RIVER: "adult", SAM: "kid", KIT: "kid"},
        parent_pin.CONF_PARENT_PINS: {ALEX: parent_pin.make(PIN)},
    }
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()


async def _ask(hass: HomeAssistant, context: Context | None = None, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN, act_as.SERVICE_MAY_ACT_AS, {"action": ACT, **data}, blocking=True, return_response=True,
        context=context,
    )


async def _token(hass: HomeAssistant) -> str:
    future = hass.loop.create_future()
    async_dispatcher_send(hass, mantel.SIGNAL_CHECK_PARENT_PIN, "panel:p1", PIN, future)
    answer = await asyncio.wait_for(future, 5)
    assert answer["person"] == ALEX
    return answer["step_up_token"]


@pytest.mark.parametrize("via", ["phone", "voice"])
@pytest.mark.parametrize(
    ("actor", "target", "allowed", "reason"),
    [
        (ALEX, ALEX, True, "self"),
        (SAM, SAM, True, "self"),
        (ALEX, SAM, True, "adult_for_kid"),
        (ALEX, RIVER, False, "adult_not_other_adult"),
        (SAM, KIT, False, "kid_not_self"),
        (SAM, ALEX, False, "kid_not_self"),
        (ALEX, JO, False, "unknown_target"),
    ],
)
async def test_phone_and_voice_rules(hass: HomeAssistant, via, actor, target, allowed, reason) -> None:
    await _hearth(hass)
    source = {"actor_source": "login"} if via == "phone" else {"actor_source": "voice_id", "confidence": 0.95}
    answer = await _ask(hass, target=target, via=via, actor=actor, **source)
    assert (answer["allowed"], answer["reason"]) == (allowed, reason)
    assert answer["act_as"] == (target if allowed else None)
    assert answer["step_up"] is None


async def test_a_voice_below_its_floor_or_no_actor_is_unknown(hass: HomeAssistant) -> None:
    await _hearth(hass)
    low = await _ask(hass, target=SAM, via="voice", actor=SAM, actor_source="voice_id", confidence=0.5)
    assert not low["allowed"] and low["reason"] == "unknown_actor" and low["step_up"] is None
    nobody = await _ask(hass, target=SAM, via="voice")
    assert nobody["reason"] == "unknown_actor"
    # Whereabouts names no one on a phone or by voice
    where = await _ask(hass, target=SAM, via="voice", actor=SAM, actor_source="whereabouts", confidence=1)
    assert where["reason"] == "unknown_actor"


async def test_a_panel_needs_an_adult_check_for_a_kid_or_its_own_person(hass: HomeAssistant) -> None:
    await _hearth(hass)
    kid = await _ask(hass, target=SAM, via="panel")
    assert not kid["allowed"] and kid["step_up"] == "adult_check"
    assert kid["step_up_accepts"] == ["pin"]
    # A kid at the panel playing as themselves still needs an adult
    own = await _ask(hass, target=SAM, via="panel", actor=SAM, actor_source="whereabouts", confidence=0.99)
    assert own["step_up"] == "adult_check"
    # The panel's own login is never the person in front of it
    login = await _ask(hass, target=SAM, via="panel", actor=ALEX, actor_source="login")
    assert login["step_up"] == "adult_check"
    # Whereabouts naming an adult is evidence, never the adult check (F3): only a Parent PIN passes it
    seen = await _ask(hass, target=SAM, via="panel", actor=ALEX, actor_source="whereabouts", confidence=0.99)
    assert not seen["allowed"] and seen["reason"] == "adult_check_needed"
    assert seen["step_up"] == "adult_check" and seen["step_up_accepts"] == ["pin"]
    # Nor does it let an adult at the panel act as themselves
    self_seen = await _ask(hass, target=ALEX, via="panel", actor=ALEX, actor_source="whereabouts", confidence=0.99)
    assert not self_seen["allowed"] and self_seen["step_up"] == "adult_check"
    # A PIN token still passes with a Whereabouts name alongside
    named = await _ask(hass, target=SAM, via="panel", actor=ALEX, actor_source="whereabouts", confidence=0.99,
                       step_up_token=await _token(hass))
    assert named["allowed"] and named["reason"] == "adult_checked"
    # The panel's own person (an adult here) is checked the same way
    mine = await _ask(hass, target=RIVER, via="panel", panel_person=RIVER)
    assert mine["step_up"] == "adult_check"


async def test_a_pin_token_passes_once_and_only_for_its_adult(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await _hearth(hass)
    events = async_capture_events(hass, act_as.EVENT_ACT_AS_DECISION)
    token = await _token(hass)
    ok = await _ask(hass, target=SAM, via="panel", step_up_token=token)
    assert ok["allowed"] and ok["reason"] == "adult_checked"
    again = await _ask(hass, target=SAM, via="panel", step_up_token=token)
    assert not again["allowed"] and again["step_up"] == "adult_check"
    # Alex's PIN doesn't let the panel act as River
    river = await _ask(hass, target=RIVER, via="panel", step_up_token=await _token(hass))
    assert not river["allowed"]
    # Alex's own PIN lets it act as Alex
    alex = await _ask(hass, target=ALEX, via="panel", step_up_token=await _token(hass))
    assert alex["allowed"] and alex["reason"] == "adult_checked"
    # Expired
    late = await _token(hass)
    freezer.tick(timedelta(seconds=act_as.STEP_UP_SECONDS + 1))
    assert not (await _ask(hass, target=SAM, via="panel", step_up_token=late))["allowed"]
    assert not (await _ask(hass, target=SAM, via="panel", step_up_token="made-up"))["allowed"]
    # The event never carries a token
    assert events and all("step_up_token" not in e.data["request"] for e in events)
    assert events[0].data["request"]["step_up_checked_by"] == ALEX


async def test_only_admins_and_userless_calls(hass: HomeAssistant, hass_admin_user, hass_read_only_user) -> None:
    await _hearth(hass)
    assert (await _ask(hass, Context(user_id=hass_admin_user.id), target=SAM, via="phone", actor=ALEX,
                       actor_source="login"))["allowed"]
    with pytest.raises(Unauthorized):
        await _ask(hass, Context(user_id=hass_read_only_user.id), target=SAM, via="phone", actor=ALEX,
                   actor_source="login")


@pytest.mark.parametrize(
    ("data", "allowed", "reason"),
    [
        ({"via": "panel", "target": SAM}, True, "low_stakes"),
        ({"via": "voice", "target": ALEX}, True, "low_stakes"),
        ({"via": "voice", "target": ALEX, "actor": SAM, "actor_source": "voice_id", "confidence": 0.5}, True,
         "low_stakes"),
        ({"via": "phone", "target": RIVER, "actor": ALEX, "actor_source": "login"}, True, "low_stakes"),
        ({"via": "phone", "target": KIT, "actor": SAM, "actor_source": "login"}, True, "low_stakes"),
        ({"via": "phone", "target": SAM, "actor": ALEX, "actor_source": "login"}, True, "adult_for_kid"),
        ({"via": "voice", "target": SAM, "actor": SAM, "actor_source": "voice_id", "confidence": 0.95}, True, "self"),
        # The one refusal: someone Hearth is sure is a kid, acting as an adult
        ({"via": "phone", "target": ALEX, "actor": SAM, "actor_source": "login"}, False, "kid_not_self"),
        ({"via": "panel", "target": ALEX, "actor": SAM, "actor_source": "whereabouts", "confidence": 0.95}, False,
         "kid_not_self"),
        ({"via": "panel", "target": JO}, False, "unknown_target"),
    ],
)
async def test_audiobooks_are_low_stakes_and_never_step_up(hass: HomeAssistant, data, allowed, reason) -> None:
    await _hearth(hass)
    answer = await hass.services.async_call(
        DOMAIN, act_as.SERVICE_MAY_ACT_AS, {"action": PLAY, **data}, blocking=True, return_response=True
    )
    assert (answer["allowed"], answer["reason"]) == (allowed, reason)
    assert answer["step_up"] is None and answer["step_up_accepts"] == []


async def test_each_answer_reports_its_levels(hass: HomeAssistant) -> None:
    """Assurance levels, reported only (the rules above decide): the actor's level, the level needed and who spoke."""
    await _hearth(hass)
    for data, want in (
        ({"via": "phone", "actor": SAM, "actor_source": "login"}, (3, 2, "person", True)),
        ({"via": "voice", "actor": SAM, "actor_source": "voice_id", "confidence": 0.9}, (2, 2, "person", True)),
        ({"via": "voice", "actor": SAM, "actor_source": "voice_id", "confidence": 0.5}, (1, 2, "household", False)),
        ({"via": "voice"}, (0, 2, "household", False)),
        ({"via": "voice", "unrecognised": "guest"}, (0, 2, "guest", False)),
        ({"via": "panel", "actor": SAM, "actor_source": "whereabouts", "confidence": 1}, (2, 3, "person", False)),
        ({"via": "panel", "step_up_token": None}, (0, 3, "household", False)),
    ):
        answer = await _ask(hass, action=ACT, target=SAM, **data)
        assert (answer["level"], answer["level_needed"], answer["speaker"], answer["allowed"]) == want, data
    # A Parent PIN's token is level 3; a low-stakes action needs nothing
    checked = await _ask(hass, action=ACT, target=SAM, via="panel", step_up_token=await _token(hass))
    assert (checked["level"], checked["allowed"]) == (3, True)
    assert (await _ask(hass, action=PLAY, target=SAM, via="voice"))["level_needed"] == 0
