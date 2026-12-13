"""hearth.voice_may: whether a voice action may run, for Mantel to log (docs/home-assistant-integration.md, Voice may).

Phase A is log only: Mantel asks before a medium or high risk voice action and logs the answer. Nothing here is
enforced, and the service never changes anything: it reads the options, the person states and the entity registry,
fires one `hearth_voice_decision` event and logs one line.

- Risk: Hearth's class of the action and of each entity it names (the stricter one wins), and the caller's hint if
  that's stricter still. An unknown domain is medium.
- Identity: a login names the person outright; a voice id names them at or above their confidence floor for the risk.
  Anything else (no person, a room owner, no source, below the floor) is unrecognised: a guest when Whereabouts says
  so (`unrecognised: guest`), else the household, the strictest role among the members who could have spoken
  (`could_be`; every member when Whereabouts didn't say).
- Assurance levels (docs/contracts/assurance-levels.md): the asker's `level` for this action (0 none, 1 a hint, 2 a
  voice at the floor, 3 a login, or a voice with a passed whereabouts.assure for kids_limits on a screen time action)
  and the `level_needed` (low 0, medium 2, high 3). Below it the answer is refused with reason `level_too_low`.
- Roles: an adult does high risk only at level 3, so by voice it's "do it on your phone" (step_up `phone`); a kid asks
  for approval for screen time and is refused the rest of high; a guest (no role, or no one known) does only low risk.
  A spoken confirm never raises the level.
- Kids' controls (kid_controls.py, docs/contracts/kid-controls.md): when the answer's role isn't an adult, an
  action the kids' controls rule refuses is refused with the rule's reason (`kid_blocked`, `hearth`, ...), and
  `enforced` is true: the caller enforces this refusal even while voice_may is log only. An answer that already asks
  an adult (step_up `approval`) is left alone: an adult decides it. `would_allow` follows the same rule.
- Voice is permission (per person, off by default): off, a recognized voice may restrict the answer but never makes
  it more permissive than the unrecognized one. `would_allow` is the answer with it on.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import CONF_ROLES, DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_VOICE_MAY = "voice_may"
EVENT_VOICE_DECISION = "hearth_voice_decision"
# Options: {"mode", "floors": {risk: 0..1}, "people": {person: {"floor": 0..1 or {risk: 0..1}, "voice_is_permission"}}}
CONF_VOICE = "voice"

LOW, MEDIUM, HIGH = "low", "medium", "high"
RISKS = (LOW, MEDIUM, HIGH)
DEFAULT_FLOORS = {LOW: 0.6, MEDIUM: 0.8, HIGH: 0.9}
MODE_LOG_ONLY = "log_only"
# Reserved for a later phase; read as log_only until then
MODE_ENFORCE = "enforce"

SOURCES = ("voice_id", "room_owner", "login", "none")
ADULT, KID, GUEST = "adult", "kid", "guest"
# Who spoke, by the assurance-level table: a person named, or an unrecognised voice (Whereabouts' guest or household)
SPEAKER_PERSON, SPEAKER_HOUSEHOLD, SPEAKER_GUEST = "person", "household", "guest"
UNRECOGNISED = (SPEAKER_HOUSEHOLD, SPEAKER_GUEST)
# The level each risk needs (0 none, 1 hint, 2 recognised, 3 proven)
LEVEL_NEEDED = {"low": 0, "medium": 2, "high": 3}
# whereabouts.assure: its event, the one purpose that can raise a voice to level 3, and how long a check counts
ASSURANCE_EVENT = "whereabouts_assurance"
ASSURE_KIDS_LIMITS = "kids_limits"
ASSURE_KEEP_SECONDS = 120
MAX_ASSURANCES = 50

LOW_DOMAINS = frozenset(
    {"light", "media_player", "timer", "weather", "todo", "shopping_list", "conversation", "calendar"}
)
# Locks are medium: fine for an identified kid, not for an unknown voice.
HIGH_DOMAINS = frozenset(
    {
        "alarm_control_panel",
        "camera",
        # Network
        "eero",
        "unifi",
        "network",
        # Admin and system
        "hassio",
        "backup",
        "update",
        "recorder",
        "logger",
        "system_log",
        "person",
        "zone",
    }
)
# homeassistant.* services that change the system rather than act on entities
SYSTEM_SERVICES = frozenset(
    {"restart", "stop", "reload_all", "reload_core_config", "reload_config_entry", "set_location", "update_entity"}
)
# Screen time: Hearth itself and the kid-control integrations
SCREEN_TIME_DOMAINS = frozenset({DOMAIN, "familylink", "microsoft_family_safety", "nintendo_parental_controls"})
PURCHASE_WORDS = ("purchase", "buy")
# Docket (the house's lists): its item services are as light as todo's; a whole list's are not. Deleting or emptying a
# list is high (an adult confirms); making, renaming or moving one (kind, location, owners, places, restore, undo) is
# medium. Its read (may) is low. Docket's service names aren't final, so its services are classed by their words, and
# any other is medium.
DOCKET = "docket"
DOCKET_BULK_WORDS = ("empty", "clear", "purge")
DOCKET_HIGH_WORDS = ("delete", *DOCKET_BULK_WORDS)
# Its reads; and releasing the changes its safety limit held back (deletes among them) is high
DOCKET_LOW_SERVICES = frozenset({"lists", "may", "journal"})
DOCKET_HIGH_SERVICES = frozenset({"apply_held"})

# Each answer: (allowed, step_up), from least to most restrictive
ALLOW = (True, None)
# Level 3 by voice alone isn't there: "do it on your phone" (its own login), or a Parent PIN where one can be typed
PHONE = (False, "phone")
APPROVAL = (False, "approval")
DENY = (False, None)
_RANK = {ALLOW: 0, PHONE: 1, APPROVAL: 2, DENY: 3}
_OUTCOME_REASON = {ALLOW: "allowed", PHONE: "phone_required", APPROVAL: "approval_required", DENY: "not_allowed"}

MAX_TEXT = 255
MAX_ENTITIES = 100

SCHEMA = vol.Schema(
    {
        vol.Optional("person"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("confidence"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0, max=1))),
        vol.Optional("source", default="voice_id"): vol.In(SOURCES),
        vol.Optional("action_class"): vol.In(RISKS),
        vol.Required("action"): vol.All(cv.string, vol.Length(max=MAX_TEXT), cv.service),
        vol.Optional("entity_ids"): vol.All(cv.ensure_list, vol.Length(max=MAX_ENTITIES), [cv.entity_id]),
        vol.Optional("satellite"): vol.All(cv.string, vol.Length(max=MAX_TEXT)),
        vol.Optional("turn_id"): vol.All(cv.string, vol.Length(max=MAX_TEXT)),
        vol.Optional("utterance_id"): vol.All(cv.string, vol.Length(max=MAX_TEXT)),
        vol.Optional("shadow"): cv.boolean,
        # From Whereabouts (who_spoke) for a voice nobody named: guest or household, and who could have spoken
        vol.Optional("unrecognised"): vol.Any(None, vol.In(UNRECOGNISED)),
        vol.Optional("could_be"): vol.All(cv.ensure_list, vol.Length(max=MAX_ENTITIES), [cv.entity_domain("person")]),
        # A whereabouts.assure check's id: Hearth reads its result from the whereabouts_assurance event
        vol.Optional("assure_id"): vol.Any(None, vol.All(cv.string, vol.Length(max=MAX_TEXT))),
    }
)


# The policy


def _floor(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        return None
    return float(value)


def effective_policy(options: Any) -> dict[str, Any]:
    """The voice policy from the entry options, defaults for whatever is missing or malformed."""
    raw = options.get(CONF_VOICE) if hasattr(options, "get") else None
    raw = raw if isinstance(raw, dict) else {}
    floors = dict(DEFAULT_FLOORS)
    given = raw.get("floors")
    for risk in RISKS:
        if isinstance(given, dict) and (value := _floor(given.get(risk))) is not None:
            floors[risk] = value
    people: dict[str, dict[str, Any]] = {}
    raw_people = raw.get("people")
    for person, settings in (raw_people.items() if isinstance(raw_people, dict) else ()):
        if not isinstance(person, str) or not person.startswith("person.") or not isinstance(settings, dict):
            continue
        one: dict[str, Any] = {"voice_is_permission": settings.get("voice_is_permission") is True}
        floor = settings.get("floor")
        if (value := _floor(floor)) is not None:
            one["floors"] = {risk: value for risk in RISKS}
        elif isinstance(floor, dict):
            own = {risk: v for risk in RISKS if (v := _floor(floor.get(risk))) is not None}
            if own:
                one["floors"] = own
        people[person] = one
    return {"mode": MODE_LOG_ONLY, "floors": floors, "people": dict(sorted(people.items()))}


def policy_version(policy: dict[str, Any]) -> str:
    """A short, stable hash of the effective policy."""
    text = json.dumps(policy, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def person_floor(policy: dict[str, Any], person: str | None, risk: str) -> float:
    own = policy["people"].get(person or "", {}).get("floors", {})
    return own.get(risk, policy["floors"][risk])


def voice_is_permission(policy: dict[str, Any], person: str | None) -> bool:
    return bool(policy["people"].get(person or "", {}).get("voice_is_permission"))


# Risk


GENERIC_DOMAINS = frozenset({"homeassistant"})


def _stricter_risk(a: str, b: str) -> str:
    return a if RISKS.index(a) >= RISKS.index(b) else b


def _domain_risk(domain: str, service: str) -> tuple[str, bool]:
    """(risk, screen time) of a service in [domain]."""
    if domain in SCREEN_TIME_DOMAINS:
        return HIGH, True
    if any(word in service for word in PURCHASE_WORDS):
        return HIGH, False
    if domain in HIGH_DOMAINS or (domain == "homeassistant" and service in SYSTEM_SERVICES):
        return HIGH, False
    if domain == DOCKET:
        return _docket_risk(service), False
    if domain in LOW_DOMAINS:
        return LOW, False
    return MEDIUM, False


def _docket_risk(service: str) -> str:
    # One item, even removed, is low; many at once (clearing or emptying) is the list's
    if "item" in service and not any(word in service for word in DOCKET_BULK_WORDS):
        return LOW
    if service in DOCKET_HIGH_SERVICES or any(word in service for word in DOCKET_HIGH_WORDS):
        return HIGH
    if service in DOCKET_LOW_SERVICES:
        return LOW
    return MEDIUM


def classify(hass: HomeAssistant, action: str, entity_ids: list[str]) -> tuple[str, bool]:
    """Hearth's (risk, screen time) of [action] on [entity_ids]: the strictest of the action's domain and each
    entity's (its domain and the integration it belongs to)."""
    domain, service = action.split(".", 1)
    risk, screen_time = _domain_risk(domain, service)
    if domain in GENERIC_DOMAINS and entity_ids and risk == MEDIUM:
        # homeassistant.turn_on and the like (what Assist's intents call) act on whatever they target: the
        # entities decide, not the generic domain.
        risk = LOW
    registry = er.async_get(hass)
    for entity_id in entity_ids:
        entity_domain = entity_id.split(".", 1)[0]
        one, screen = _domain_risk(entity_domain, service)
        entry = registry.async_get(entity_id)
        if entry is not None and entry.platform in SCREEN_TIME_DOMAINS:
            one, screen = HIGH, True
        risk = _stricter_risk(risk, one)
        screen_time = screen_time or screen
    return risk, screen_time


# Roles and the answer


def role_of(roles: Any, person: str | None) -> str:
    role = roles.get(person) if isinstance(roles, dict) and person else None
    return role if role in (ADULT, KID) else GUEST


def household_role(roles: Any, could_be: list[str] | None) -> str:
    """An unrecognised household voice's role: the strictest among the members who could have spoken (kid, then
    adult); every member on Hearth's page when that's not known or empty; guest when there's nobody."""
    members = [p for p, r in (roles.items() if isinstance(roles, dict) else ()) if r in (ADULT, KID)]
    possible = {role_of(roles, p) for p in (could_be or members)} & {ADULT, KID}
    if not possible:
        possible = {role_of(roles, p) for p in members} & {ADULT, KID}
    if KID in possible:
        return KID
    if ADULT in possible:
        return ADULT
    return GUEST


def rule(role: str, risk: str, screen_time: bool) -> tuple[bool, str | None]:
    if risk == LOW:
        return ALLOW
    if role == ADULT:
        return ALLOW if risk == MEDIUM else PHONE
    if role == KID:
        if screen_time:
            return APPROVAL
        return ALLOW if risk == MEDIUM else DENY
    return DENY


def _stricter(a: tuple[bool, str | None], b: tuple[bool, str | None]) -> tuple[bool, str | None]:
    return a if _RANK[a] >= _RANK[b] else b


def _assured(hass: HomeAssistant, assure_id: Any) -> bool:
    """Whether whereabouts.assure check [assure_id] passed for kids_limits, out of shadow mode, in the last
    ASSURE_KEEP_SECONDS (as its whereabouts_assurance event said)."""
    if not isinstance(assure_id, str) or not assure_id:
        return False
    seen = hass.data.get(_ASSURANCES, {}).get(assure_id)
    if seen is None or time.monotonic() - seen[0] > ASSURE_KEEP_SECONDS:
        return False
    result = seen[1]
    return (
        result.get("ok") is True
        and result.get("shadow") is False
        and result.get("purpose", ASSURE_KIDS_LIMITS) == ASSURE_KIDS_LIMITS
    )


def level_of(source: str, accepted: bool, named: bool, assured: bool) -> int:
    """The asker's assurance level for this action: 3 a login (or a voice with a passed assure), 2 a voice at its
    floor, 1 a hint (a voice below it, a room owner), 0 nobody."""
    if accepted:
        return 3 if source == "login" or assured else 2
    return 1 if named else 0


def decide(hass: HomeAssistant, options: Any, data: dict[str, Any]) -> dict[str, Any]:
    """The answer to a voice_may request [data] (already validated). Reads only."""
    policy = effective_policy(options)
    roles = options.get(CONF_ROLES, {})
    person = data.get("person")
    source = data.get("source", "voice_id")
    confidence = data.get("confidence")

    risk, screen_time = classify(hass, data["action"], data.get("entity_ids") or [])
    if hint := data.get("action_class"):
        risk = _stricter_risk(risk, hint)

    floor = person_floor(policy, person, risk)
    if person is None:
        accepted, why = False, "unknown_speaker"
    elif source == "login":
        accepted, why = True, None
    elif source == "voice_id" and confidence is not None and confidence >= floor:
        accepted, why = True, None
    elif source == "voice_id":
        accepted, why = False, "below_threshold"
    else:
        accepted, why = False, "weak_source"

    # An unrecognised voice: Whereabouts' guest, else the household's strictest possible role
    guest = data.get("unrecognised") == SPEAKER_GUEST
    unknown_role = GUEST if guest else household_role(roles, data.get("could_be"))
    speaker = SPEAKER_PERSON if accepted else (SPEAKER_GUEST if guest else SPEAKER_HOUSEHOLD)
    # A passed assure raises a recognised voice to level 3, for screen time only (kids_limits)
    assured = accepted and screen_time and source == "voice_id" and _assured(hass, data.get("assure_id"))
    level = level_of(source, accepted, person is not None and source != "none", assured)
    needed = LEVEL_NEEDED[risk]

    def at_level(answer: tuple[bool, str | None]) -> tuple[tuple[bool, str | None], bool]:
        """A role's [answer] held to the level: (answer, whether the level decided it). PHONE is the role's "only at
        level 3": it passes at that level."""
        if answer == PHONE:
            return (ALLOW, False) if level >= needed else (PHONE, True)
        if not answer[0] or level >= needed:
            return answer, False
        return PHONE, True

    unconfirmed, low_level = at_level(rule(unknown_role, risk, screen_time))
    run_as_user_id = None
    if not accepted:
        answer, role, would = unconfirmed, unknown_role, unconfirmed
        would_role = role
        reason = "level_too_low" if low_level else why
    else:
        role = role_of(roles, person)
        would_role = role
        identified, low_level = at_level(rule(role, risk, screen_time))
        would = identified
        if voice_is_permission(policy, person):
            answer = identified
            user_id = (state.attributes.get("user_id") if (state := hass.states.get(person)) else None)
            run_as_user_id = user_id if isinstance(user_id, str) else None
        else:
            answer = _stricter(identified, unconfirmed)
        if answer != identified:
            reason, role = "voice_permission_off", unknown_role
        elif low_level:
            reason = "level_too_low"
        elif answer == APPROVAL and role == KID and screen_time and risk == HIGH:
            reason = "screen_time_approval"
        else:
            reason = _OUTCOME_REASON[answer]

    # The kids' controls rule, for anyone not known to be an adult; enforced, not log only
    enforced = False
    if role != ADULT or would_role != ADULT:
        from .kid_controls import refusal

        refused = refusal(hass, data["action"], data.get("entity_ids") or [])
        if refused is not None:
            if role != ADULT and answer != APPROVAL:
                answer, reason, enforced = DENY, refused, True
            if would_role != ADULT and would != APPROVAL:
                would = DENY

    return {
        "allowed": answer[0],
        "step_up": answer[1],
        "run_as_user_id": run_as_user_id,
        "reason": reason,
        "role": role,
        "risk": risk,
        "mode": policy["mode"],
        "would_allow": would[0],
        "decision_id": uuid.uuid4().hex,
        "policy_version": policy_version(policy),
        "level": level,
        "level_needed": needed,
        "speaker": speaker,
        "enforced": enforced,
    }


_ASSURANCES = f"{DOMAIN}_assurances"


def _keep_assurances(hass: HomeAssistant) -> None:
    """Keeps the last whereabouts_assurance results by id (MAX_ASSURANCES, ASSURE_KEEP_SECONDS), for assure_id."""
    if _ASSURANCES in hass.data:
        return
    kept: dict[str, tuple[float, dict[str, Any]]] = {}
    hass.data[_ASSURANCES] = kept

    @callback
    def seen(event: Event) -> None:
        check_id = event.data.get("id")
        if not isinstance(check_id, str) or not check_id:
            return
        now = time.monotonic()
        for key in [k for k, (at, _r) in kept.items() if now - at > ASSURE_KEEP_SECONDS]:
            del kept[key]
        while len(kept) >= MAX_ASSURANCES:
            del kept[min(kept, key=lambda k: kept[k][0])]
        kept[check_id] = (now, dict(event.data))

    hass.bus.async_listen(ASSURANCE_EVENT, seen)


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.voice_may (response only): administrators and calls with no user (Mantel's) only."""
    _keep_assurances(hass)

    async def voice_may(call: ServiceCall) -> ServiceResponse:
        if (user_id := call.context.user_id) is not None:
            user = await hass.auth.async_get_user(user_id)
            if user is None or not user.is_active or not user.is_admin:
                raise Unauthorized(context=call.context, user_id=user_id)
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't loaded")
        request = {key: list(value) if isinstance(value, list) else value for key, value in call.data.items()}
        response = decide(hass, entries[0].options, request)
        hass.bus.async_fire(EVENT_VOICE_DECISION, {"request": request, "response": response}, context=call.context)
        _LOGGER.info(
            "Hearth voice_may %s: %s %s (%s risk) for %s via %s -> allowed=%s step_up=%s reason=%s would_allow=%s",
            response["decision_id"], request["action"], request.get("entity_ids") or [], response["risk"],
            request.get("person"), request.get("source"), response["allowed"], response["step_up"],
            response["reason"], response["would_allow"],
        )
        return response

    hass.services.async_register(
        DOMAIN, SERVICE_VOICE_MAY, voice_may, schema=SCHEMA, supports_response=SupportsResponse.ONLY
    )
