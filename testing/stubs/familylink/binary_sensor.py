"""Per device: School time and bedtime running, daily limit reached. Unavailable while Google lists no time data for the
device."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity

from .entity import TIME_LIMIT_CAPS, DeviceEntity, supports


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for child_id, child in coordinator.data["children"].items():
        for device in child["devices"]:
            if supports(device, ("capabilitySchoolTimeMode",)):
                entities.append(Flag(coordinator, child_id, device, "schooltime_active", "School Time Active",
                                     "school_time_active", ("schooltime_start", "schooltime_end")))
            if supports(device, ("capabilityBedtime",)):
                entities.append(Flag(coordinator, child_id, device, "bedtime_active", "Bedtime Active",
                                     "bedtime_active", ("bedtime_start", "bedtime_end")))
            if supports(device, TIME_LIMIT_CAPS):
                entities.append(Flag(coordinator, child_id, device, "daily_limit_reached", "Daily Limit Reached",
                                     "daily_limit_reached", ()))
    async_add_entities(entities)


class Flag(DeviceEntity, BinarySensorEntity):
    def __init__(self, coordinator, child_id, device, key, name, field, attrs) -> None:
        super().__init__(coordinator, child_id, device, key, name)
        self._field = field
        self._attrs = attrs

    @property
    def available(self) -> bool:
        return super().available and bool(self.device.get("listed"))

    @property
    def is_on(self) -> bool | None:
        return bool(self.device.get(self._field))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = {**self.device_attrs(), **{a: self.device.get(a) for a in self._attrs}}
        if self._field == "daily_limit_reached":
            attrs["remaining_minutes"] = self.device.get("daily_limit_remaining")
        return attrs
