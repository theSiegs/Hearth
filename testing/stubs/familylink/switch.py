"""School time, bedtime, Daily limit, unlimited apps in downtime and strict mode per kid; a switch per lockable
device (on = usable)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity

from . import forward
from .entity import ChildEntity, DeviceEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for child_id, child in coordinator.data["children"].items():
        entities += [
            PolicySwitch(coordinator, child_id, "school_time", "School Time", "school_switch", "school_time_today"),
            PolicySwitch(coordinator, child_id, "bedtime", "Bedtime", "bedtime_switch", "bedtime_today"),
            PolicySwitch(coordinator, child_id, "daily_limit", "Daily Limit", "daily_limit_switch", "daily_limit_switch"),
            DowntimeSwitch(coordinator, child_id),
            StrictSwitch(coordinator, child_id),
        ]
        for device in child["devices"]:
            if "capabilityOnDemandLockDevice" in (device.get("capabilities") or ["capabilityOnDemandLockDevice"]):
                entities.append(DeviceSwitch(coordinator, child_id, device))
    async_add_entities(entities)


class PolicySwitch(ChildEntity, SwitchEntity):
    """No child_id attribute, as the real ones: the child comes from the device they're on."""

    def __init__(self, coordinator, child_id: str, key: str, name: str, service: str, field: str) -> None:
        super().__init__(coordinator, child_id, key, name)
        self._service = service
        self._field = field

    @property
    def is_on(self) -> bool | None:
        return self.child.get("policies", {}).get(self._field)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self._service != "school_switch":
            return {}
        policies = self.child.get("policies", {})
        return {
            "school_time_enabled_weekly": policies.get("school_time_weekly"),
            "school_time_scheduled_today": policies.get("school_time_scheduled_today"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, self._service, {"child_id": self.child_id, "on": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, self._service, {"child_id": self.child_id, "on": False})


class DowntimeSwitch(ChildEntity, SwitchEntity):
    def __init__(self, coordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "downtime_unlimited_apps", "Unlimited Apps During Downtime")

    @property
    def is_on(self) -> bool | None:
        return self.child.get("policies", {}).get("downtime_unlimited_apps")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.child_attrs()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, "set_downtime_unlimited_apps", {"child_id": self.child_id, "allow": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, "set_downtime_unlimited_apps", {"child_id": self.child_id, "allow": False})


class StrictSwitch(ChildEntity, SwitchEntity):
    """Strict mode: always off in the lab (it would undo the parent's changes Hearth needs to see)."""

    def __init__(self, coordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "strict_mode", "Strict Mode")
        self._attr_is_on = False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {**self.child_attrs(), "rules": []}

    async def async_turn_on(self, **kwargs: Any) -> None:
        return None

    async def async_turn_off(self, **kwargs: Any) -> None:
        return None


class DeviceSwitch(DeviceEntity, SwitchEntity):
    """Named as the device (no entity name of its own); on = usable now."""

    _attr_has_entity_name = False

    def __init__(self, coordinator, child_id: str, device: dict[str, Any]) -> None:
        super().__init__(coordinator, child_id, device, "", device["name"])

    @property
    def is_on(self) -> bool | None:
        return self.device.get("usable")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.device
        return {
            **self.device_attrs(),
            "locked": d.get("locked"),
            "bedtime_active": d.get("bedtime_active"),
            "school_time_active": d.get("school_time_active"),
            "daily_limit_reached": d.get("daily_limit_reached"),
            "bonus_active": bool(d.get("bonus_minutes")),
            "bonus_minutes": d.get("bonus_minutes", 0),
            "remaining_minutes": d.get("remaining_minutes"),
            "lock_override_code": d.get("lock_override_code"),
            "model": d.get("model"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, "device_lock", {"child_id": self.child_id, "device_id": self.device_id, "lock": False})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, "device_lock", {"child_id": self.child_id, "device_id": self.device_id, "lock": True})
