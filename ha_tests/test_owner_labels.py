"""Owner labels on what Hearth makes for a person (owner_labels.py, docs/contracts/owner-labels.md): each person's
"Hearth: <person>" device gets `owner_<person object id>` once, when Hearth first sees it; a label taken off stays off,
over a reload too; other owner labels are never touched; nothing Hearth didn't make is labelled."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import label_registry as lr

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.owner_labels import owner_label_id
from test_chores import _kids


def _device(hass: HomeAssistant, person: str) -> dr.DeviceEntry:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, f"person:{person}"), entry.entry_id)
    assert device is not None
    return device


def test_the_label_id_is_the_person_s_object_id() -> None:
    assert owner_label_id("person.alex") == "owner_alex"
    assert owner_label_id("person.alex_jr") == "owner_alex_jr"


async def test_each_person_device_gets_its_owner_label(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _kids(hass, hass_client_no_auth)
    assert "owner_sam" in _device(hass, "person.sam").labels
    assert "owner_robin" in _device(hass, "person.robin").labels
    # Made under its id, then named for people
    assert lr.async_get(hass).async_get_label("owner_sam").name == "Owner: Sam"
    # Nothing that isn't a person's device is labelled
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        if not any(i[1].startswith("person:") for i in device.identifiers if i[0] == DOMAIN):
            assert not any(label.startswith("owner_") for label in device.labels), device.name


async def test_once_only_and_other_owner_labels_stay(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _kids(hass, hass_client_no_auth)
    registry = dr.async_get(hass)
    labels = lr.async_get(hass)
    other = labels.async_create("owner_robin_extra")
    sam = _device(hass, "person.sam")
    # Someone takes Sam's off and adds another owner: neither is undone, over a reload too
    registry.async_update_device(sam.id, labels={other.label_id})
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _device(hass, "person.sam").labels == {other.label_id}
    # Robin's kept its own
    assert "owner_robin" in _device(hass, "person.robin").labels


async def test_an_existing_owner_label_is_used_as_it_is(hass: HomeAssistant, hass_client_no_auth) -> None:
    # Made by hand first (the house's standard: under its id, renamed for display): Hearth uses it and keeps its name
    labels = lr.async_get(hass)
    labels.async_create("owner_sam")
    labels.async_update("owner_sam", name="Sam's things")
    await _kids(hass, hass_client_no_auth)
    assert "owner_sam" in _device(hass, "person.sam").labels
    assert labels.async_get_label("owner_sam").name == "Sam's things"
