"""Owner labels on what Hearth makes for a person, by the house's owner-label standard (docs/contracts/owner-labels.md):
`owner_<object id of the person>` (person.alex -> owner_alex) says whose a thing is, nothing more.

- Each person's device, "Hearth: <person>" (time left, locked, place and the rest of their entities), gets its
  person's owner label once, when Hearth first sees the device: at setup for the devices already there, and when a new
  one is made. Once only: a label someone takes off stays off. Readers find an entity's owner on its device when the
  entity has none of its own, so the entities don't each carry it.
- Hearth's chore lists (they have no device) carry it on the list itself, kept with the list labels (list_labels.py).
- Hearth never adds, moves or removes an owner label on anything it didn't make, and never takes one off.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .list_labels import ensure_label

_LOGGER = logging.getLogger(__name__)

OWNER_PREFIX = "owner_"
PERSON_PREFIX = "person:"
ICON = "mdi:account"


def device_entries(device: dr.DeviceEntry) -> set[str]:
    """The config entries a device belongs to: Home Assistant 2026.12 on gives each device one (config_entry_id) and
    deprecates the set (config_entries, gone in 2027.10); older ones have only the set."""
    if hasattr(device, "config_entry_id"):
        return {device.config_entry_id} if device.config_entry_id else set()
    return set(device.config_entries)


def owner_label_id(person: str) -> str:
    return f"{OWNER_PREFIX}{person.split('.', 1)[-1]}"


def owner_label_name(person_name: str) -> str:
    return f"Owner: {person_name}"


def person_of(device: dr.DeviceEntry) -> str | None:
    """The person whose Hearth device [device] is ("Hearth: <person>", household.person_identifier), else None."""
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and identifier.startswith(PERSON_PREFIX) and identifier[len(PERSON_PREFIX):]:
            return identifier[len(PERSON_PREFIX):]
    return None


class OwnerLabels:
    """Puts each person device's owner label on once; the devices it has done are kept over restarts."""

    def __init__(self, hass: HomeAssistant, entry_id: str, person_name: Callable[[str], str]) -> None:
        self.hass = hass
        self._entry_id = entry_id
        self._person_name = person_name
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"hearth.owner_labels.{entry_id}")
        # Device ids whose owner label Hearth has put on (or found on) once
        self.done: set[str] = set()

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        self.done = {d for d in stored.get("devices") or [] if isinstance(d, str)}

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"devices": sorted(self.done)}, 0)

    @callback
    def label_device(self, device_id: str) -> bool:
        """The owner label on the person device [device_id], the first time only; True when it was added."""
        if device_id in self.done:
            return False
        registry = dr.async_get(self.hass)
        device = registry.async_get(device_id)
        if device is None or self._entry_id not in device_entries(device):
            return False
        person = person_of(device)
        if person is None:
            return False
        label = ensure_label(self.hass, owner_label_id(person), owner_label_name(self._person_name(person)), ICON)
        if label is None:
            # Its id is taken under another name: left for next time, not marked done
            return False
        self.done.add(device_id)
        self._save()
        if label in device.labels:
            return False
        registry.async_update_device(device_id, labels=set(device.labels) | {label})
        return True

    @callback
    def async_start(self) -> Callable[[], None]:
        """Labels the person devices there now, and each one made later; returns the stop."""
        registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(registry, self._entry_id):
            self.label_device(device.id)

        @callback
        def made(event: Event) -> None:
            if event.data.get("action") == "create" and isinstance(device_id := event.data.get("device_id"), str):
                self.label_device(device_id)

        return self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, made)
