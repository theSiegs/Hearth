"""Max screentime today: today's limit in minutes (-1 = no limit, 0 = no play). Writes today's regulation only; while
extra playing time runs it raises the library's raw error."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(MaxToday(coordinator, device_id) for device_id in coordinator.data["consoles"])


class MaxToday(ConsoleEntity, NumberEntity):
    _attr_native_min_value = -1
    _attr_native_max_value = 360
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "today_max_screentime", "Max screentime today")

    @property
    def native_value(self) -> float | None:
        value = self.console.get("limit")
        return float(value) if value is not None else None

    async def async_set_native_value(self, value: float) -> None:
        await self.send("set_limit", value=int(value))
