"""The labels on Hearth's own to-do lists (todo.py), in the house's list layout (Docket's lists contract): each kid's
list carries `list_chores` (its kind) and its owner, `owner_<object id of the kid's person>` (person.alex ->
owner_alex, the house's owner-label standard, owner_labels.py), so the panels, voice and Docket treat it as that kid's
chores without knowing Hearth. During the move from Docket's older owner form it carries `list_owner_<id>` too; that
goes once every reader takes owner_ (docs/contracts/list-labels.md).

Hearth is the one writer of `list_*` labels on its own lists: a hand edit there (another owner, another kind) is put
back. Its kid's owner label is put back too; another `owner_*` label someone adds stays, as do other labels (a
location, a place). The labels are made when missing, by their id; their names are only for people and may be
renamed."""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

_LOGGER = logging.getLogger(__name__)

PREFIX = "list_"
CHORES = "list_chores"
OWNER_PREFIX = "list_owner_"


def owner_label_id(person: str) -> str:
    return f"{OWNER_PREFIX}{person.split('.', 1)[-1]}"


def ensure_label(hass: HomeAssistant, label_id: str, name: str, icon: str) -> str | None:
    """The label [label_id], made when missing: HA makes a label's id from its name, so it's made under its id and then
    given a name for people. None when that can't be done (another label already has that name)."""
    registry = lr.async_get(hass)
    if registry.async_get_label(label_id) is not None:
        return label_id
    try:
        made = registry.async_create(label_id, icon=icon)
    except ValueError:
        _LOGGER.warning("Hearth can't make the label %s: another label has that name", label_id)
        return None
    if made.label_id != label_id:
        # Taken under another spelling: not the layout's id, so not ours to use
        registry.async_delete(made.label_id)
        return None
    try:
        registry.async_update(label_id, name=name)
    except ValueError:
        pass  # Another label has that name: this one keeps its id as its name
    return label_id


@callback
def apply(hass: HomeAssistant, entity_id: str, person: str, person_name: str) -> bool:
    """Puts the list labels on Hearth's list [entity_id] of [person] right; True when they changed."""
    from . import owner_labels as owner  # it uses ensure_label from here

    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    if entry is None:
        return False
    want = {
        label
        for label in (
            ensure_label(hass, CHORES, "Chores list", "mdi:broom"),
            ensure_label(hass, owner_label_id(person), f"List owner: {person_name}", "mdi:account"),
            ensure_label(hass, owner.owner_label_id(person), owner.owner_label_name(person_name), owner.ICON),
        )
        if label is not None
    }
    labels = {label for label in entry.labels if not label.startswith(PREFIX)} | want
    if labels == set(entry.labels):
        return False
    registry.async_update_entity(entity_id, labels=labels)
    return True
