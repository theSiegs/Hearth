"""Per child: a lock per monitored platform (on = locked), the Account Lock (every Windows day 0) and Screen Time
Limits (on = limits enforced)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity

from . import forward
from .entity import ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities: list[Any] = []
    for account, child in coordinator.data["children"].items():
        entities += [PlatformLock(coordinator, account, p) for p in child["platforms"]]
        entities += [AccountLock(coordinator, account), Limits(coordinator, account)]
    async_add_entities(entities)


class PlatformLock(ChildEntity, SwitchEntity):
    def __init__(self, coordinator, account: str, platform: str) -> None:
        super().__init__(coordinator, account, f"platform_{platform.lower()}", f"{platform} Lock")
        self.fs_platform = platform

    @property
    def is_on(self) -> bool | None:
        return self.platform_state(self.fs_platform).get("blocked")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        found = self.platform_state(self.fs_platform)
        attrs = {
            "user_id": self.account,
            "platform": self.fs_platform,
            "blocked": found.get("blocked"),
            "hold": found.get("hold"),
            "override": found.get("override"),
            "override_until": found.get("override_until"),
            "allow_until": found.get("allow_until"),
        }
        if not self.hold_attributes:
            attrs.pop("hold")
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, "lock_platform", {"account_id": self.account, "platform": self.fs_platform,
                                                   "duration_hours": 24})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, "unlock_platform", {"account_id": self.account, "platform": self.fs_platform})


class AccountLock(ChildEntity, SwitchEntity):
    def __init__(self, coordinator, account: str) -> None:
        super().__init__(coordinator, account, "account_lock", "Lock")

    @property
    def is_on(self) -> bool | None:
        return self.child.get("account_locked")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account, "has_saved_policy": bool(self.child.get("has_saved_policy"))}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, "account_lock", {"account_id": self.account, "on": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, "account_lock", {"account_id": self.account, "on": False})


class Limits(ChildEntity, SwitchEntity):
    def __init__(self, coordinator, account: str) -> None:
        # The same unique id string as the Screen Time Policy sensor, in another domain (as the fork's)
        super().__init__(coordinator, account, "screentime_policy", "Screen Time Limits")

    @property
    def is_on(self) -> bool | None:
        return self.child.get("limits_enabled")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"user_id": self.account, "has_saved_policy": bool(self.child.get("has_saved_policy"))}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await forward(self.hass, "limits_switch", {"account_id": self.account, "on": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await forward(self.hass, "limits_switch", {"account_id": self.account, "on": False})
