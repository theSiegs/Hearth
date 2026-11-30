"""Household roles on the person entities: Hearth's options are the one source of who is an adult and who is a kid
(CONF_ROLES), and each person entity carries the matching label, `adult` or `kid`, for other integrations to read
(Mantel, Pigeon, message-hub) without depending on Hearth's code. No label means unknown.

The labels are made when missing. A person with a role gets its label and loses the other; a person with no role loses
both; other labels stay. A hand edit of a person's labels (or a label deleted) is put back, since the options are the
source. A person entity with no registry entry (one from YAML) can't carry labels and is skipped.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

_LOGGER = logging.getLogger(__name__)

PERSON = "person"
ROLES = ("adult", "kid")
LABELS = {
    "adult": ("Adult", "mdi:account-tie", "An adult of the household (set by Hearth from its people; edits are put back)"),
    "kid": ("Kid", "mdi:account-child", "A kid of the household (set by Hearth from its people; edits are put back)"),
}


def ensure_labels(hass: HomeAssistant) -> dict[str, str]:
    """The label id of each role, made when missing (found by id first, then by name)."""
    registry = lr.async_get(hass)
    out: dict[str, str] = {}
    for role, (name, icon, description) in LABELS.items():
        label = registry.async_get_label(role) or registry.async_get_label_by_name(name)
        if label is None:
            label = registry.async_create(name, icon=icon, description=description)
        out[role] = label.label_id
    return out


@callback
def apply(hass: HomeAssistant, roles: Mapping[str, Any]) -> list[str]:
    """Puts each person entity's role label right; the entity ids changed."""
    ids = ensure_labels(hass)
    ours = set(ids.values())
    registry = er.async_get(hass)
    changed = []
    for entry in list(registry.entities.values()):
        if entry.domain != PERSON:
            continue
        role = roles.get(entry.entity_id)
        want = {ids[role]} if role in ids else set()
        labels = (set(entry.labels) - ours) | want
        if labels != set(entry.labels):
            registry.async_update_entity(entry.entity_id, labels=labels)
            changed.append(entry.entity_id)
    return changed


@callback
def start(hass: HomeAssistant, roles_of: Callable[[], Mapping[str, Any]]) -> Callable[[], None]:
    """Applies now, then again whenever a person entity changes in the registry or a label is deleted."""
    apply(hass, roles_of())

    @callback
    def person_changed(event: Event) -> None:
        if event.data.get("action") == "remove":
            return
        if event.data.get("entity_id", "").startswith(f"{PERSON}."):
            apply(hass, roles_of())

    @callback
    def label_changed(event: Event) -> None:
        if event.data.get("action") == "remove" and event.data.get("label_id") in ROLES:
            apply(hass, roles_of())

    unsubs = [
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, person_changed),
        hass.bus.async_listen(lr.EVENT_LABEL_REGISTRY_UPDATED, label_changed),
    ]

    @callback
    def stop() -> None:
        for unsub in unsubs:
            unsub()

    return stop
