"""Per child: each weekday's Windows limit, and the Xbox's once the child's Xbox schedule is on (added when it comes
on; unavailable if it goes off again). Minutes; 1440 = no limit."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import callback

from . import forward
from .entity import FS_WEEKDAYS, ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def add_new() -> None:
        new = []
        for account, child in (coordinator.data or {}).get("children", {}).items():
            for platform in ("Windows", "Xbox"):
                key = f"{account}|{platform}"
                if key in added or not (child.get("week") or {}).get(platform):
                    continue
                added.add(key)
                new += [DayLimit(coordinator, account, platform, day) for day in FS_WEEKDAYS]
        if new:
            async_add_entities(new)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))


class DayLimit(ChildEntity, NumberEntity):
    _attr_native_min_value = 0
    _attr_native_max_value = 1440
    _attr_native_step = 15
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, account: str, platform: str, day: str) -> None:
        xbox = platform == "Xbox"
        super().__init__(coordinator, account, f"xbox_limit_{day}" if xbox else f"limit_{day}",
                         f"Xbox {day.title()} Limit" if xbox else f"{day.title()} Limit")
        self.fs_platform, self.day = platform, day

    @property
    def _day(self) -> dict[str, Any] | None:
        return ((self.child.get("week") or {}).get(self.fs_platform) or {}).get(self.day)

    @property
    def available(self) -> bool:
        return super().available and self._day is not None

    @property
    def native_value(self) -> float | None:
        day = self._day
        return float(day["limit"]) if day else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.fs_platform != "Xbox":
            return None
        day = self._day or {}
        return {"xbox_schedule_enabled": bool(day), "allowed_intervals": day.get("ranges", [])}

    async def async_set_native_value(self, value: float) -> None:
        minutes = int(value)
        await forward(self.hass, "set_screentime_limit", {
            "account_id": self.account, "platform": self.fs_platform, "day_of_week": FS_WEEKDAYS.index(self.day),
            "hours": minutes // 60, "minutes": minutes % 60,
        })
