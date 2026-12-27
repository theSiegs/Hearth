"""hearth.voice_may: whether a voice action may run, for Mantel to log (docs/home-assistant-integration.md, Voice may).

Phase A is log only: Mantel asks before a medium or high risk voice action and logs the answer. Nothing here is
enforced, and the service never changes anything: it reads the options, the person states and the entity registry,
fires one `hearth_voice_decision` event and logs one line.

- Risk: Hearth's class of the action and of each entity it names (the stricter one wins), and the caller's hint if
  that's stricter still. An unknown domain is medium.
- Identity: a login names the person outright; a voice id names them at or above their confidence floor for the risk.
  An adult's voice id also names them, below low or medium's floor, when Whereabouts graded the turn `sure` for that
  same person (`voice_level`, `voice_level_person`, from who_spoke; owner, 2026-12-20, T-175); never at high risk, never
  for a kid. Anything else (no person, a room owner, no source, below the floor) is unrecognised, and Whereabouts' answer says
  which kind (`speaker_role`; Hearth only looks up roles, it scores nothing):
  - a guest when Whereabouts says so (`unrecognised: guest`): guest rules;
  - a likely kid: a kid named below the floor, or no adult among the members who could have spoken (`could_be`):
    kid rules;
  - unknown: an adult could have spoken (or a voice id named an adult below the floor). Everyday things are allowed
    at any level; serious ones (`serious_entity`, `serious_action`, high risk) need a known adult: refused, enforced, "do it
    on your phone". The kids' rule is read for them with `voice_everyday` passing `kid_blocked` (kid_controls.py);
  - Whereabouts didn't say (no person, no `unrecognised`, no `could_be`): every member could have spoken, and it
    fails closed to the household's strictest role, as before.
- Assurance levels (docs/contracts/assurance-levels.md): the asker's `level` for this action (0 none, 1 a hint, 2 a
  voice at the floor, 3 a login, or a voice with a passed whereabouts.assure for the action's purpose: kids_limits on a
  screen time action, purchases on a purchase; owner, 2026-12-20, T-177)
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
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .may import CONTRACT as MAY_CONTRACT, fold_aliases
from .auth import ADMIN_OR_SYSTEM, async_check_tier, from_here
from .const import CONF_ROLES, DOMAIN

_LOGGER = logging.getLogger(__name__)

SERVICE_VOICE_MAY = "voice_may"
EVENT_VOICE_DECISION = "hearth_voice_decision"
# Options: {"mode", "floors": {risk: 0..1}, "people": {person: {"floor": 0..1 or {risk: 0..1}, "voice_is_permission"}}}
CONF_VOICE = "voice"

LOW, MEDIUM, HIGH = "low", "medium", "high"
RISKS = (LOW, MEDIUM, HIGH)
# On the voice model's scale (real matches 0.5-0.75; worst cross-match in the house 0.47): owner, 2026-12-20, T-175
DEFAULT_FLOORS = {LOW: 0.5, MEDIUM: 0.55, HIGH: 0.65}
MODE_LOG_ONLY = "log_only"
# Reserved for a later phase; read as log_only until then
MODE_ENFORCE = "enforce"

SOURCES = ("voice_id", "room_owner", "login", "none")
ADULT, KID, GUEST = "adult", "kid", "guest"
# An unrecognised voice an adult could have given: everyday things only (owner, 2026-12-18, T-170)
UNKNOWN = "unknown"
# Who spoke, by the assurance-level table: a person named, or an unrecognised voice (Whereabouts' guest or household)
SPEAKER_PERSON, SPEAKER_HOUSEHOLD, SPEAKER_GUEST = "person", "household", "guest"
UNRECOGNISED = (SPEAKER_HOUSEHOLD, SPEAKER_GUEST)
# The level each risk needs (0 none, 1 hint, 2 recognised, 3 proven)
LEVEL_NEEDED = {"low": 0, "medium": 2, "high": 3}
# Whereabouts' who_spoke grades (level): only "sure" counts, and only for an adult below high risk (T-175)
VOICE_LEVELS = ("sure", "fused", "unsure", "nobody")
VOICE_SURE = "sure"
# whereabouts.assure: its event, the one purpose that can raise a voice to level 3, and how long a check counts
ASSURANCE_EVENT = "whereabouts_assurance"
ASSURE_KIDS_LIMITS = "kids_limits"
# ... and the one for a purchase (a service named "purchase" or "buy", high for no other reason): owner, 2026-12-20
ASSURE_PURCHASES = "purchases"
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
# Serious for an unknown speaker though medium for everyone else: locks, the alarm, thermostats and water heaters,
# valves, and doors (garage, door and gate covers, or a cover with no class); every high risk action too
SERIOUS_DOMAINS = frozenset({"lock", "alarm_control_panel", "climate", "water_heater", "valve"})
SERIOUS_COVER_CLASSES = frozenset({"garage", "door", "gate"})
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

SCHEMA = vol.All(
  # may_act_as's words work too (may.py): actor for person, actor_source for source
  fold_aliases({"actor": "person", "actor_source": "source"}),
  vol.Schema(
    {
        vol.Optional("person"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("actor"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("actor_source"): vol.In(SOURCES),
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
        # Whereabouts' who_spoke grade for the turn and the person it graded, passed through unchanged
        vol.Optional("voice_level"): vol.Any(None, vol.In(VOICE_LEVELS)),
        vol.Optional("voice_level_person"): vol.Any(None, cv.entity_domain("person")),
    }
  ),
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


def _domain_risk(domain: str, service: str, purchases: bool = True) -> tuple[str, bool]:
    """(risk, screen time) of a service in [domain]; without [purchases], a purchase's words don't count."""
    if domain in SCREEN_TIME_DOMAINS:
        return HIGH, True
    if purchases and any(word in service for word in PURCHASE_WORDS):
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


def serious_entity(domain: str, device_class: str | None) -> bool:
    """Whether acting on an entity of [domain] (a cover's [device_class]) needs a known adult when the speaker is
    unknown."""
    if domain in SERIOUS_DOMAINS or domain in HIGH_DOMAINS or domain in SCREEN_TIME_DOMAINS:
        return True
    return domain == "cover" and (device_class is None or device_class in SERIOUS_COVER_CLASSES)


def serious_action(domain: str, service: str) -> bool:
    """Whether calling [domain].[service] needs a known adult when the speaker is unknown (a cover's call is judged
    by the cover it acts on)."""
    return domain in SERIOUS_DOMAINS or _domain_risk(domain, service)[0] == HIGH


def is_purchase(hass: HomeAssistant, action: str, entity_ids: list[str]) -> bool:
    """Whether [action] is a purchase and nothing else makes it high: a purchase's assure covers only that."""
    service = action.split(".", 1)[1]
    if not any(word in service for word in PURCHASE_WORDS):
        return False
    risk, screen_time = classify(hass, action, entity_ids, purchases=False)
    return risk != HIGH and not screen_time


def classify(hass: HomeAssistant, action: str, entity_ids: list[str], purchases: bool = True) -> tuple[str, bool]:
    """Hearth's (risk, screen time) of [action] on [entity_ids]: the strictest of the action's domain and each
    entity's (its domain and the integration it belongs to)."""
    domain, service = action.split(".", 1)
    risk, screen_time = _domain_risk(domain, service, purchases)
    if domain in GENERIC_DOMAINS and entity_ids and risk == MEDIUM:
        # homeassistant.turn_on and the like (what Assist's intents call) act on whatever they target: the
        # entities decide, not the generic domain.
        risk = LOW
    registry = er.async_get(hass)
    for entity_id in entity_ids:
        entity_domain = entity_id.split(".", 1)[0]
        one, screen = _domain_risk(entity_domain, service, purchases)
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


def speaker_role(roles: Any, data: dict[str, Any], named: str | None) -> str:
    """An unrecognised voice's role, from Whereabouts' answer in [data] and the person [named] below the floor (if
    any): guest, kid (likely: a kid named, or no adult who could have spoken), unknown (an adult could have, or a
    voice id named an adult), or, when Whereabouts didn't say, the household's strictest role."""
    if data.get("unrecognised") == SPEAKER_GUEST:
        return GUEST
    if named is not None and role_of(roles, named) == KID:
        return KID
    could_be = data.get("could_be") or []
    if could_be:
        if ADULT in {role_of(roles, p) for p in could_be}:
            return UNKNOWN
        return household_role(roles, could_be)
    if named is not None and data.get("source", "voice_id") == "voice_id" and role_of(roles, named) == ADULT:
        return UNKNOWN
    return household_role(roles, None)


def rule(role: str, risk: str, screen_time: bool, serious: bool = False) -> tuple[bool, str | None]:
    if risk == LOW:
        return ALLOW
    if role == UNKNOWN:
        if screen_time:
            return APPROVAL
        return PHONE if serious or risk == HIGH else ALLOW
    if role == ADULT:
        return ALLOW if risk == MEDIUM else PHONE
    if role == KID:
        if screen_time:
            return APPROVAL
        return ALLOW if risk == MEDIUM else DENY
    return DENY


def _stricter(a: tuple[bool, str | None], b: tuple[bool, str | None]) -> tuple[bool, str | None]:
    return a if _RANK[a] >= _RANK[b] else b


def _assured(hass: HomeAssistant, assure_id: Any, person: str | None, purpose: str) -> bool:
    """Whether whereabouts.assure check [assure_id] passed for [purpose], out of shadow mode, in the last
    ASSURE_KEEP_SECONDS (as its whereabouts_assurance event said), for [person] itself: a check of someone else's
    voice, or one that doesn't say whose or for what, never counts."""
    if not isinstance(assure_id, str) or not assure_id:
        return False
    seen = hass.data.get(_ASSURANCES, {}).get(assure_id)
    if seen is None or time.monotonic() - seen[0] > ASSURE_KEEP_SECONDS:
        return False
    result = seen[1]
    return (
        result.get("ok") is True
        and result.get("shadow") is False
        and result.get("purpose") == purpose
        and person is not None
        and result.get("person") == person
    )


def sure_adult(roles: Any, data: dict[str, Any], risk: str) -> bool:
    """Whereabouts graded the turn sure for the very person the voice id named, an adult, and the risk isn't high."""
    person = data.get("person")
    return (
        risk != HIGH
        and person is not None
        and data.get("voice_level") == VOICE_SURE
        and data.get("voice_level_person") == person
        and role_of(roles, person) == ADULT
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
    elif source == "voice_id" and sure_adult(roles, data, risk):
        # Whereabouts was sure it was this adult: at the floor for low and medium (T-175)
        accepted, why = True, None
    elif source == "voice_id":
        accepted, why = False, "below_threshold"
    else:
        accepted, why = False, "weak_source"

    # An unrecognised voice: as Whereabouts says (speaker_role); for a recognised one, what it would be unrecognised
    guest = data.get("unrecognised") == SPEAKER_GUEST
    named = person if person is not None and source != "none" and not accepted else None
    unknown_role = speaker_role(roles, data, named)
    speaker = SPEAKER_PERSON if accepted else (SPEAKER_GUEST if guest else SPEAKER_HOUSEHOLD)
    # The kids' rule read for an unknown speaker: serious things, and kid_blocked ones not marked everyday
    from .kid_controls import SERIOUS, refusal

    unknown_refused = (
        refusal(hass, data["action"], data.get("entity_ids") or [], unknown_speaker=True)
        if unknown_role == UNKNOWN
        else None
    )
    serious = unknown_refused == SERIOUS
    # Everyday things need no level from an unknown speaker; everything else keeps the risk's
    everyday = unknown_role == UNKNOWN and risk != HIGH and unknown_refused is None and not screen_time
    # A passed assure raises a recognised voice to level 3 for its purpose only: screen time (kids_limits) or a
    # purchase (purchases); never the alarm, cameras, the network, the system, people and zones, or Docket's deletes
    purpose = (
        ASSURE_KIDS_LIMITS
        if screen_time
        else ASSURE_PURCHASES if is_purchase(hass, data["action"], data.get("entity_ids") or []) else None
    )
    assured = (
        accepted and purpose is not None and source == "voice_id" and _assured(hass, data.get("assure_id"), person, purpose)
    )
    level = level_of(source, accepted, person is not None and source != "none", assured)
    needed = LEVEL_NEEDED[risk]

    def at_level(answer: tuple[bool, str | None], needs: int = needed) -> tuple[tuple[bool, str | None], bool]:
        """A role's [answer] held to the level: (answer, whether the level decided it). PHONE is the role's "only at
        level 3": it passes at that level."""
        if answer == PHONE:
            return (ALLOW, False) if level >= needs else (PHONE, True)
        if not answer[0] or level >= needs:
            return answer, False
        return PHONE, True

    unconfirmed, low_level = at_level(rule(unknown_role, risk, screen_time, serious), 0 if everyday else needed)
    run_as_user_id = None
    if not accepted:
        answer, role, would = unconfirmed, unknown_role, unconfirmed
        would_role = role
        reason = "level_too_low" if low_level else why
        if everyday:
            needed = 0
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

    # The kids' controls rule, for anyone not known to be an adult; enforced, not log only. An unknown speaker gets it
    # read for them, and a refusal of something serious is "do it on your phone"
    enforced = False
    if role != ADULT or would_role != ADULT:
        kid_refused = (
            refusal(hass, data["action"], data.get("entity_ids") or [])
            if KID in (role, would_role) or GUEST in (role, would_role)
            else None
        )

        def refused_for(who: str) -> str | None:
            return unknown_refused if who == UNKNOWN else kid_refused

        if role != ADULT and answer != APPROVAL:
            if (refused := refused_for(role)) is not None:
                answer, reason, enforced = (PHONE if refused == SERIOUS else DENY), refused, True
            elif role == UNKNOWN and not answer[0]:
                # Anything else an unknown speaker is refused (high risk) needs a known adult too
                reason, enforced = SERIOUS, True
        if would_role != ADULT and would != APPROVAL and refused_for(would_role) is not None:
            would = PHONE if refused_for(would_role) == SERIOUS else DENY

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
        # The shared core (may.py): ready, contract
        "ready": True,
        "contract": MAY_CONTRACT,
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

    hass.bus.async_listen(ASSURANCE_EVENT, from_here(seen))


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.voice_may (response only): administrators and calls with no user (Mantel's) only."""
    _keep_assurances(hass)

    async def voice_may(call: ServiceCall) -> ServiceResponse:
        await async_check_tier(hass, call.context, ADMIN_OR_SYSTEM)
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't loaded")
        request = {key: list(value) if isinstance(value, list) else value for key, value in call.data.items()}
        response = decide(hass, entries[0].options, request)
        hass.bus.async_fire(EVENT_VOICE_DECISION, {"request": request, "response": response}, context=call.context)
        _LOGGER.info(
            "Hearth voice_may %s: %s %s (%s risk) for %s via %s (%s, whereabouts %s) (could_be %s) as %s at level "
            "%s/%s -> allowed=%s step_up=%s reason=%s enforced=%s would_allow=%s",
            response["decision_id"], request["action"], request.get("entity_ids") or [], response["risk"],
            request.get("person"), request.get("source"), request.get("confidence"), request.get("voice_level"),
            request.get("could_be") or request.get("unrecognised"),
            response["role"], response["level"], response["level_needed"], response["allowed"], response["step_up"],
            response["reason"], response["enforced"], response["would_allow"],
        )
        return response

    hass.services.async_register(
        DOMAIN, SERVICE_VOICE_MAY, voice_may, schema=SCHEMA, supports_response=SupportsResponse.ONLY
    )
