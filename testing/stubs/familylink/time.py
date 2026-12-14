"""Each weekday's School time and bedtime start and end (weekly slots only, never today's override). Unavailable
when the weekday has no slot."""

from __future__ import annotations

from datetime import time
from typing import Any

from homeassistant.components.time import TimeEntity

from .entity import WEEKDAYS, ChildEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    coordinator = entry.runtime_data
    entities = []
    for child_id in coordinator.data["children"]:
        for iso in range(1, 8):
            for bound in ("start", "end"):
                entities.append(SlotTime(coordinator, child_id, "school", iso, bound))
                entities.append(SlotTime(coordinator, child_id, "bedtime", iso, bound))
    async_add_entities(entities)


class SlotTime(ChildEntity, TimeEntity):
    def __init__(self, coordinator, child_id: str, kind: str, iso: int, bound: str) -> None:
        key = f"schooltime_{iso}_{bound}" if kind == "school" else f"bedtime_{iso}_{bound}"
        label = "School Time" if kind == "school" else "Bedtime"
        super().__init__(coordinator, child_id, key, f"{WEEKDAYS[iso - 1].title()} {label} {bound.title()}")
        self.kind, self.iso, self.bound = kind, iso, bound

    @property
    def _slot(self) -> dict[str, Any] | None:
        slots = self.child.get("school_slots" if self.kind == "school" else "bedtime_slots") or {}
        return slots.get(str(self.iso))

    @property
    def available(self) -> bool:
        return super().available and self._slot is not None

    @property
    def native_value(self) -> time | None:
        slot = self._slot
        if not slot or not slot.get("enabled", True):
            return None
        hour, minute = (int(p) for p in slot[self.bound].split(":")[:2])
        return time(hour, minute)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        slot = self._slot or {}
        start = [int(p) for p in slot.get("start", "0:0").split(":")[:2]]
        end = [int(p) for p in slot.get("end", "0:0").split(":")[:2]]
        attrs = {**self.child_attrs(), "day": self.iso, "enabled": slot.get("enabled", True), "start": start,
                 "end": end}
        if self.kind == "school":
            attrs["windows"] = [f"{slot.get('start')}-{slot.get('end')}"] if slot else []
        return attrs

    async def async_set_value(self, value: time) -> None:
        return None
