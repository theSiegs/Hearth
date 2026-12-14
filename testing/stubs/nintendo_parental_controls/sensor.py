"""Per console: used screen time, screen time remaining, extended screen time (unavailable when there's none) and
last synced; per player: "<nickname> used screen time"."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory
from homeassistant.util import dt as dt_util

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for device_id, console in coordinator.data["consoles"].items():
        entities += [
            Minutes(coordinator, device_id, "playing_time", "Used screen time", "played"),
            Minutes(coordinator, device_id, "time_remaining", "Screen time remaining", "time_remaining"),
            Extended(coordinator, device_id),
            LastSync(coordinator, device_id),
        ]
        entities += [PlayerMinutes(coordinator, device_id, p["player_id"], p["nickname"]) for p in console["players"]]
    async_add_entities(entities)


class Minutes(ConsoleEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION

    def __init__(self, coordinator, device_id: str, key: str, name: str, field: str) -> None:
        super().__init__(coordinator, device_id, key, name)
        self._field = field
        if key == "playing_time":
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING

    @property
    def native_value(self) -> int | None:
        return self.console.get(self._field)


class Extended(ConsoleEntity, SensorEntity):
    """Extra playing time today: N minutes, -1 unlimited; unavailable when there's none."""

    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "time_extended", "Extended screen time")

    @property
    def available(self) -> bool:
        return super().available and self.console.get("time_extended") is not None

    @property
    def native_value(self) -> int | None:
        return self.console.get("time_extended")


class LastSync(ConsoleEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "last_sync", "Last synced")

    @property
    def native_value(self) -> datetime | None:
        value = self.console.get("last_sync")
        return dt_util.parse_datetime(value) if value else None


class PlayerMinutes(ConsoleEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, device_id: str, player_id: str, nickname: str) -> None:
        super().__init__(coordinator, device_id, "player_playing_time", f"{nickname} used screen time", player_id)

    @property
    def native_value(self) -> int | None:
        player = next((p for p in self.console.get("players", []) if p["player_id"] == self.player), None)
        return player["minutes"] if player else None
