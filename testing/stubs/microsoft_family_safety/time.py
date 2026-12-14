"""Per child: each weekday's Windows allowed-hours start and end ("HH:MM:SS"; an end of 24:00 shows 23:59)."""

from __future__ import annotations

from datetime import time
from typing import Any

from homeassistant.components.time import TimeEntity

from . import forward
from .entity import FS_WEEKDAYS, ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        Bound(coordinator, account, day, bound)
        for account, child in coordinator.data["children"].items()
        if "Windows" in child["platforms"]
        for day in FS_WEEKDAYS
        for bound in ("start", "end")
    )


class Bound(ChildEntity, TimeEntity):
    def __init__(self, coordinator, account: str, day: str, bound: str) -> None:
        super().__init__(coordinator, account, f"interval_{day}_{bound}", f"{day.title()} {bound.title()}")
        self.day, self.bound = day, bound

    @property
    def _day(self) -> dict[str, Any] | None:
        return ((self.child.get("week") or {}).get("Windows") or {}).get(self.day)

    @property
    def native_value(self) -> time | None:
        day = self._day
        if not day:
            return None
        hour, minute, _ = (int(p) for p in day[self.bound].split(":"))
        return time(hour, minute)

    async def async_set_value(self, value: time) -> None:
        day = self._day or {}
        start = value if self.bound == "start" else time.fromisoformat(day.get("start", "00:00:00"))
        end = value if self.bound == "end" else time.fromisoformat(day.get("end", "23:59:00"))
        end_minutes = 1440 if (end.hour, end.minute) >= (23, 59) else end.hour * 60 + end.minute
        await forward(self.hass, "set_screentime_intervals", {
            "account_id": self.account, "platform": "Windows", "day_of_week": FS_WEEKDAYS.index(self.day),
            "start_hour": start.hour, "start_minute": 30 if start.minute >= 30 else 0,
            "end_hour": end_minutes // 60, "end_minute": 30 if end_minutes % 60 >= 30 else 0,
        })
