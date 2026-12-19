"""One set of words across the services (review item 8): person/people, group/category, device on add_time, ids,
older names logged once (service_words.py, docs/glossary.md)."""

from __future__ import annotations

import logging

import pytest
import voluptuous as vol

from homeassistant.core import HomeAssistant

from custom_components.hearth import service_words
from custom_components.hearth.const import DOMAIN
from helpers.init import TV_ID
from helpers.people import _household_with_sam

SAM = "person.sam"


async def _call(hass: HomeAssistant, service: str, data: dict):
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


def _category(hass: HomeAssistant) -> str:
    household = hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.household
    return next(g.id for g in household.groups if g.id != "all")


async def test_person_and_people_both_work(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    by_people = await _call(hass, "explain", {"people": [SAM], "group": "all"})
    by_person = await _call(hass, "explain", {"person": SAM, "group": "all"})
    assert by_people == by_person
    with pytest.raises(vol.Invalid):
        await _call(hass, "explain", {"people": [SAM, "person.robin"], "group": "all"})
    with pytest.raises(vol.Invalid):
        await _call(hass, "explain", {"person": SAM, "people": ["person.robin"], "group": "all"})
    allowed = await _call(hass, "allow", {"person": SAM, "group": "all", "until": "end_of_day"})
    assert allowed["ids"] == (allowed["id"] if isinstance(allowed["id"], list) else [allowed["id"]])


async def test_group_and_category_both_work(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    category = _category(hass)
    given = await _call(hass, "add_time", {"person": SAM, "minutes": 5, "group": category})
    assert given["origin_ids"][SAM]
    explained = await _call(hass, "explain", {"person": SAM, "category": category})
    assert explained == await _call(hass, "explain", {"person": SAM, "group": category})


async def test_add_time_on_one_device_has_an_id_to_undo(hass: HomeAssistant, hass_client_no_auth) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    given = await _call(hass, "add_time", {"person": SAM, "minutes": 10, "device": f"hearth:{TV_ID}"})
    assert isinstance(given["id"], str) and given["ids"] == [given["id"]] and SAM in given["until"]
    assert await _call(hass, "allow_end", {"id": given["id"]}) is not None


async def test_an_older_name_logs_once(hass: HomeAssistant, hass_client_no_auth, caplog, monkeypatch) -> None:
    monkeypatch.setattr(service_words, "_LOGGED", set())
    await _household_with_sam(hass, hass_client_no_auth)
    with caplog.at_level(logging.WARNING):
        await _call(hass, "add_bonus", {"person": SAM, "minutes": 5})
        await _call(hass, "add_bonus", {"people": [SAM], "minutes": 5})
    assert len([r for r in caplog.records if "hearth.add_bonus is an older name" in r.getMessage()]) == 1
