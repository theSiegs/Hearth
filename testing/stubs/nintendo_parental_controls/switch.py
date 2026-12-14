"""Suspend software: on = restriction mode FORCED_TERMINATION (the console suspends at the limit), off = ALARM."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(Suspend(coordinator, device_id) for device_id in coordinator.data["consoles"])


class Suspend(ConsoleEntity, SwitchEntity):
    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "suspend_software", "Suspend software")

    @property
    def is_on(self) -> bool | None:
        return self.console.get("suspend")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.send("set_suspend", on=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.send("set_suspend", on=False)
