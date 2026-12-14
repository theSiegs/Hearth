"""The stub's entity base: every per-child entity sits on the child's "Family Safety Account" device. As the fork's,
names are full ("<first name> <thing>", no has_entity_name) and unique ids are <entry>_<account>_<key>."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

DOMAIN = "microsoft_family_safety"
FS_WEEKDAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")


def entity_domain(entity: Any) -> str:
    """The entity's domain (sensor, switch...), from the Home Assistant entity class it is."""
    return next(
        c.__module__.split(".")[2] for c in type(entity).__mro__ if c.__module__.startswith("homeassistant.components.")
    )


class ChildEntity(CoordinatorEntity):
    _attr_has_entity_name = False

    def __init__(self, coordinator, account: str, key: str, label: str) -> None:
        super().__init__(coordinator)
        self.account = account
        child = coordinator.child(account) or {}
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{account}_{key}"
        self._attr_name = f"{child.get('first_name', account)} {label}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account)})
        # The id from the full name alone (sensor.sam_screen_time), as the fork's come out; a newer Home Assistant
        # would put the device's name in front otherwise
        self.entity_id = f"{entity_domain(self)}.{slugify(self._attr_name)}"

    @property
    def child(self) -> dict[str, Any]:
        return self.coordinator.child(self.account) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.child(self.account))

    def platform_state(self, platform: str) -> dict[str, Any]:
        return (self.child.get("platform_state") or {}).get(platform) or {}

    @property
    def hold_attributes(self) -> bool:
        return bool(((self.coordinator.data or {}).get("knobs") or {}).get("hold_attributes", True))
