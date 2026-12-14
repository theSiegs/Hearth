"""Per child: Screen Time, Account Info, Applications, Pending Requests, Screen Time Policy, Windows and Xbox Time
Remaining, Xbox Screen Time; and the integration's Connection sensor."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass

from .entity import FS_WEEKDAYS, ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = [Connection(coordinator)]
    for account, child in coordinator.data["children"].items():
        entities += [
            ScreenTime(coordinator, account),
            AccountInfo(coordinator, account),
            Applications(coordinator, account),
            PendingRequests(coordinator, account),
            Policy(coordinator, account),
        ]
        if "Windows" in child["platforms"]:
            entities.append(TimeRemaining(coordinator, account, "Windows"))
        if child.get("xbox_features"):
            entities.append(XboxScreenTime(coordinator, account))
            entities.append(TimeRemaining(coordinator, account, "Xbox"))
    async_add_entities(entities)


class ScreenTime(ChildEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "screentime", "Screen Time")

    @property
    def native_value(self) -> int | None:
        return (self.child.get("screen_time") or {}).get("minutes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account, "apps": (self.child.get("screen_time") or {}).get("apps", [])}


class XboxScreenTime(ChildEntity, SensorEntity):
    _attr_native_unit_of_measurement = "min"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "xbox_screentime", "Xbox Screen Time")

    @property
    def native_value(self) -> int | None:
        return (self.child.get("screen_time") or {}).get("xbox_minutes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account}


class AccountInfo(ChildEntity, SensorEntity):
    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "info", "Account Info")

    @property
    def native_value(self) -> str:
        return f"{self.child.get('first_name')} {self.child.get('surname')}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account, "first_name": self.child.get("first_name"),
                "surname": self.child.get("surname")}


class Applications(ChildEntity, SensorEntity):
    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "app_count", "Applications")

    @property
    def native_value(self) -> int:
        return len(self.child.get("applications") or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        apps = self.child.get("applications") or []
        return {
            "user_id": self.account,
            "applications": apps,
            "paused_apps": self.child.get("paused_apps") or [],
            "apps": [a["app_name"] for a in apps],
        }


class PendingRequests(ChildEntity, SensorEntity):
    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "pending_requests", "Pending Requests")

    @property
    def native_value(self) -> int:
        return len(self.child.get("requests") or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account, "requests": self.child.get("requests") or []}


class Policy(ChildEntity, SensorEntity):
    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "screentime_policy", "Screen Time Policy")

    @property
    def native_value(self) -> str:
        if not self.child:
            return "unknown"
        return "enabled" if self.child.get("limits_enabled") else "disabled"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        week = self.child.get("week") or {}
        attrs: dict[str, Any] = {"user_id": self.account}
        for day in FS_WEEKDAYS:
            windows = (week.get("Windows") or {}).get(day)
            if windows:
                attrs[f"{day}_allowance"] = windows["allowance"]
                attrs[f"{day}_allowed_intervals"] = windows["slots"]
            xbox = (week.get("Xbox") or {}).get(day)
            if xbox and self.child.get("xbox_linked"):
                attrs[f"xbox_{day}_allowed_intervals"] = xbox["ranges"]
        attrs["today_only"] = self.child.get("today_only") or {}
        return attrs


class TimeRemaining(ChildEntity, SensorEntity):
    """Minutes left today on a platform; unknown when they can't be told."""

    _attr_native_unit_of_measurement = "min"

    def __init__(self, coordinator, account: str, platform: str) -> None:
        super().__init__(coordinator, account, f"{platform.lower()}_time_remaining", f"{platform} Time Remaining")
        self.fs_platform = platform

    @property
    def native_value(self) -> int | None:
        return self.platform_state(self.fs_platform).get("remaining_minutes")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        found = self.platform_state(self.fs_platform)
        attrs = {
            "user_id": self.account,
            "platform": self.fs_platform,
            "allowed_now": found.get("allowed_now"),
            "reason": found.get("reason"),
            "allowance_minutes": found.get("allowance_minutes"),
            "used_minutes": found.get("used_minutes"),
            "limits_enabled": found.get("limits_enabled"),
            "allowed_ranges": found.get("allowed_ranges") or [],
        }
        if found.get("reason") == "extra_time":
            attrs["extra_time_until"] = found.get("extra_time_until")
        return attrs


class Connection(SensorEntity):
    """The integration's own: connected, degraded or disconnected; reauth_required."""

    _attr_has_entity_name = False
    _attr_name = "Microsoft Family Safety Connection"

    def __init__(self, coordinator) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.entry.entry_id}_connection"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.coordinator.async_add_listener(self.async_write_ha_state))

    @property
    def should_poll(self) -> bool:
        return False

    async def async_update(self) -> None:
        await self.coordinator.async_request_refresh()

    @property
    def native_value(self) -> str:
        if not self.coordinator.last_update_success:
            return "disconnected"
        return ((self.coordinator.data or {}).get("connection") or {}).get("state", "connected")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        connection = (self.coordinator.data or {}).get("connection") or {}
        return {"reauth_required": bool(connection.get("reauth_required"))}

