"""Per child and platform (Windows, and the Xbox with Xbox features): Allowed Now, with the reason, the override in
force and who holds it (the fork's hold attribute)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity

from .entity import ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities = []
    for account, child in coordinator.data["children"].items():
        for platform in ("Windows", "Xbox"):
            if platform in child["platforms"] and (platform != "Xbox" or child.get("xbox_features")):
                entities.append(AllowedNow(coordinator, account, platform))
    async_add_entities(entities)


class AllowedNow(ChildEntity, BinarySensorEntity):
    def __init__(self, coordinator, account: str, platform: str) -> None:
        super().__init__(coordinator, account, f"{platform.lower()}_allowed_now", f"{platform} Allowed Now")
        self.fs_platform = platform

    @property
    def is_on(self) -> bool | None:
        return self.platform_state(self.fs_platform).get("allowed_now")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        found = self.platform_state(self.fs_platform)
        attrs = {
            "user_id": self.account,
            "platform": self.fs_platform,
            "reason": found.get("reason"),
            "allowance_minutes": found.get("allowance_minutes"),
            "used_minutes": found.get("used_minutes"),
            "in_allowed_hours": found.get("in_allowed_hours"),
            "hold": found.get("hold"),
            "override": found.get("override"),
            "override_until": found.get("override_until"),
            "allow_until": found.get("allow_until"),
        }
        if not self.hold_attributes:
            attrs.pop("hold")
        return attrs
