"""One part of Household.recompute failing never stops the rest (review item 1): a device, a person's day, a step."""

from __future__ import annotations

import logging

import pytest

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.household import FAILURES_FOR_ISSUE, ISSUE_PART_FAILED, Household
from helpers.init import TV_ID
from helpers.people import _household_with_sam


@pytest.fixture(autouse=True)
def parts_fail_quietly(monkeypatch):
    monkeypatch.setattr(Household, "raise_part_errors", False)


def _household(hass: HomeAssistant) -> Household:
    return hass.config_entries.async_loaded_entries(DOMAIN)[0].runtime_data.household


def _told(hass: HomeAssistant) -> list[bool]:
    from custom_components.hearth.const import SIGNAL_PEOPLE

    told: list[bool] = []

    # A callback runs as the signal is sent; a plain function (told.append) would run in an executor thread and
    # could land after the assert (CI, 2026-12-20)
    @callback
    def tell(new_day: bool) -> None:
        told.append(new_day)

    async_dispatcher_connect(hass, SIGNAL_PEOPLE, tell)
    return told


async def test_one_person_s_day_failing_keeps_their_last_day_and_the_others_go_on(
    hass: HomeAssistant, hass_client_no_auth, monkeypatch, caplog
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    household = _household(hass)
    household.recompute()
    sam_before = household.days["person.sam"]
    hass.states.async_set("person.robin", "home", {"friendly_name": "Robin"})
    monkeypatch.setattr(household, "people", lambda: ["person.sam", "person.robin"])
    limits_on = household.week.limits_on

    def odd(person, *args):
        if person == "person.sam":
            raise ValueError("an odd reading")
        return limits_on(person, *args)

    monkeypatch.setattr(household.week, "limits_on", odd)
    held = []
    update = household.enforcement.update
    monkeypatch.setattr(household.enforcement, "update", lambda *a, **k: (held.append(a[1]), update(*a, **k)))
    told = _told(hass)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        household.recompute()
        household.recompute()
    assert household.days["person.sam"] is sam_before
    assert "person.robin" in household.days
    # The holds were still worked out, with Sam's last day in them, and the entities told every time
    assert held and held[-1]["person.sam"] is sam_before
    assert told == [False, False]
    # Logged once (a day), not every minute
    assert len([r for r in caplog.records if "Sam's time" in r.getMessage()]) == 1


async def test_a_device_or_a_step_failing_never_stops_the_holds_nor_the_others(
    hass: HomeAssistant, hass_client_no_auth, monkeypatch
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    household = _household(hass)
    profiles = household.device_profile_people
    looked = []

    def odd_profiles(device_id):
        if device_id == TV_ID and not looked:
            looked.append(device_id)
            raise KeyError("a status Hearth didn't expect")
        return profiles(device_id)

    monkeypatch.setattr(household, "device_profile_people", odd_profiles)
    ran = []
    monkeypatch.setattr(household.backstop, "check", lambda: (_ for _ in ()).throw(RuntimeError("backstop")))
    monkeypatch.setattr(household.always, "sync", lambda: ran.append("always"))
    update = household.enforcement.update
    monkeypatch.setattr(household.enforcement, "update", lambda *a, **k: (ran.append("holds"), update(*a, **k)))
    told = _told(hass)
    household.recompute()
    assert looked == [TV_ID]
    assert ran == ["holds", "always"]
    assert "person.sam" in household.days
    assert told == [False]


async def test_three_failures_in_a_row_raise_a_repair_issue_that_goes_away_by_itself(
    hass: HomeAssistant, hass_client_no_auth, monkeypatch
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    household = _household(hass)
    issues = ir.async_get(hass)
    issue_id = f"{ISSUE_PART_FAILED}_step_backstop"
    check = household.backstop.check
    monkeypatch.setattr(household.backstop, "check", lambda: (_ for _ in ()).throw(RuntimeError("backstop")))
    for _ in range(FAILURES_FOR_ISSUE - 1):
        household.recompute()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    household.recompute()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.translation_placeholders == {"part": "the step backstop"}
    monkeypatch.setattr(household.backstop, "check", check)
    household.recompute()
    assert issues.async_get_issue(DOMAIN, issue_id) is None


async def test_a_failure_before_anyone_s_day_still_tells_the_entities(
    hass: HomeAssistant, hass_client_no_auth, monkeypatch
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    household = _household(hass)
    household.recompute()
    days = household.days
    monkeypatch.setattr(household, "membership", lambda: (_ for _ in ()).throw(RuntimeError("membership")))
    told = _told(hass)
    household.recompute()
    assert household.days is days
    assert told == [False]


async def test_in_tests_a_failing_part_still_fails_the_test(
    hass: HomeAssistant, hass_client_no_auth, monkeypatch
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    household = _household(hass)
    monkeypatch.setattr(Household, "raise_part_errors", True)
    monkeypatch.setattr(household.backstop, "check", lambda: (_ for _ in ()).throw(RuntimeError("backstop")))
    with pytest.raises(RuntimeError):
        household.recompute()
