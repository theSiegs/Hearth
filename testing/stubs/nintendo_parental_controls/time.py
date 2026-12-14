"""Today's bedtime alarm (evening; shows the push extra time made) and bedtime end (morning); "00:00:00" = off."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        Bedtime(coordinator, device_id, key, name, which)
        for device_id in coordinator.data["consoles"]
        for key, name, which in (("bedtime_alarm", "Bedtime alarm", "alarm"), ("bedtime_end_time", "Bedtime end time",
                                                                               "end"))
    )


class Bedtime(ConsoleEntity, TimeEntity):
    def __init__(self, coordinator, device_id: str, key: str, name: str, which: str) -> None:
        super().__init__(coordinator, device_id, key, name)
        self._key = key
        self._which = which

    @property
    def native_value(self) -> time | None:
        value = self.console.get(self._key)
        return time.fromisoformat(value) if value else None

    async def async_set_value(self, value: time) -> None:
        await self.send("set_bedtime", which=self._which, value=value.strftime("%H:%M"))
