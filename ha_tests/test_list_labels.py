"""The list layout's labels on Hearth's own to-do lists (list_labels.py, todo.py): `list_chores`, the owner label
`owner_<the kid's person object id>` and, during the move, `list_owner_<id>`; put back after a hand edit; other labels
stay, another owner label included."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

from test_chores import ROBIN_LIST, SAM_LIST, _kids


def _labels(hass: HomeAssistant, entity_id: str) -> set[str]:
    return set(er.async_get(hass).async_get(entity_id).labels)


async def test_each_kid_s_list_carries_its_kind_and_owner(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _kids(hass, hass_client_no_auth)
    assert _labels(hass, SAM_LIST) == {"list_chores", "list_owner_sam", "owner_sam"}
    assert _labels(hass, ROBIN_LIST) == {"list_chores", "list_owner_robin", "owner_robin"}
    labels = lr.async_get(hass)
    # Ids are the layout's; names are for people
    assert labels.async_get_label("list_owner_sam").name == "List owner: Sam"
    assert labels.async_get_label("list_chores").name == "Chores list"
    assert labels.async_get_label("owner_sam").name == "Owner: Sam"


async def test_a_hand_edit_is_put_back_and_other_labels_stay(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _kids(hass, hass_client_no_auth)
    labels = lr.async_get(hass)
    other = labels.async_create("location_lake")
    # Home Assistant 2026.12 on takes only labels that exist: the hand edit's other list kind is made first
    labels.async_create("list_private")
    registry = er.async_get(hass)
    registry.async_update_entity(SAM_LIST, labels={"list_owner_robin", "list_private", "owner_robin", other.label_id})
    await hass.async_block_till_done()
    # Its own owner label is put back; another owner label someone added stays (Hearth never takes one off)
    assert _labels(hass, SAM_LIST) == {"list_chores", "list_owner_sam", "owner_sam", "owner_robin", other.label_id}

    # A list label deleted is made again
    labels.async_delete("list_owner_sam")
    await hass.async_block_till_done()
    assert "list_owner_sam" in _labels(hass, SAM_LIST)
    assert labels.async_get_label("list_owner_sam") is not None

    # So is its owner label
    labels.async_delete("owner_sam")
    await hass.async_block_till_done()
    assert "owner_sam" in _labels(hass, SAM_LIST)
