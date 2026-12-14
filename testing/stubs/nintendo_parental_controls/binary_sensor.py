"""Playing (the build's own): on for playing_holdover minutes (10) after the console's, or a player's, minutes grew.
The first reading after a start only sets the baseline; a midnight drop isn't growth."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity

from .entity import ConsoleEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for device_id, console in coordinator.data["consoles"].items():
        entities.append(Playing(coordinator, device_id, "Playing"))
        entities += [Playing(coordinator, device_id, f"{p['nickname']} playing", p["player_id"])
                     for p in console["players"]]
    async_add_entities(entities)


class Playing(ConsoleEntity, BinarySensorEntity):
    def __init__(self, coordinator, device_id: str, name: str, player: str | None = None) -> None:
        super().__init__(coordinator, device_id, "playing", name, player)
        self._growth_key = f"{device_id}_{player}" if player else device_id

    @property
    def is_on(self) -> bool:
        return self.coordinator.playing(self._growth_key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.player:
            return None
        since = self.coordinator.last_increase(self._growth_key)
        return {"last_increase": since.isoformat() if since else None}
