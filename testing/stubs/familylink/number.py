"""Each weekday's daily limit (state = today's effective minutes for today, the weekly row otherwise)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity, NumberMode

from . import forward
from .entity import WEEKDAYS, ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        WeekdayLimit(coordinator, child_id, iso)
        for child_id in coordinator.data["children"]
        for iso in range(1, 8)
    )


class WeekdayLimit(ChildEntity, NumberEntity):
    _attr_native_min_value = 0
    _attr_native_max_value = 1440
    _attr_native_step = 5
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, child_id: str, iso: int) -> None:
        super().__init__(coordinator, child_id, f"daily_limit_{iso}", f"{WEEKDAYS[iso - 1].title()} Limit")
        self.iso = iso

    @property
    def _day(self) -> dict[str, Any]:
        return self.child.get("week", {}).get(str(self.iso)) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self._day)

    @property
    def native_value(self) -> float | None:
        value = self._day.get("effective_minutes")
        return float(value) if value is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        day = self._day
        return {
            **self.child_attrs(),
            "day": self.iso,
            "day_name": WEEKDAYS[self.iso - 1].title(),
            "weekly_minutes": day.get("weekly_minutes"),
            "override_minutes": day.get("override_minutes"),
            "applied_override": day.get("applied_override"),
            "source": day.get("source"),
            "enabled": day.get("enabled"),
        }

    async def async_set_native_value(self, value: float) -> None:
        await forward(self.hass, "set_daily_limit", {"child_id": self.child_id, "daily_minutes": int(value),
                                                     "day": self.iso})
