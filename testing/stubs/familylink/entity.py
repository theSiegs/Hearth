"""The stub's entity base: one per kid (on the kid's "Family Link Account" device) or per supervised device."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

DOMAIN = "familylink"
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# App lists are cut to fit Home Assistant's attribute budget, as the real integration does
MAX_ATTR_SIZE = 15000
TIME_LIMIT_CAPS = ("capabilityBedtime", "capabilityLockWithDeadline")
BONUS_CAPS = ("capabilityUnlockFor", "capabilityTimeLimitUnlockUntilLockDeadline")


def supports(device: dict[str, Any], caps: tuple[str, ...]) -> bool:
    found = device.get("capabilities") or []
    return not found or any(c in found for c in caps)


def cut(base: dict[str, Any], apps: list[dict[str, Any]]) -> dict[str, Any]:
    """[base] with as many [apps] as fit MAX_ATTR_SIZE; `truncated: true` when some didn't."""
    full = {**base, "apps": apps}
    if len(json.dumps(full).encode()) <= MAX_ATTR_SIZE:
        return full
    low, high = 0, len(apps)
    while low < high:
        mid = (low + high + 1) // 2
        if len(json.dumps({**base, "apps": apps[:mid], "truncated": True}).encode()) <= MAX_ATTR_SIZE:
            low = mid
        else:
            high = mid - 1
    return {**base, "apps": apps[:low], "truncated": True}


class ChildEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, child_id: str, key: str, name: str) -> None:
        super().__init__(coordinator)
        self.child_id = child_id
        self._attr_unique_id = f"{DOMAIN}_{child_id}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, child_id)})

    @property
    def child(self) -> dict[str, Any]:
        return self.coordinator.child(self.child_id) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.child(self.child_id))

    def child_attrs(self) -> dict[str, Any]:
        return {"child_id": self.child_id, "child_name": self.child.get("name")}


class DeviceEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, child_id: str, device: dict[str, Any], key: str, name: str | None) -> None:
        super().__init__(coordinator)
        self.child_id = child_id
        self.device_id = device["device_id"]
        self._attr_unique_id = f"{DOMAIN}_{child_id}_{self.device_id}" + (f"_{key}" if key else "")
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{child_id}_{self.device_id}")},
            name=device["name"],
            manufacturer="Google",
            model=device.get("model"),
            via_device=(DOMAIN, child_id),
        )

    @property
    def device(self) -> dict[str, Any]:
        return self.coordinator.device(self.child_id, self.device_id) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.device)

    def device_attrs(self) -> dict[str, Any]:
        child = self.coordinator.child(self.child_id) or {}
        return {
            "child_id": self.child_id,
            "child_name": child.get("name"),
            "device_id": self.device_id,
            "device_name": self.device.get("name"),
        }
