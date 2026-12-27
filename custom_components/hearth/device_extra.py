"""Extra time on one device (docs/home-assistant-integration.md, Extra time on one device): hearth.add_bonus and
hearth.allow with a `device` (a target id, targets.py). The person's shared pool keeps counting, and every other
device still reads it; only that device may go past it, today.

    bonus  N more minutes there from now, pool or not, till midnight at most
    allow  a group open there until a time
    bedtime  bedtime lifted there until a time, nothing else (hearth.allow with bedtime: true)

A bonus of All screen time given while the person is in bedtime lifts bedtime on that device too, for its minutes from
now, also when daily time has less left. School time, a pause and blocks still hold there.

What it does depends on the device:

- A Hearth TV or phone (hearth:<id>): that device's state document shows the group with the minutes it has left
  there (a bonus: N less what that device used of the group since; an allow: the group isn't held there). A bedtime
  lift: that device's copy of the person's document isn't locked by bedtime (the schedule's Sleep, a bedtime lock
  entity) until then, and names its end as the next lock; a family pause and School time still lock. It never moves
  Family Link's bedtime, so the person's other devices still stop at bedtime, and their time there still counts.
- A Family Link device (fl:<id>): a Family Link bonus on that device (add_time_bonus), as Hearth gives for an allow
  of All screen time, so Google's own limit (the one Hearth sets to 0 when All screen time is out) lets that device
  alone go on; Google counts it down. Family Link's app pauses are the child's, every device's, so only All screen
  time can be given on one Family Link device. A bedtime lift: a bonus on that device once it's in bedtime (Family
  Link's, or Hearth's Sleep lock of the devices), for the lift's minutes but no more than All screen time has left;
  it waits through School time, a pause or daily time running out (native_sync._give_family_link).
- A Family Safety platform (fs:xbox, fs:windows): Hearth's lock of that platform is let go while it lasts, and
  Microsoft's own allowance gets extra time until then where it would stop it. By the clock: N minutes from now. A
  bedtime lift: only the schedule's Sleep lock of that platform is let go, and its allowed hours today move to cover
  the lift (no extra time: its daily allowance and Hearth's budget still hold it).
- A Switch (nintendo:<entity>): Hearth's hold of the Switch is let go while it lasts, and Nintendo's extra playing time
  is added where the Switch's own limit would stop it sooner (native_sync._give_switches). By the clock: N minutes
  from now. A bedtime lift: only the schedule's Sleep hold of the Switch is let go (its own bedtime alarm isn't moved).

Kept with Home Assistant's storage helper for today; a new day starts empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import secrets
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

BONUS = "bonus"
ALLOW = "allow"
BEDTIME = "bedtime"


@dataclass
class DeviceExtra:
    id: str
    person: str
    target: str
    via: str
    kind: str
    group: str
    until: datetime
    minutes: int | None = None
    # A Hearth device's bonus: that device's seconds in the group when it was given
    base_s: float = 0.0
    reason: str = ""
    # A bonus given in bedtime: bedtime is lifted on that device until then too
    bedtime_until: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "person": self.person,
            "target": self.target,
            "via": self.via,
            "kind": self.kind,
            "group": self.group,
            "until": self.until.isoformat(),
            "minutes": self.minutes,
            "base_s": self.base_s,
            "reason": self.reason,
            **({"bedtime_until": self.bedtime_until.isoformat()} if self.bedtime_until else {}),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DeviceExtra | None:
        until = dt_util.parse_datetime(raw.get("until") or "")
        if until is None:
            return None
        return cls(
            raw["id"], raw["person"], raw["target"], raw["via"], raw["kind"], raw["group"], until,
            raw.get("minutes"), float(raw.get("base_s") or 0.0), raw.get("reason") or "",
            dt_util.parse_datetime(raw.get("bedtime_until") or ""),
        )


class DeviceExtras:
    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"hearth.device_extra.{entry_id}")
        self.extras: dict[str, DeviceExtra] = {}
        self.day: str | None = None
        # Late devices given today (late_devices.py), so each is given once a night even when an adult ends it
        self.given: set[str] = set()

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        self.day = stored.get("day")
        self.given = set(stored.get("given") or [])
        for raw in stored.get("extras", []):
            if (extra := DeviceExtra.from_dict(raw)) is not None:
                self.extras[extra.id] = extra

    def _data(self) -> dict[str, Any]:
        return {"day": self.day, "extras": [e.to_dict() for e in self.extras.values()], "given": sorted(self.given)}

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 5)

    async def async_flush(self) -> None:
        await self._store.async_save(self._data())

    def add(
        self,
        person: str,
        target: str,
        via: str,
        kind: str,
        group: str,
        until: datetime,
        minutes: int | None = None,
        base_s: float = 0.0,
        reason: str | None = None,
        bedtime_until: datetime | None = None,
    ) -> DeviceExtra:
        self.prune()
        extra = DeviceExtra(
            f"dx_{secrets.token_hex(5)}", person, target, via, kind, group, until, minutes, base_s, (reason or "")[:80],
            bedtime_until,
        )
        self.extras[extra.id] = extra
        self._save()
        return extra

    def prune(self, now: datetime | None = None) -> bool:
        now = now or dt_util.now()
        today = now.date().isoformat()
        gone = [k for k, e in self.extras.items() if e.until <= now or self.day != today]
        new_day = self.day != today
        if new_day and self.given:
            self.given = set()
            self._save()
        self.day = today
        for key in gone:
            del self.extras[key]
        if gone:
            self._save()
        return bool(gone)

    def of(self, person: str, target: str | None = None) -> list[DeviceExtra]:
        now = dt_util.now()
        return [
            e
            for e in sorted(self.extras.values(), key=lambda e: (e.until, e.id))
            if e.person == person and e.until > now and (target is None or e.target == target)
        ]

    def end(self, extra_id: str | None, people: list[str] | None, target: str | None) -> list[DeviceExtra]:
        ended = [
            e
            for e in self.extras.values()
            if (extra_id is None or e.id == extra_id)
            and (people is None or e.person in people)
            and (target is None or e.target == target)
        ]
        for extra in ended:
            del self.extras[extra.id]
        if ended:
            self._save()
        return ended

    def mark_given(self, key: str) -> None:
        self.given.add(key)
        self._save()
