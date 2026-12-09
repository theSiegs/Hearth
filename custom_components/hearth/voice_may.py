"""hearth.voice_may: whether a voice action may run, for Mantel to log (docs/home-assistant-integration.md, Voice may).

Phase A is log only: Mantel asks before a medium or high risk voice action and logs the answer. Nothing here is
enforced, and the service never changes anything: it reads the options, the person states and the entity registry,
fires one `hearth_voice_decision` event and logs one line.

- Risk: Hearth's class of the action and of each entity it names (the stricter one wins), and the caller's hint if
  that's stricter still. An unknown domain is medium.
- Identity: a login names the person outright; a voice id names them at or above their confidence floor for the risk.
  Anything else (no person, a room owner, no source, below the floor) is the most restrictive role at home.
- Roles: an adult confirms a high risk action; a kid asks for approval for a medium one and for screen time, and is
  refused the rest of high; a guest (no role, or no one known) does only low risk.
- Voice is permission (per person, off by default): off, a recognized voice may restrict the answer but never makes
  it more permissive than the unrecognized one (the most restrictive role at home). `would_allow` is the answer with
  it on.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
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
CONFIRM = (False, "confirm")
APPROVAL = (False, "approval")
DENY = (False, None)
_RANK = {ALLOW: 0, CONFIRM: 1, APPROVAL: 2, DENY: 3}
_OUTCOME_REASON = {ALLOW: "allowed", CONFIRM: "confirm_required", APPROVAL: "approval_required", DENY: "not_allowed"}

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


def role_at_home(hass: HomeAssistant, roles: Any) -> str:
    """The most restrictive role among the people at home who have one (kid, then adult); guest if none."""
    home = {role_of(roles, s.entity_id) for s in hass.states.async_all("person") if s.state == "home"}
    if KID in home:
        return KID
    if ADULT in home:
        return ADULT
    return GUEST


def rule(role: str, risk: str, screen_time: bool) -> tuple[bool, str | None]:
    if risk == LOW:
        return ALLOW
    if role == ADULT:
        return ALLOW if risk == MEDIUM else CONFIRM
    if role == KID:
        if screen_time:
            return APPROVAL
        return ALLOW if risk == MEDIUM else DENY
    return DENY


def _stricter(a: tuple[bool, str | None], b: tuple[bool, str | None]) -> tuple[bool, str | None]:
    return a if _RANK[a] >= _RANK[b] else b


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

    home_role = role_at_home(hass, roles)
    unconfirmed = rule(home_role, risk, screen_time)
    run_as_user_id = None
    if not accepted:
        answer, role, would = unconfirmed, home_role, unconfirmed
        reason = why
    else:
        role = role_of(roles, person)
        identified = would = rule(role, risk, screen_time)
        if voice_is_permission(policy, person):
            answer = identified
            user_id = (state.attributes.get("user_id") if (state := hass.states.get(person)) else None)
            run_as_user_id = user_id if isinstance(user_id, str) else None
        else:
            answer = _stricter(identified, unconfirmed)
        if answer != identified:
            reason, role = "voice_permission_off", home_role
        elif answer == APPROVAL and role == KID and screen_time and risk == HIGH:
            reason = "screen_time_approval"
        else:
            reason = _OUTCOME_REASON[answer]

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
    }


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.voice_may (response only): administrators and calls with no user (Mantel's) only."""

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
