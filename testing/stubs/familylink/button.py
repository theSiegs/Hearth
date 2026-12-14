"""Reset bonus, per device with bonus capabilities (Hearth's fallback when familylink.reset_bonus is missing)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity

from . import forward
from .entity import BONUS_CAPS, DeviceEntity, supports


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        ResetBonus(coordinator, child_id, device)
        for child_id, child in coordinator.data["children"].items()
        for device in child["devices"]
        if supports(device, BONUS_CAPS)
    )


class ResetBonus(DeviceEntity, ButtonEntity):
    def __init__(self, coordinator, child_id, device) -> None:
        super().__init__(coordinator, child_id, device, "reset_bonus", "Reset Bonus")

    async def async_press(self) -> None:
        await forward(self.hass, "reset_bonus", {"child_id": self.child_id, "device_id": self.device_id})
