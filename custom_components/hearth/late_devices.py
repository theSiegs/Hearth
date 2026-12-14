"""Late devices (docs/home-assistant-integration.md, Late devices): a kid's devices that stay open past bedtime every
night, until a time. For example, every Hearth TV until 22:00, while the kid's phones and tablets still stop at bedtime.

    late_devices: {person: {devices: [target id | "hearth:tvs"], until: "HH:MM", days: ["mon".."sun"]}}

`devices` takes the target ids that hearth.allow takes (targets.py), or "hearth:tvs" for every Hearth TV the kid has
that night, so a TV paired later is included. `days` is every day when it's left out.

Each night, each device gets the one-day bedtime lift that hearth.allow {device, bedtime: true, until} gives
(device_extra.py). Family Link's bedtime is never moved, so the kid's other devices stop as usual.

- The lift starts an hour before tonight's bedtime in Hearth's schedule, or at noon when Hearth's schedule has no
  bedtime tonight. It never starts at midnight, so the early-morning Sleep (00:00 to wake) isn't lifted.
- It isn't given when tonight's bedtime is already at or after the until time: there's nothing to lift.
- It's given once a night. An adult who ends it (hearth.allow_end) ends it for that night only, and it comes back
  the next night.
- The until time is the same evening, at most midnight. A lift doesn't run past midnight.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.helpers import config_validation as cv

from .const import CONF_ROLES
from .weekly import DAYS, weekday_key

if TYPE_CHECKING:
    from .household import Household

CONF_LATE_DEVICES = "late_devices"
ALL_TVS = "hearth:tvs"
# How long before tonight's bedtime the lift starts
LEAD = timedelta(hours=1)
# When Hearth's schedule has no bedtime tonight
NOON = 12 * 60
MAX_DEVICES = 20

_HHMM = vol.All(cv.string, vol.Match(r"^([01]\d|2[0-3]):[0-5]\d$"))

RULE = vol.Schema(
    {
        vol.Required("devices"): vol.All(
            [vol.All(cv.string, vol.Length(min=1, max=200))], vol.Length(min=1, max=MAX_DEVICES)
        ),
        vol.Required("until"): _HHMM,
        vol.Optional("days"): vol.All([vol.In(DAYS)], vol.Length(min=1, max=7)),
    }
)
SCHEMA = vol.Schema({cv.entity_domain("person"): RULE})


@dataclass(frozen=True)
class Due:
    person: str
    target: str
    until: datetime
    key: str


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def rules(options: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = options.get(CONF_LATE_DEVICES) or {}
    return raw if isinstance(raw, dict) else {}


def tonight_bedtime(household: Household, person: str, now: datetime) -> int | None:
    """Tonight's bedtime in Hearth's schedule, as minutes since midnight: the day's last change when it's a Sleep
    (a mode that allows nothing), as the Bedtime card reads it (weekly_ws.bedtime_view)."""
    modes = household.week.data.modes
    changes = household.week.resolve(person, now.date()).changes
    if changes and (modes.get(changes[-1][1]) or {}).get("allows") == "nothing":
        return int(changes[-1][0])
    return None


def devices_of(household: Household, person: str, wanted: list[str]) -> list[str]:
    """The rule's devices as target ids: "hearth:tvs" becomes each of the person's Hearth TVs. A device that isn't
    theirs (any more) is left out."""
    from .targets import targets_of

    targets = targets_of(household, person)
    ids = {t["id"] for t in targets}
    found: list[str] = []
    for device in wanted:
        if device == ALL_TVS:
            found += [t["id"] for t in targets if t["via"] == "hearth" and t["kind"] == "tv"]
        elif device in ids:
            found.append(device)
    return list(dict.fromkeys(found))


def due(household: Household, now: datetime, given: set[str]) -> list[Due]:
    """Tonight's lifts that should exist now and haven't been given today (keys in [given])."""
    found: list[Due] = []
    today = weekday_key(now.date())
    midnight = datetime.combine(now.date(), datetime.min.time(), now.tzinfo)
    minute = now.hour * 60 + now.minute
    for person, rule in rules(household.options).items():
        if (household.options.get(CONF_ROLES) or {}).get(person) == "adult":
            continue
        if today not in (rule.get("days") or DAYS):
            continue
        until = _minutes(rule["until"])
        bedtime = tonight_bedtime(household, person, now)
        if bedtime is not None and bedtime >= until:
            continue
        start = max(0, bedtime - int(LEAD.total_seconds() // 60)) if bedtime is not None else NOON
        if not start <= minute < until:
            continue
        for target in devices_of(household, person, rule["devices"]):
            key = f"{person}|{target}|{rule['until']}"
            if key not in given:
                found.append(Due(person, target, midnight + timedelta(minutes=until), key))
    return found


def view(household: Household, person: str) -> dict[str, Any]:
    """For the Bedtime card: {rule, devices [{id, name, kind}]}: the rule as set (or None) and the devices it may
    name (Hearth's own TVs and phones, Family Link's devices, Family Safety's platforms and the Switches)."""
    from .targets import targets_of

    rule = rules(household.options).get(person)
    return {
        "rule": rule,
        "devices": [{"id": t["id"], "name": t["name"], "kind": t["kind"]} for t in targets_of(household, person)],
    }
