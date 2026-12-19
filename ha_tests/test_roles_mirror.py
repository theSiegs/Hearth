"""Household roles on the person entities as `adult` and `kid` labels (roles_mirror.py)."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

from custom_components.hearth.const import DOMAIN
from helpers.init import _set_up


def _person(hass: HomeAssistant, slug: str) -> str:
    return er.async_get(hass).async_get_or_create("person", "person", slug, suggested_object_id=slug).entity_id


def _labels(hass: HomeAssistant, entity_id: str) -> set[str]:
    return set(er.async_get(hass).async_get(entity_id).labels)


async def _roles(hass: HomeAssistant, roles: dict[str, str]) -> None:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "roles": roles})
    await hass.async_block_till_done()


async def test_each_person_carries_its_role_and_keeps_its_other_labels(hass: HomeAssistant) -> None:
    alex, sam, guest = _person(hass, "alex"), _person(hass, "sam"), _person(hass, "guest")
    labels = lr.async_get(hass)
    other = labels.async_create("Basement").label_id
    er.async_get(hass).async_update_entity(sam, labels={other})
    await _set_up(hass)
    await _roles(hass, {alex: "adult", sam: "kid"})

    assert labels.async_get_label("adult").name == "Adult" and labels.async_get_label("kid").name == "Kid"
    assert _labels(hass, alex) == {"adult"}
    assert _labels(hass, sam) == {"kid", other}
    # No role: no label (unknown to readers)
    assert _labels(hass, guest) == set()

    # A role changed in Hearth moves the label
    await _roles(hass, {alex: "adult", sam: "adult"})
    assert _labels(hass, sam) == {"adult", other}
    # ...and a role taken off takes it off
    await _roles(hass, {alex: "adult"})
    assert _labels(hass, sam) == {other}


async def test_hand_edits_and_a_deleted_label_are_put_back(hass: HomeAssistant) -> None:
    alex, sam = _person(hass, "alex"), _person(hass, "sam")
    await _set_up(hass)
    await _roles(hass, {alex: "adult", sam: "kid"})
    registry = er.async_get(hass)

    # Someone gives the kid the adult label by hand: Hearth's options win
    registry.async_update_entity(sam, labels={"adult"})
    await hass.async_block_till_done()
    assert _labels(hass, sam) == {"kid"}

    # The kid label is deleted: it's made again and put back
    lr.async_get(hass).async_delete("kid")
    await hass.async_block_till_done()
    assert lr.async_get(hass).async_get_label("kid") is not None
    assert _labels(hass, sam) == {"kid"}
    assert _labels(hass, alex) == {"adult"}


async def test_a_person_added_later_gets_its_label(hass: HomeAssistant) -> None:
    await _set_up(hass)
    await _roles(hass, {"person.jordan": "adult"})
    jordan = _person(hass, "jordan")
    await hass.async_block_till_done()
    assert _labels(hass, jordan) == {"adult"}
