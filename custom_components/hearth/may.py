"""The "may I" answers' shared core and the assurance table (docs/contracts/may.md).

hearth.voice_may, hearth.may_act_as and hearth.kid_may_control each answer with their own fields, and all three
carry the same core: {allowed, reason, step_up, level, level_needed, ready, contract}. step_up is one of STEP_UPS or
None. Older field names still work as aliases (fold_aliases): voice_may takes actor and actor_source for person and
source, kid_may_control entity_ids for entity_id. Nothing was renamed.

hearth.assurance_table (response only, administrators or no user, as voice_may) gives the table of
docs/contracts/assurance-levels.md, so Mantel and Access Tiers read it instead of copying it: the levels, voice_may's
floors as configured now, the step-up words and the rows.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError

from .auth import ADMIN_OR_SYSTEM, async_check_tier
from .const import DOMAIN

CONTRACT = "may/1"
SERVICE_ASSURANCE_TABLE = "assurance_table"
# What would pass a refusal: do it on your phone (or a panel's PIN), an adult's approval, a panel's adult check
STEP_UPS = ("phone", "approval", "adult_check")
CORE = ("allowed", "reason", "step_up", "level", "level_needed", "ready", "contract")

LEVELS = [
    {"level": 0, "name": "none"},
    {"level": 1, "name": "hint"},
    {"level": 2, "name": "recognised"},
    {"level": 3, "name": "proven"},
]
# What each role needs, per row: a level (0-3), "never", "refused" or "approval" (a kid asks an adult); "by" lists
# what may give level 3 when it's limited (login: their own Home Assistant login; pin: a Parent PIN step-up;
# assure: a passed whereabouts.assure for the row's purpose)
ROWS: list[dict[str, Any]] = [
    {"id": "house_low", "risk": "low", "adult": 0, "kid": 0, "guest": 0},
    {"id": "mine_read", "risk": "low", "adult": 2, "kid": 2, "guest": "refused"},
    {"id": "mine_change", "risk": "low", "adult": 2, "kid": 2, "guest": "refused"},
    {"id": "others_private_read", "risk": None, "adult": "never", "kid": "never", "guest": "never"},
    {"id": "medium", "risk": "medium", "adult": 2, "kid": 2, "guest": "refused", "unknown": "everyday"},
    {"id": "security_system", "risk": "high", "adult": 3, "by": ["login", "pin"], "kid": "refused",
     "guest": "refused"},
    {"id": "purchases", "risk": "high", "adult": 3, "by": ["login", "pin", "assure"], "kid": "refused",
     "guest": "refused", "assure_purpose": "purchases"},
    {"id": "kids_limits", "risk": "high", "adult": 3, "by": ["login", "pin", "assure"], "kid": "approval",
     "guest": "refused", "assure_purpose": "kids_limits"},
    {"id": "docket_delete", "risk": "high", "adult": 3, "by": ["login", "pin"], "kid": "refused", "guest": "refused"},
    {"id": "act_as_low_stakes", "risk": None, "adult": 0, "kid": 0, "guest": 0},
    {"id": "act_as_kid", "risk": None, "adult": 2, "kid": 2, "guest": "refused"},
    {"id": "act_as_on_panel", "risk": None, "adult": 3, "by": ["pin"], "kid": 3, "guest": 3},
    {"id": "act_as_adult", "risk": None, "adult": "never", "kid": "never", "guest": "never"},
]


def with_core(answer: dict[str, Any], ready: bool = True) -> dict[str, Any]:
    """[answer] with the shared core's fields it lacks: ready, contract, and None for the rest."""
    for key in CORE:
        answer.setdefault(key, None)
    answer.setdefault("ready", ready)
    if answer["ready"] is None:
        answer["ready"] = ready
    answer["contract"] = CONTRACT
    return answer


def fold_aliases(aliases: dict[str, str]) -> Callable[[Any], Any]:
    """A validator, run before a service's schema: each alias's value moves to its field. Both given and different is
    refused; both the same is the field."""

    def fold(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        out = dict(value)
        for alias, field in aliases.items():
            if alias not in out:
                continue
            given = out.pop(alias)
            if field in out and out[field] != given:
                raise vol.Invalid(f"{alias} and {field} disagree: send one", path=[alias])
            out.setdefault(field, given)
        return out

    return fold


def assurance_table(hass: HomeAssistant, options: Any) -> dict[str, Any]:
    """hearth.assurance_table's answer: the table, with voice_may's floors as they are configured now."""
    from .voice_may import effective_policy

    policy = effective_policy(options)
    return {
        "contract": CONTRACT,
        "levels": LEVELS,
        "floors": dict(policy["floors"]),
        "step_ups": list(STEP_UPS),
        "rows": [dict(row) for row in ROWS],
    }


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.assurance_table (response only): administrators and calls with no user (Mantel's), as voice_may."""

    async def table(call: ServiceCall) -> ServiceResponse:
        await async_check_tier(hass, call.context, ADMIN_OR_SYSTEM)
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't loaded")
        return assurance_table(hass, entries[0].options)

    hass.services.async_register(
        DOMAIN, SERVICE_ASSURANCE_TABLE, table, schema=vol.Schema({}), supports_response=SupportsResponse.ONLY
    )
