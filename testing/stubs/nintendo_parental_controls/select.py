"""Restriction mode: one limit every day ("daily") or one per weekday ("each_day_of_the_week")."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(TimerMode(coordinator, device_id) for device_id in coordinator.data["consoles"])


class TimerMode(ConsoleEntity, SelectEntity):
    _attr_options = ["daily", "each_day_of_the_week"]

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "timer_mode", "Restriction mode")

    @property
    def current_option(self) -> str | None:
        return self.console.get("timer_mode")

    async def async_select_option(self, option: str) -> None:
        await self.send("set_timer_mode", mode=option)
