"""Screen time per kid and per device, the four app lists, and per-device limit, remaining and bonus."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass

from .entity import BONUS_CAPS, TIME_LIMIT_CAPS, ChildEntity, DeviceEntity, cut, supports

# key in the snapshot's "apps", unique-id key, name; the last two report attributes {} when empty
LISTS = (
    ("blocked", "blocked_apps", "Blocked Apps", False),
    ("with_limits", "apps_with_limits", "Apps With Time Limits", False),
    ("without_limits", "apps_without_limits", "Apps Without Limits", True),
    ("always_allowed", "always_allowed_apps", "Always Allowed Apps", True),
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for child_id, child in coordinator.data["children"].items():
        entities.append(ChildScreenTime(coordinator, child_id))
        entities.append(InstalledApps(coordinator, child_id))
        entities += [AppList(coordinator, child_id, *spec) for spec in LISTS]
        for device in child["devices"]:
            if supports(device, ("capabilityAppActivity",)):
                entities.append(DeviceScreenTime(coordinator, child_id, device))
            if supports(device, TIME_LIMIT_CAPS):
                entities.append(DeviceRemaining(coordinator, child_id, device))
                entities.append(DeviceLimit(coordinator, child_id, device))
            if supports(device, BONUS_CAPS):
                entities.append(DeviceBonus(coordinator, child_id, device))
    async_add_entities(entities)


class ChildScreenTime(ChildEntity, SensorEntity):
    """The usual enforcer entity in Hearth: today's minutes on every device, with the per-app breakdown."""

    _attr_native_unit_of_measurement = "min"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "screen_time_total", "Daily Screen Time")

    @property
    def native_value(self) -> float | None:
        return self.child.get("usage", {}).get("minutes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        by_device = {d["device_id"]: {"name": d["name"], "minutes": d.get("used_minutes")}
                     for d in self.child.get("devices", [])}
        return {**cut({**self.child_attrs(), "by_device": by_device}, self.child.get("usage", {}).get("apps", []))}


class InstalledApps(ChildEntity, SensorEntity):
    def __init__(self, coordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "app_count", "Installed Apps")

    @property
    def native_value(self) -> int:
        return sum(len(v) for v in self.child.get("apps", {}).values())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        lists = self.child.get("apps", {})
        return {**self.child_attrs(), **{f"{k}_count": len(v) for k, v in lists.items()}}


class AppList(ChildEntity, SensorEntity):
    def __init__(self, coordinator, child_id: str, key: str, unique: str, name: str, empty_bare: bool) -> None:
        super().__init__(coordinator, child_id, unique, name)
        self._key = key
        self._empty_bare = empty_bare

    @property
    def _apps(self) -> list[dict[str, Any]]:
        return self.child.get("apps", {}).get(self._key, [])

    @property
    def native_value(self) -> int:
        return len(self._apps)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        apps = self._apps
        if not apps and self._empty_bare:
            return {}
        base = {**self.child_attrs(), "count": len(apps)}
        if self._key == "with_limits":
            base["paused_apps"] = self.child.get("paused_apps", [])
        return cut(base, apps)


class DeviceScreenTime(DeviceEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, child_id: str, device: dict[str, Any]) -> None:
        super().__init__(coordinator, child_id, device, "daily_screen_time", "Daily Screen Time")

    @property
    def native_value(self) -> float | None:
        return self.device.get("used_minutes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return cut({**self.device_attrs(), "capabilities": self.device.get("capabilities", [])},
                   self.device.get("apps", []))


class DeviceRemaining(DeviceEntity, SensorEntity):
    """Minutes left; unknown when the device has no daily limit and no bonus."""

    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, child_id: str, device: dict[str, Any]) -> None:
        super().__init__(coordinator, child_id, device, "screen_time_remaining", "Screen Time Remaining")

    @property
    def native_value(self) -> float | None:
        return self.device.get("remaining_minutes") if self.device.get("listed") else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.device
        return {**self.device_attrs(), "total_allowed_minutes": d.get("total_allowed_minutes"),
                "used_minutes": d.get("used_minutes"), "daily_limit_enabled": d.get("daily_limit_enabled"),
                "daily_limit_minutes": d.get("daily_limit_minutes")}


class DeviceLimit(DeviceEntity, SensorEntity):
    """Today's applied limit; unknown while the limit is off, and unknown with no `enabled` when Google lists no time
    data for the device (a newly supervised one)."""

    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, child_id: str, device: dict[str, Any]) -> None:
        super().__init__(coordinator, child_id, device, "daily_limit", "Daily Limit")

    @property
    def native_value(self) -> int | None:
        d = self.device
        return d.get("daily_limit_minutes") if d.get("listed") and d.get("daily_limit_enabled") else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.device
        if not d.get("listed"):
            return self.device_attrs()
        return {**self.device_attrs(), "enabled": d.get("daily_limit_enabled"),
                "configured_minutes": d.get("daily_limit_minutes")}


class DeviceBonus(DeviceEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, child_id: str, device: dict[str, Any]) -> None:
        super().__init__(coordinator, child_id, device, "active_bonus", "Active Bonus")

    @property
    def native_value(self) -> int:
        return int(self.device.get("bonus_minutes") or 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.device
        return {**self.device_attrs(), "has_bonus": bool(d.get("bonus_minutes")),
                "bonus_granted_at": d.get("bonus_granted_ms")}
