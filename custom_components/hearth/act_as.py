"""hearth.may_act_as: whether someone may act as a person (play that person's audiobooks, say), for Mantel
(docs/contracts/mantel.md, Acting as someone).

Enforced, never changes anything: the caller acts on the answer. It reads the options, fires one
`hearth_act_as_decision` event and logs one line.

- Who is acting: a login names them outright; a voice id or, on a panel, Whereabouts names them at or above their
  medium confidence floor (voice_may's floors). Anything else is unknown.
- Phone or voice: acting as yourself is allowed, an adult may act as a kid, never as another adult; a kid only as
  themselves.
- Panel (a shared device): acting as a kid or as the panel's own person needs an adult check: a step-up token from
  an adult's Parent PIN. Acting as any other adult needs a token from that adult's own PIN. Whereabouts naming someone
  at the panel is evidence, never proof (assurance level 2 at most), so it never passes these checks; a passed
  whereabouts.assure may later, once it leaves shadow mode.
- Low-stakes actions (ACTION_STAKES, such as playing audiobooks): always allowed, a best guess included, never a
  step-up; the one refusal is an actor Hearth is sure is a kid acting as an adult (Whereabouts at their floor
  included).
- Step-up tokens: a passed Parent PIN check on Mantel's signal (mantel.py) answers one; one use, STEP_UP_SECONDS,
  bound to the adult whose PIN it was. A PIN never travels in a service call (its data would be recorded); a token is
  short-lived and single use, so recording it gives nothing away.
- Assurance levels (docs/contracts/assurance-levels.md), add-only and log only here: each answer also says the
  actor's `level` (3 a login on a phone or a passed step-up, 2 a voice or Whereabouts at the floor, 1 named below
  it, 0 nobody), the `level_needed` (0 low stakes, 3 a panel's check, 2 the rest) and `speaker` (person, or an
  unrecognised household or guest, as Whereabouts says). The rules above already ask for these levels; the fields
  don't change an answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import hmac
import logging
import secrets
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .may import CONTRACT as MAY_CONTRACT
from .auth import ADMIN_OR_SYSTEM, async_check_tier
from .const import CONF_ROLES, DOMAIN
from .voice_may import (
    ADULT,
    KID,
    MEDIUM,
    SPEAKER_GUEST,
    SPEAKER_HOUSEHOLD,
    SPEAKER_PERSON,
    UNRECOGNISED,
    effective_policy,
    person_floor,
    role_of,
)

_LOGGER = logging.getLogger(__name__)

SERVICE_MAY_ACT_AS = "may_act_as"
EVENT_ACT_AS_DECISION = "hearth_act_as_decision"

VOICE, PHONE, PANEL = "voice", "phone", "panel"
VIAS = (VOICE, PHONE, PANEL)
LOGIN, VOICE_ID, WHEREABOUTS, NONE = "login", "voice_id", "whereabouts", "none"
SOURCES = (LOGIN, VOICE_ID, WHEREABOUTS, NONE)
ADULT_CHECK = "adult_check"
PIN = "pin"

# How much acting as someone matters, per action. Unlisted actions are normal: the rules below.
LOW_STAKES = "low"
ACTION_STAKES: dict[str, str] = {
    # Resuming an audiobook must never be cumbersome: play a best guess, correct it by voice
    "mantel.play_audiobook": LOW_STAKES,
}

STEP_UP_SECONDS = 120
MAX_TOKENS = 32
MAX_TEXT = 255

SCHEMA = vol.Schema(
    {
        vol.Required("action"): vol.All(cv.string, vol.Length(max=MAX_TEXT), cv.service),
        vol.Required("target"): cv.entity_domain("person"),
        vol.Required("via"): vol.In(VIAS),
        vol.Optional("actor"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("actor_source", default=NONE): vol.In(SOURCES),
        vol.Optional("confidence"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0, max=1))),
        vol.Optional("panel_person"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("step_up_token"): vol.Any(None, vol.All(cv.string, vol.Length(max=MAX_TEXT))),
        # From Whereabouts (who_spoke) for a voice nobody named: guest or household
        vol.Optional("unrecognised"): vol.Any(None, vol.In(UNRECOGNISED)),
    }
)


# Step-up tokens


@dataclass
class _Token:
    person: str
    expires: datetime


def _tokens(hass: HomeAssistant) -> dict[str, _Token]:
    return hass.data.setdefault(f"{DOMAIN}_act_as_tokens", {})


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mint_token(hass: HomeAssistant, person: str) -> str:
    """A one-use step-up token for [person]'s passed Parent PIN; only its hash is kept."""
    tokens = _tokens(hass)
    now = dt_util.utcnow()
    for key in [k for k, t in tokens.items() if t.expires <= now]:
        del tokens[key]
    while len(tokens) >= MAX_TOKENS:
        del tokens[min(tokens, key=lambda k: tokens[k].expires)]
    token = secrets.token_urlsafe(24)
    tokens[_hash(token)] = _Token(person, now + timedelta(seconds=STEP_UP_SECONDS))
    return token


def take_token(hass: HomeAssistant, token: str | None) -> str | None:
    """The adult whose PIN made [token] when it's live; it's used up either way."""
    if not isinstance(token, str) or not token:
        return None
    tokens = _tokens(hass)
    wanted = _hash(token)
    found = next((k for k in tokens if hmac.compare_digest(k, wanted)), None)
    if found is None:
        return None
    held = tokens.pop(found)
    return held.person if held.expires > dt_util.utcnow() else None


# The answer


def _identified(policy: dict[str, Any], data: dict[str, Any]) -> str | None:
    """The actor when the source names them well enough for this via."""
    actor, source, confidence = data.get("actor"), data.get("actor_source", NONE), data.get("confidence")
    if actor is None:
        return None
    # A panel's login is the panel's, never the person in front of it
    if source == LOGIN:
        return actor if data["via"] != PANEL else None
    guessed = {VOICE: VOICE_ID, PANEL: WHEREABOUTS}.get(data["via"])
    if source == guessed and confidence is not None and confidence >= person_floor(policy, actor, MEDIUM):
        return actor
    return None


def decide(hass: HomeAssistant, options: Any, data: dict[str, Any], checked_by: str | None) -> dict[str, Any]:
    """The answer to [data] (validated); [checked_by] is the adult whose step-up token came with it, if any."""
    policy = effective_policy(options)
    roles = options.get(CONF_ROLES, {})
    target, via = data["target"], data["via"]
    target_role = role_of(roles, target)
    actor = _identified(policy, data)
    actor_role = role_of(roles, actor) if actor else None
    low_stakes = ACTION_STAKES.get(data["action"]) == LOW_STAKES
    # Assurance levels: reported, never deciding here (the rules below already ask for them)
    if checked_by is not None and role_of(roles, checked_by) == ADULT:
        level = 3
    elif actor is not None:
        level = 3 if data.get("actor_source") == LOGIN else 2
    else:
        level = 1 if data.get("actor") is not None and data.get("actor_source", NONE) != NONE else 0
    needed = 0 if low_stakes else 3 if via == PANEL else 2
    if actor is not None:
        speaker = SPEAKER_PERSON
    else:
        speaker = SPEAKER_GUEST if data.get("unrecognised") == SPEAKER_GUEST else SPEAKER_HOUSEHOLD

    def answer(allowed: bool, reason: str, step_up: bool = False) -> dict[str, Any]:
        return {
            "allowed": allowed,
            "act_as": target if allowed else None,
            "step_up": ADULT_CHECK if step_up else None,
            "step_up_accepts": [PIN] if step_up else [],
            "reason": reason,
            "actor": actor,
            "actor_role": actor_role,
            "target_role": target_role,
            "decision_id": uuid.uuid4().hex,
            "level": level,
            "level_needed": needed,
            "speaker": speaker,
            # The shared core (may.py): ready, contract
            "ready": True,
            "contract": MAY_CONTRACT,
        }

    if target_role not in (ADULT, KID):
        return answer(False, "unknown_target")

    if low_stakes:
        # Low stakes: a best guess is fine and easy to correct. Never a step-up; the one refusal is someone Hearth is
        # sure is a kid acting as an adult.
        if actor_role == KID and target_role == ADULT:
            return answer(False, "kid_not_self")
        if actor == target:
            return answer(True, "self")
        if actor_role == ADULT and target_role == KID:
            return answer(True, "adult_for_kid")
        return answer(True, "low_stakes")

    if via != PANEL:
        if actor is None:
            # A phone always has a login; a voice can't type a PIN
            return answer(False, "unknown_actor")
        if actor == target:
            return answer(True, "self")
        if actor_role == ADULT and target_role == KID:
            return answer(True, "adult_for_kid")
        if actor_role == ADULT:
            return answer(False, "adult_not_other_adult")
        return answer(False, "kid_not_self")

    # A panel: a shared device. Only a Parent PIN's token proves an adult here; Whereabouts naming someone is evidence
    # only (F3, assurance levels), so it never passes the adult check
    checked = checked_by if role_of(roles, checked_by) == ADULT else None
    if target_role == KID or target == data.get("panel_person"):
        if checked:
            return answer(True, "adult_checked")
        return answer(False, "adult_check_needed", step_up=True)
    # Another adult: only that adult's own PIN
    if checked == target:
        return answer(True, "adult_checked")
    return answer(False, "adult_check_needed", step_up=True)


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.may_act_as (response only): administrators and calls with no user (Mantel's) only."""

    async def may_act_as(call: ServiceCall) -> ServiceResponse:
        await async_check_tier(hass, call.context, ADMIN_OR_SYSTEM)
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't loaded")
        request = dict(call.data)
        checked_by = take_token(hass, request.pop("step_up_token", None))
        response = decide(hass, entries[0].options, request, checked_by)
        # The event and log never carry the token, only whether one passed
        record = {**request, "step_up_checked_by": checked_by}
        hass.bus.async_fire(EVENT_ACT_AS_DECISION, {"request": record, "response": response}, context=call.context)
        _LOGGER.info(
            "Hearth may_act_as %s: %s as %s via %s by %s (%s) -> allowed=%s step_up=%s reason=%s",
            response["decision_id"], request["action"], request["target"], request["via"], request.get("actor"),
            request.get("actor_source"), response["allowed"], response["step_up"], response["reason"],
        )
        return response

    hass.services.async_register(
        DOMAIN, SERVICE_MAY_ACT_AS, may_act_as, schema=SCHEMA, supports_response=SupportsResponse.ONLY
    )
