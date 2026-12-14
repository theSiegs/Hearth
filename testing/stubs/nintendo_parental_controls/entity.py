"""The stub's entity base: one HA device per console, the players' entities on it too. has_entity_name, so ids come
out as <domain>.<console>_<name>; unique ids are <console id>_<key> and <console id>_<player id>_<key>."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import write

DOMAIN = "nintendo_parental_controls"


class ConsoleEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, device_id: str, key: str, name: str, player: str | None = None) -> None:
        super().__init__(coordinator)
        self.device_id = device_id
        self.player = player
        self._attr_unique_id = f"{device_id}_{player}_{key}" if player else f"{device_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, device_id)})

    @property
    def console(self) -> dict[str, Any]:
        return self.coordinator.console(self.device_id) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.console) and bool(self.console.get("available", True))

    async def send(self, service: str, **body: Any) -> None:
        await write(self.coordinator, service, {"device_id": self.device_id, **body})
