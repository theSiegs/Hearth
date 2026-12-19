"""Keeping Hearth and the first-party apps (Family Link, Nintendo, Family Safety) in step: a parent's change in their
own app is an adult's decision, which Hearth adopts and never overwrites."""

from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import enforce
from custom_components.hearth.const import DOMAIN
from helpers.enforce import (
    FAMILY_LINK,
    FAMILY_SAFETY,
    NINTENDO_LIMIT,
    NINTENDO_SUSPEND,
    _bonus,
    _budget,
    _nintendo_services,
    _nintendo_switch,
    settled,  # noqa: F401 - the fixture
)
from helpers.people import _household_with_sam
from helpers.sources import _option

CHILD = "42"


def _weekday_limit() -> str:
    return f"number.sam_family_link_{enforce.WEEKDAYS[dt_util.now().weekday()]}_limit"


async def _sam_with_family_link(hass: HomeAssistant, hass_client_no_auth, limit: str = "120"):
    """Sam with a Family Link phone (its daily limit [limit]), held by Family Link when All screen time runs out."""
    limits = async_mock_service(hass, "familylink", "set_daily_limit")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(
        FAMILY_LINK,
        "20",
        {"unit_of_measurement": "min", "child_id": CHILD, "apps": [{"package": "com.example.chat", "minutes": 20}]},
    )
    hass.states.async_set(_weekday_limit(), limit, {"child_id": CHILD})
    await _option(hass, "add_source", {"entity_id": FAMILY_LINK, "person": "person.sam"})
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    return limits


def _household(hass: HomeAssistant):
    return hass.config_entries.async_entries(DOMAIN)[0].runtime_data.household


# A. Compare and restore


async def test_a_daily_limit_a_parent_changed_while_held_is_kept(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    events = async_capture_events(hass, "hearth_enforced")
    await _budget(hass, "all", 30)
    assert limits[-1].data["daily_minutes"] == 0

    # A parent sets 90 for today in the Family Link app (seen before Hearth's own 0 even showed)
    household = _household(hass)
    hass.states.async_set(_weekday_limit(), "90", {"child_id": CHILD})
    await _bonus(hass, "all", 30)
    assert len(limits) == 1  # 120 isn't written over the parent's 90
    assert events[-1].data["outcomes"] == {"Devices": "kept_current"}
    status = household.enforcement.status_of("person.sam")["family_link"]
    assert status["last"]["outcomes"] == {"Devices": "kept_current"} and status["last"]["ok"]


async def test_a_daily_limit_still_at_hearth_s_zero_is_put_back(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    events = async_capture_events(hass, "hearth_enforced")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _bonus(hass, "all", 30)
    assert limits[-1].data["daily_minutes"] == 120
    assert events[-1].data["outcomes"] == {"Devices": "restored"}


async def test_a_switch_limit_a_parent_changed_while_held_is_kept(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    _nintendo_switch(hass)
    await _household_with_sam(hass, hass_client_no_auth)
    set_value, _turned_on, turned_off = _nintendo_services(hass)
    await _option(hass, "enforce", {"person": "person.sam", "nintendo": NINTENDO_LIMIT})
    await _budget(hass, "games", 5)
    assert set_value[-1].data["value"] == 0

    hass.states.async_set(NINTENDO_LIMIT, "45")
    hass.states.async_set(NINTENDO_SUSPEND, "on")
    await _bonus(hass, "games", 30)
    assert len(set_value) == 1 and turned_off == []


async def test_family_link_s_resume_answer_is_shown(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """A newer Family Link says what resume_app did (kept_current: a parent's setting stayed)."""
    async_mock_service(hass, "familylink", "pause_app")

    async def resume(call: ServiceCall):
        return {"results": {p: "kept_current" for p in call.data["packages"]}, "kept_current": {}}

    hass.services.async_register("familylink", "resume_app", resume, supports_response=SupportsResponse.OPTIONAL)
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    events = async_capture_events(hass, "hearth_enforced")
    await _budget(hass, "video", 10)
    await _bonus(hass, "video", 15)
    assert set(events[-1].data["outcomes"].values()) == {"kept_current"}


# B. Parent grants


async def test_a_parent_grant_lifts_only_its_own_hold_until_ended(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    await _budget(hass, "all", 30)
    assert limits[-1].data["daily_minutes"] == 0
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    household = _household(hass)

    grant, new = household.grants.add(
        "person.sam", "family_link", "device", "Devices", dt_util.now() + timedelta(hours=1), "bonus time"
    )
    assert new
    await _bonus(hass, "all", 0)  # a recompute
    assert limits[-1].data["daily_minutes"] == 120  # let go: the lock is lifted
    # Budgets keep counting: All screen time is still out
    assert household.days["person.sam"].limits["all"].minutes_left == 0

    explained = await hass.services.async_call(
        DOMAIN, "explain", {"person": "person.sam", "group": "all"}, blocking=True, return_response=True
    )
    granted = [e for e in explained["exceptions"] if e.get("type") == "grant"]
    assert granted[0]["source"] == "from the Family Link app"
    assert granted[0]["target"] == {"kind": "device", "value": "Devices"}
    assert household.exceptions_of("person.sam")["grants"][0]["id"] == grant.id

    hass.states.async_set(_weekday_limit(), "120", {"child_id": CHILD})
    ended = await hass.services.async_call(
        DOMAIN, "allow_end", {"id": grant.id}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert ended["ended"] == [grant.id]
    assert limits[-1].data["daily_minutes"] == 0  # held again


async def test_a_grant_ends_by_itself(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    household = _household(hass)
    household.grants.add("person.sam", "nintendo", "switch", "Switch", dt_util.utcnow() + timedelta(minutes=5), "x")
    assert household.grants.lifted("person.sam") == {"nintendo": {"Switch"}}
    freezer.tick(timedelta(minutes=6))
    assert household.grants.lifted("person.sam") == {}
    assert household.grants.prune()


# C. Seeing a parent's change


PHONE = "switch.sam_s_phone"


def _phone(hass: HomeAssistant, bonus: int = 0, **extra) -> None:
    """Sam's Family Link phone switch (a newer Family Link's attributes)."""
    hass.states.async_set(
        PHONE,
        "on",
        {"child_id": CHILD, "device_id": "dev1", "device_name": "Sam's phone", "bonus_minutes": bonus, **extra},
    )


async def _settle(hass: HomeAssistant, freezer) -> None:
    """Past the minute in which changes are taken as Hearth's own."""
    freezer.tick(timedelta(minutes=2))
    await hass.async_block_till_done()


async def test_a_daily_limit_raised_in_family_link_becomes_a_grant(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})  # Hearth's 0 shows
    await _settle(hass, freezer)

    hass.states.async_set(_weekday_limit(), "150", {"child_id": CHILD})  # a parent, in the Family Link app
    await hass.async_block_till_done()
    assert grants[0].data["source"] == "from the Family Link app"
    assert grants[0].data["target"] == {"kind": "device", "value": "Devices"}
    assert grants[0].data["endable"] is False
    assert len(limits) == 1  # nothing written over the parent's 150
    held = hass.states.get("sensor.hearth_sam_held_by_parental_controls")
    assert held.state == "0"


async def test_hearth_s_own_change_is_no_grant(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Right after the hold, Family Link still shows the old limit: that's Hearth's change not shown yet."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "120", {"child_id": CHILD, "seen": 1})
    await _settle(hass, freezer)
    await _bonus(hass, "all", 0)
    assert grants == []


async def test_bonus_time_from_family_link_is_a_grant_while_it_lasts(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    reset = async_mock_service(hass, "familylink", "reset_bonus")
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)

    _phone(hass, bonus=30)
    await hass.async_block_till_done()
    assert grants[0].data["reason"] == "bonus time given in the Family Link app"
    assert grants[0].data["endable"] is True
    # Let go: the weekday's limit still reads Hearth's 0, so it's put back
    assert limits[-1].data["daily_minutes"] == 120
    household = _household(hass)
    assert household.grants.of("person.sam")

    # The bonus is used up: the grant ends and Hearth holds again
    hass.states.async_set(_weekday_limit(), "120", {"child_id": CHILD})
    hass.states.async_set(
        "sensor.sam_s_phone_active_bonus", "30", {"child_id": CHILD, "device_id": "dev1", "remaining_minutes": 0}
    )
    _phone(hass, bonus=30, tick=1)
    await hass.async_block_till_done()
    assert household.grants.of("person.sam") == []
    assert limits[-1].data["daily_minutes"] == 0
    assert reset == []


async def test_hearth_s_own_bonus_given_before_the_hold_is_first_compared_is_no_parent_s(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """A hold that starts with nothing comparing yet (Home Assistant starting), then Hearth's own bonus (a bedtime
    lift's) before the first look: Hearth's, never a parent's grant let go of and taken back each minute."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    grants = async_capture_events(hass, "hearth_parent_grant")
    household = _household(hass)
    household.sync.detect = lambda: False  # nothing compares yet
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    household.sync.note_own_bonus("person.sam", "dev1", 30)
    _phone(hass, bonus=30)
    await hass.async_block_till_done()
    del household.sync.detect
    await _settle(hass, freezer)
    for _ in range(3):
        household.sync.detect()
        freezer.tick(timedelta(minutes=1))
        await _bonus(hass, "all", 0)
    assert grants == []
    assert household.grants.of("person.sam") == []


async def test_hearth_s_bonus_the_device_doesn_t_show_yet_when_a_hold_starts_is_no_parent_s(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Hearth's bonus was given (the call answered) but the device's next poll hasn't shown it when the hold starts:
    it's in what the devices show at the hold's start, never a parent's when it shows."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    grants = async_capture_events(hass, "hearth_parent_grant")
    household = _household(hass)
    entry = household.sync.begin_fl_bonus("person.sam", "dev1", 30, 0, "bonus:lab")
    household.sync.fl_bonus_settled(entry, None)
    await _budget(hass, "all", 30)
    held = household.enforcement.held["family_link|person.sam"]
    assert held.restore["lock_bonus"] == {"dev1": 30}
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    _phone(hass, bonus=30)  # the device shows it now
    await hass.async_block_till_done()
    await _bonus(hass, "all", 0)
    assert grants == []
    # Shown: no longer waiting to show
    await household.sync.async_pending_tick()
    assert household.sync.fl_unshown == []


async def test_hearth_s_bonus_from_last_night_still_showing_after_midnight_is_no_parent_s(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=23, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    grants = async_capture_events(hass, "hearth_parent_grant")
    household = _household(hass)
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    # A bedtime lift's bonus late in the evening, shown
    household.sync.note_own_bonus("person.sam", "dev1", 30)
    _phone(hass, bonus=30)
    await hass.async_block_till_done()
    assert grants == []
    freezer.move_to((dt_util.now() + timedelta(days=1)).replace(hour=0, minute=1))
    assert household.sync.own_bonus() == {"dev1": 30}
    household.sync.detect()
    assert grants == []
    # Once the device stops showing it, it isn't counted any more
    _phone(hass, bonus=0)
    assert household.sync.own_bonus() == {}


async def test_a_device_unavailable_when_the_hold_started_is_no_parent_s_change_when_it_comes_back(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Family Link shows a device's switch unavailable until its first read after a restart: a hold started meanwhile
    takes what the device shows when it comes back as where it starts (its bonus, an unlock from before), never a
    parent's change; a change after that still is."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    hass.states.async_set(PHONE, "unavailable", {})
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    _phone(hass, bonus=20, lock_override_code=enforce.FL_UNLOCK_CODE)
    await hass.async_block_till_done()
    await _bonus(hass, "all", 0)
    assert grants == []
    held = _household(hass).enforcement.held["family_link|person.sam"]
    assert enforce.DEVICES in held.items
    # A parent's bonus on top, seen after that: theirs
    _phone(hass, bonus=50, lock_override_code=enforce.FL_UNLOCK_CODE)
    await hass.async_block_till_done()
    assert [g.data["reason"] for g in grants] == ["bonus time given in the Family Link app"]


async def test_ending_a_family_link_bonus_grant_resets_the_bonus(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    reset = async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "all", 30)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    _phone(hass, bonus=30)
    await hass.async_block_till_done()

    await hass.services.async_call(DOMAIN, "allow_end", {"id": grants[0].data["id"]}, blocking=True)
    await hass.async_block_till_done()
    assert [c.data for c in reset] == [{"entity_id": PHONE}]


async def test_a_switch_limit_raised_in_the_nintendo_app_becomes_a_grant(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    _nintendo_switch(hass)
    await _household_with_sam(hass, hass_client_no_auth)
    set_value, _turned_on, turned_off = _nintendo_services(hass)
    await _option(hass, "enforce", {"person": "person.sam", "nintendo": NINTENDO_LIMIT})
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "games", 5)
    hass.states.async_set(NINTENDO_LIMIT, "0")
    await _settle(hass, freezer)

    hass.states.async_set(NINTENDO_LIMIT, "60")
    await hass.async_block_till_done()
    assert grants[0].data["source"] == "from the Nintendo app"
    assert grants[0].data["endable"] is True
    assert len(set_value) == 1 and turned_off == []  # the parent's 60 stays

    # An adult ends it from Hearth: the Switch is locked again
    await hass.services.async_call(DOMAIN, "allow_end", {"id": grants[0].data["id"]}, blocking=True)
    await hass.async_block_till_done()
    assert set_value[-1].data["value"] == 0


async def test_an_app_a_parent_changed_in_family_link_is_a_grant(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    paused = async_mock_service(hass, "familylink", "pause_app")
    resumed = async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "video", 10)
    assert "com.thesiegs.hearthtube" in paused[0].data["packages"]
    await _settle(hass, freezer)

    # Family Link shows Hearth's pause in force first: only a pause seen intact can be a parent's change later
    for intact in (True, False):
        hass.states.async_set(
            "sensor.sam_family_link_apps_with_time_limits",
            "3",
            {
                "child_id": CHILD,
                "paused_apps": [{"package": "com.thesiegs.hearthtube", "pause_intact": intact, "prior": -1}],
            },
        )
        await _bonus(hass, "video", 0)
        assert (grants == []) is intact
    assert grants[0].data["target"] == {"kind": "app", "value": "com.thesiegs.hearthtube"}
    assert resumed[-1].data["packages"] == ["com.thesiegs.hearthtube"]

    # The summary names the app (from Sam's Family Link sensors when Hearth's catalog has no name), never the package
    from custom_components.hearth.websocket import _grant_views

    household = _household(hass)
    hass.states.async_set(
        "sensor.sam_family_link_screen_time_by_app",
        "1",
        {"child_id": CHILD, "apps": [{"package": "com.thesiegs.hearthtube", "name": "Video Club", "minutes": 4}]},
    )
    household.apps.apps.pop("com.thesiegs.hearthtube", None)
    assert household.app_names({"com.thesiegs.hearthtube", "com.example.unknown"}, "person.sam") == {
        "com.thesiegs.hearthtube": "Video Club"
    }
    [view] = _grant_views(household, "person.sam")
    assert view["name"] == "Video Club" and view["target"]["value"] == "com.thesiegs.hearthtube"


def _installed(hass: HomeAssistant, packages: list[str]) -> None:
    """Sam's Family Link app lists (all four: installed apps are known), with [packages] as the apps without limits."""
    for suffix in ("blocked_apps", "apps_with_time_limits", "always_allowed_apps"):
        hass.states.async_set(f"sensor.sam_family_link_{suffix}", "0", {"child_id": CHILD, "apps": []})
    hass.states.async_set(
        "sensor.sam_family_link_apps_without_limits",
        str(len(packages)),
        {"child_id": CHILD, "apps": [{"package": p, "name": p} for p in packages]},
    )


async def test_only_apps_the_kid_has_are_paused(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    paused = async_mock_service(hass, "familylink", "pause_app")
    async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    _installed(hass, ["com.thesiegs.hearthtube"])
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    await _budget(hass, "video", 10)
    assert paused[0].data["packages"] == ["com.thesiegs.hearthtube"]


async def test_an_empty_app_list_without_apps_still_tells_what_s_installed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Family Link's sensor for an empty list (no always-allowed apps, say) has state 0 and no "apps" at all: that's
    an empty list (whose sensor has no child_id either: it's the kid's by its name), so apps the kid doesn't have are
    still left out of a pause."""
    paused = async_mock_service(hass, "familylink", "pause_app")
    async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    _installed(hass, ["com.thesiegs.hearthtube"])
    hass.states.async_set("sensor.sam_family_link_always_allowed_apps", "0", {"friendly_name": "Always allowed apps"})
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    await _budget(hass, "video", 10)
    assert paused[0].data["packages"] == ["com.thesiegs.hearthtube"]


async def test_an_app_the_kid_doesn_t_have_is_never_a_parent_s_grant(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    paused = async_mock_service(hass, "familylink", "pause_app")
    resumed = async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    grants = async_capture_events(hass, "hearth_parent_grant")
    # Paused before the app lists were known: every app of the group
    await _budget(hass, "video", 10)
    assert "com.thesiegs.hearthtube" in paused[0].data["packages"]
    await _settle(hass, freezer)

    # Sam doesn't have it: its pause never shows (pause_intact false), which isn't a parent's change
    _installed(hass, ["com.example.other"])
    hass.states.async_set(
        "sensor.sam_family_link_apps_with_time_limits",
        "0",
        {
            "child_id": CHILD,
            "apps": [],
            "paused_apps": [{"package": "com.thesiegs.hearthtube", "pause_intact": False, "prior": -1}],
        },
    )
    await _bonus(hass, "video", 0)
    await _settle(hass, freezer)
    await _bonus(hass, "video", 0)
    assert grants == []
    # Hearth lets go of what it shouldn't have held, its own resume no grant either
    assert "com.thesiegs.hearthtube" in resumed[-1].data["packages"]
    assert _household(hass).grants.of("person.sam") == []


def _paused_apps(hass: HomeAssistant, intact: bool) -> None:
    hass.states.async_set(
        "sensor.sam_family_link_apps_with_time_limits",
        "0",
        {
            "child_id": CHILD,
            "apps": [],
            "paused_apps": [{"package": "com.thesiegs.hearthtube", "pause_intact": intact, "prior": -1}],
        },
    )


async def _minutes_on(hass: HomeAssistant, freezer, minutes: int) -> None:
    freezer.tick(timedelta(minutes=minutes))
    _household(hass).recompute()
    await hass.async_block_till_done()


async def test_a_pause_family_link_never_shows_is_said_and_tried_again_less_often(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Google takes some apps' 1-minute limit (the call succeeds) and never shows it. Not a parent's change: said once
    on Sam's Family Link line, and paused again after 5 minutes, then 10, 20, ... (up to an hour), until it shows."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    paused = async_mock_service(hass, "familylink", "pause_app")
    async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    _installed(hass, ["com.thesiegs.hearthtube"])
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    grants = async_capture_events(hass, "hearth_parent_grant")
    await _budget(hass, "video", 10)
    assert [c.data["packages"] for c in paused] == [["com.thesiegs.hearthtube"]]
    household = _household(hass)

    # Family Link's lists after the write: the pause isn't in force. Not yet a pause that didn't take (its lists
    # follow within a poll or two)
    _paused_apps(hass, False)
    await _minutes_on(hass, freezer, 2)
    status = household.enforcement.status_of("person.sam")["family_link"]
    assert status["error"] is None and status["held"] == ["com.thesiegs.hearthtube"]

    # Still not shown 4 minutes after the call: said once, still held, no grant
    await _minutes_on(hass, freezer, 2)
    status = household.enforcement.status_of("person.sam")["family_link"]
    assert status["error"] == "Family Link didn't take the pause of com.thesiegs.hearthtube; Hearth tries again"
    assert status["last"]["not_taken"] == ["com.thesiegs.hearthtube"] and not status["last"]["ok"]
    assert status["held"] == ["com.thesiegs.hearthtube"]
    assert grants == [] and household.grants.of("person.sam") == []
    assert len(paused) == 1

    # Tried again after 5 minutes, then only after 10 more
    await _minutes_on(hass, freezer, 5)
    assert len(paused) == 2 and paused[-1].data["packages"] == ["com.thesiegs.hearthtube"]
    await _minutes_on(hass, freezer, 5)
    assert len(paused) == 2
    await _minutes_on(hass, freezer, 6)
    assert len(paused) == 3
    await _minutes_on(hass, freezer, 1)
    assert household.enforcement.status_of("person.sam")["family_link"]["error"].startswith("Family Link didn't take")

    # It shows at last: the error is over, and from now on a change of it is a parent's
    _paused_apps(hass, True)
    await _minutes_on(hass, freezer, 4)
    status = household.enforcement.status_of("person.sam")["family_link"]
    assert status["error"] is None and status["held"] == ["com.thesiegs.hearthtube"]
    held = household.enforcement.held["family_link|person.sam"]
    assert held.restore.get(enforce.PAUSES_INTACT) == ["com.thesiegs.hearthtube"]
    assert enforce.PAUSES_NOT_TAKEN not in held.restore and enforce.MAYBE_PAUSED not in held.restore
    _paused_apps(hass, False)
    await _minutes_on(hass, freezer, 1)
    assert grants[0].data["target"] == {"kind": "app", "value": "com.thesiegs.hearthtube"}


async def test_a_pause_that_never_took_is_resumed_when_time_comes_back(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Waiting for its next try the app is possibly paused (Google may show it late): time back resumes it all the
    same, and what was kept of it goes."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    async_mock_service(hass, "familylink", "pause_app")
    resumed = async_mock_service(hass, "familylink", "resume_app")
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    _installed(hass, ["com.thesiegs.hearthtube"])
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    await _budget(hass, "video", 10)
    _paused_apps(hass, False)
    await _minutes_on(hass, freezer, 4)
    household = _household(hass)
    held = household.enforcement.held["family_link|person.sam"]
    assert enforce.PAUSES_NOT_TAKEN in held.restore

    await _bonus(hass, "video", 30)
    assert resumed[-1].data["packages"] == ["com.thesiegs.hearthtube"]
    assert held.items == set() and held.restore == {}
    assert household.enforcement.status_of("person.sam")["family_link"]["error"] is None


async def test_grants_from_pauses_that_never_took_are_dropped_once(hass: HomeAssistant, hass_storage) -> None:
    """A release before this one made a grant of each pause Family Link never showed: those are dropped once on
    loading. A later one (from a pause seen intact) stays."""
    from custom_components.hearth import grants as g

    until = (dt_util.utcnow() + timedelta(hours=3)).isoformat()

    def stored(intact_only: bool) -> dict:
        grants = [
            {"id": "a1", "person": "person.sam", "via": g.FAMILY_LINK, "kind": g.APP, "value": "com.example.game",
             "until": until, "reason": g.APP_CHANGED},
            {"id": "d1", "person": "person.sam", "via": g.FAMILY_LINK, "kind": g.DEVICE, "value": "Devices",
             "until": until, "reason": "bonus time given in the Family Link app"},
        ]
        return {"version": 1, "key": "hearth.grants.x", "data": {"grants": grants, **({g.INTACT_ONLY: True} if intact_only else {})}}

    hass_storage["hearth.grants.x"] = stored(False)
    grants = g.Grants(hass, "x")
    await grants.async_load()
    assert sorted(grants.grants) == ["d1"]
    assert grants._data()[g.INTACT_ONLY] is True

    hass_storage["hearth.grants.x"] = stored(True)
    grants = g.Grants(hass, "x")
    await grants.async_load()
    assert sorted(grants.grants) == ["a1", "d1"]


async def test_extra_time_from_family_safety_is_a_grant_until_it_ends(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    locked = async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    unlocked = async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    grants = async_capture_events(hass, "hearth_parent_grant")
    allowed = "binary_sensor.sam_xbox_allowed_now"
    hass.states.async_set(allowed, "off", {"user_id": 123456, "platform": "Xbox", "hold": "ours"})
    await _budget(hass, "games", 5)
    assert len(locked) == 1
    await _settle(hass, freezer)

    until = (dt_util.now() + timedelta(hours=1)).replace(microsecond=0)
    hass.states.async_set(
        allowed,
        "on",
        {
            "user_id": 123456,
            "platform": "Xbox",
            "hold": "parent",
            "override": "allowUntil",
            "allow_until": until.isoformat(),
        },
    )
    await _bonus(hass, "games", 0)
    assert grants[0].data["source"] == "from the Family Safety app"
    assert grants[0].data["target"] == {"kind": "platform", "value": "Xbox"}
    assert grants[0].data["end_with"] == "family_safety_cancel_bonus"
    assert dt_util.parse_datetime(grants[0].data["until"]) == until
    assert [c.data["platform"] for c in unlocked] == ["Xbox"]


# D. Hearth's "all screen time" in the first-party apps


def _remaining(hass: HomeAssistant, minutes) -> None:
    hass.states.async_set(
        "sensor.sam_s_phone_screen_time_remaining", str(minutes), {"child_id": CHILD, "device_id": "dev1"}
    )


async def _allow_all(hass: HomeAssistant, until) -> str:
    response = await hass.services.async_call(
        DOMAIN,
        "allow",
        {"people": ["person.sam"], "group": "all", "until": until},
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    return response["id"]


async def test_allowing_all_screen_time_adds_a_family_link_bonus_where_google_would_block(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    reset = async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 10)

    allow_id = await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert [c.data for c in added] == [{"entity_id": PHONE, "bonus_minutes": 50}]
    await _bonus(hass, "all", 0)  # evaluated again: not added twice
    assert len(added) == 1
    status = _household(hass).enforcement.status_of("person.sam")["family_link"]
    assert status["last"]["bonus_added"] == {"Sam's phone": 50}

    # A grant isn't made of Hearth's own bonus
    assert _household(hass).grants.of("person.sam") == []

    _phone(hass, bonus=50)
    await hass.services.async_call(DOMAIN, "allow_end", {"id": allow_id}, blocking=True)
    await hass.async_block_till_done()
    assert [c.data for c in reset] == [{"entity_id": PHONE}]


async def test_what_hearth_added_is_remembered_over_a_restart(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    reset = async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 10)
    allow_id = await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert len(added) == 1

    # A restart: what's in memory is gone, what was saved comes back
    household = _household(hass)
    await household.async_flush()
    household.sync.fl_added, household.sync._given, household.enforcement.last = {}, {}, {}
    await household.sync.async_load()
    await household.enforcement.async_load()
    assert household.enforcement.status_of("person.sam")["family_link"]["last"]["bonus_added"] == {"Sam's phone": 50}

    # Hearth's own bonus is still Hearth's (no grant), and the allow isn't given extra time again
    _phone(hass, bonus=50)
    await _bonus(hass, "all", 0)
    assert len(added) == 1
    assert household.grants.of("person.sam") == []

    # Ending the allow still takes Hearth's bonus back
    await hass.services.async_call(DOMAIN, "allow_end", {"id": allow_id}, blocking=True)
    await hass.async_block_till_done()
    assert [c.data for c in reset] == [{"entity_id": PHONE}]


async def test_a_device_with_time_enough_or_no_limit_gets_no_bonus(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 240)
    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    _remaining(hass, "unknown")  # no daily limit
    await _allow_all(hass, dt_util.now().replace(hour=14, minute=0).isoformat())
    assert added == []


async def test_a_parent_s_bonus_on_top_of_hearth_s_isn_t_reset(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    async_mock_service(hass, "familylink", "add_time_bonus")
    reset = async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 0)
    allow_id = await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    _phone(hass, bonus=90)  # Hearth's 60 and a parent's 30
    await hass.services.async_call(DOMAIN, "allow_end", {"id": allow_id}, blocking=True)
    await hass.async_block_till_done()
    assert reset == []
    status = _household(hass).enforcement.status_of("person.sam")["family_link"]
    assert status["last"]["bonus_kept"] == [PHONE]


async def test_extra_time_given_back_reaches_family_link_too(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 0)
    await _budget(hass, "all", 30)
    await _bonus(hass, "all", 20)  # All screen time back: 35 used of 50, 15 left
    assert [c.data["bonus_minutes"] for c in added] == [15]


async def test_extra_time_waits_for_bedtime_and_school_time_on_a_device(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """A Family Link bonus opens a device whatever holds it, bedtime and School time included. A day-off bonus given
    at 00:05 once opened every phone in the middle of the night: extra time waits until the device is free."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass, bedtime_active=True)
    _remaining(hass, 0)
    await _budget(hass, "all", 30)
    await _bonus(hass, "all", 20)
    sync = _household(hass).sync
    await sync.async_pending_tick()
    assert added == []

    _phone(hass, school_time_active=True)
    await sync.async_pending_tick()
    assert added == []

    _phone(hass)  # free: the waiting extra time is given, once
    await sync.async_pending_tick()
    await sync.async_pending_tick()
    assert [c.data["entity_id"] for c in added] == [PHONE]


async def test_extra_time_waits_while_hearth_holds_the_devices(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """While Hearth holds the devices (its daily limit of 0: Sleep, a pause), a bonus on them would open them."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    added = async_mock_service(hass, "familylink", "add_time_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 0)
    await _budget(hass, "all", 60)  # 40 left today
    household = _household(hass)
    held = household.enforcement.held.setdefault("family_link|person.sam", enforce.Held())
    held.items.add(enforce.DEVICES)
    household.sync.mirror_bonus("person.sam")
    await hass.async_block_till_done()
    assert added == []

    held.items.discard(enforce.DEVICES)
    await household.sync.async_pending_tick()
    assert [c.data["entity_id"] for c in added] == [PHONE]


async def test_allowing_all_screen_time_gives_family_safety_extra_time(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    cancelled = async_mock_service(hass, "microsoft_family_safety", "cancel_time_bonus")
    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return {"platform": call.data["platform"], "applied_until": call.data["until"], "hold_kept": False}

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    hass.states.async_set(
        "binary_sensor.sam_xbox_allowed_now",
        "on",
        {"user_id": 123456, "platform": "Xbox", "hold": "none", "allowance_minutes": 60, "used_minutes": 50,
         "remaining_minutes": 10},
    )
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})

    allow_id = await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert [c.data for c in given] == [
        {"entity_id": FAMILY_SAFETY, "platform": "Xbox", "until": dt_util.now().replace(hour=13).replace(
            tzinfo=None).isoformat()}
    ]
    await hass.services.async_call(DOMAIN, "allow_end", {"id": allow_id}, blocking=True)
    await hass.async_block_till_done()
    assert [c.data["platform"] for c in cancelled] == ["Xbox"]


async def test_family_safety_extra_time_replaces_hearth_s_own_lock(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Family Safety refuses extra time over a lock unless asked to replace it; Hearth asks when the lock is its own."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    async_mock_service(hass, "microsoft_family_safety", "cancel_time_bonus")
    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return {"platform": call.data["platform"], "applied_until": call.data["until"], "hold_kept": True}

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    hass.states.async_set(
        "binary_sensor.sam_xbox_allowed_now",
        "off",
        {"user_id": "123456", "platform": "Xbox", "hold": "ours", "override": "blockUntil",
         "allowance_minutes": 60, "used_minutes": 60, "remaining_minutes": 0},
    )
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})

    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert [c.data.get("replace_lock") for c in given] == [True]


@pytest.mark.parametrize(
    ("answer", "still_held"),
    [
        # A Family Safety that keeps holds: kept, the lock comes back after the extra time
        ({"added": True, "replaced_lock": True, "hold_kept": True}, True),
        # ... or let go of for good
        ({"added": True, "replaced_lock": True, "hold_kept": False}, False),
        # Upstream's: extra time that replaced a lock ended it
        ({"added": True, "replaced_lock": True}, False),
        ({"added": True, "replaced_lock": False}, True),
        # No fields (or no answer): as before, still held
        ({}, True),
        (None, True),
    ],
)
async def test_family_safety_extra_time_over_hearth_s_lock_keeps_or_lets_go_of_the_hold(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch, answer, still_held
) -> None:
    """What Family Safety answers says whether Hearth still holds the Xbox after extra time replaced its lock: given
    in the minutes after a start (nothing is let go yet), a lock Family Safety ended isn't let go again later."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    locked = async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    unlocked = async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    async_mock_service(hass, "microsoft_family_safety", "cancel_time_bonus")
    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return None if answer is None else {"until": call.data["until"], **answer}

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    hass.states.async_set(
        "binary_sensor.sam_xbox_allowed_now",
        "on",
        {"user_id": 123456, "platform": "Xbox", "hold": "none", "allowance_minutes": 60, "used_minutes": 60,
         "remaining_minutes": 0},
    )
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    await _budget(hass, "all", 15)
    await hass.async_block_till_done()
    assert [c.data["platform"] for c in locked] == ["Xbox"]
    hass.states.async_set(
        "binary_sensor.sam_xbox_allowed_now",
        "off",
        {"user_id": 123456, "platform": "Xbox", "hold": "ours", "override": "blockUntil",
         "allowance_minutes": 60, "used_minutes": 60, "remaining_minutes": 0},
    )
    await hass.async_block_till_done()
    # Home Assistant just started: Hearth lets nothing go for a few minutes
    monkeypatch.setattr(enforce, "SETTLE", timedelta(minutes=5))
    _household(hass).enforcement.started = dt_util.utcnow()

    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert [c.data.get("replace_lock") for c in given] == [True]
    assert unlocked == []
    held = _household(hass).enforcement.held.get(f"{enforce.FAMILY_SAFETY}|person.sam")
    assert ("Xbox" in held.items) is still_held

    # Settled: a hold still Hearth's is let go (the allow lifts it), one Family Safety ended is not
    freezer.move_to(dt_util.now() + timedelta(minutes=6))
    _household(hass).recompute()
    await hass.async_block_till_done()
    assert [c.data["platform"] for c in unlocked] == (["Xbox"] if still_held else [])


async def test_family_safety_extra_time_unavailable_is_shown_not_raised(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))

    async def add_time_bonus(call: ServiceCall):
        raise HomeAssistantError("Microsoft did not apply the extra time (experimental request)")

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    hass.states.async_set(
        "sensor.sam_xbox_time_remaining", "5", {"user_id": 123456, "allowance_minutes": 60}
    )
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    status = _household(hass).enforcement.status_of("person.sam")["family_safety"]
    assert "unavailable" in status["last"]["error"] and status["last"]["ok"] is False



async def test_family_link_extra_time_waits_for_family_link_and_a_failed_call_is_tried_again_once_settled(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Family Link's add_time_bonus not there: the extra time waits and is given once it is. A call that failed (it
    may have gone out) gets no second bonus on top while it's watched; not shown in 10 minutes, it's given again."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 10)
    hass.services.async_remove("familylink", "add_time_bonus")
    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    sync = _household(hass).sync
    assert any(isinstance(r.get("fl_wait"), dict) for r in sync._given.values())

    calls: list[ServiceCall] = []

    async def fails(call: ServiceCall):
        calls.append(call)
        raise HomeAssistantError("Family Link did not add the time bonus")

    hass.services.async_register("familylink", "add_time_bonus", fails)
    freezer.tick(timedelta(minutes=1))
    await sync.async_pending_tick()
    assert len(calls) == 1
    # Watched: no second bonus on top
    for _ in range(5):
        freezer.tick(timedelta(minutes=1))
        await sync.async_pending_tick()
    assert len(calls) == 1
    # Not shown within 10 minutes: given again
    hass.services.async_remove("familylink", "add_time_bonus")
    given = async_mock_service(hass, "familylink", "add_time_bonus")
    freezer.tick(timedelta(minutes=6))
    await sync.async_pending_tick()
    await sync.async_pending_tick()
    assert len(given) == 1 and given[0].data["entity_id"] == calls[0].data["entity_id"]
    # Given: once, not again while the phone doesn't show it yet
    freezer.tick(timedelta(minutes=1))
    await sync.async_pending_tick()
    assert len(given) == 1


async def test_family_safety_extra_time_waits_for_family_safety_and_is_tried_again(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Family Safety's add_time_bonus not there: the extra time waits (fs_wait) and is given once it is, once per
    platform; its allowed hours aren't moved again by the retry."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    await _sam_on_xbox_and_windows(hass, hass_client_no_auth)
    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    sync = _household(hass).sync
    assert any(isinstance(r.get("fs_wait"), dict) for r in sync._given.values())

    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return {"added": True, "until": call.data["until"], "applied_until": call.data["until"], "hold_kept": False}

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    freezer.tick(timedelta(minutes=1))
    await sync.async_pending_tick()
    assert sorted(c.data["platform"] for c in given) == ["Windows", "Xbox"]
    # Microsoft hasn't shown it yet: never given twice
    freezer.tick(timedelta(minutes=1))
    await sync.async_pending_tick()
    assert len(given) == 2
    assert not any(isinstance(r.get("fs_wait"), dict) for r in sync._given.values())


def _fs_platform(hass: HomeAssistant, platform: str, hold: str = "none", **extra) -> None:
    """Sam's Allowed Now sensor of a Family Safety platform, 10 of 60 minutes left."""
    hass.states.async_set(
        f"binary_sensor.sam_{platform.lower()}_allowed_now",
        "on",
        {"user_id": 123456, "platform": platform, "hold": hold, "allowance_minutes": 60, "used_minutes": 50,
         "remaining_minutes": 10, **extra},
    )


async def _sam_on_xbox_and_windows(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    _fs_platform(hass, "Xbox")
    _fs_platform(hass, "Windows")
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(
        hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY, "platforms": ["Xbox", "Windows"]}
    )


async def test_family_safety_extra_time_reaches_windows_too(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """A Family Safety with Windows extra time gets it there as on the Xbox; ending the allow cancels only Hearth's
    own: a parent's extra time that came since on Windows is kept."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    cancelled = async_mock_service(hass, "microsoft_family_safety", "cancel_time_bonus")
    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return {"added": True, "until": call.data["until"], "applied_until": call.data["until"], "hold_kept": False}

    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, supports_response=SupportsResponse.OPTIONAL
    )
    await _sam_on_xbox_and_windows(hass, hass_client_no_auth)

    allow_id = await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert sorted(c.data["platform"] for c in given) == ["Windows", "Xbox"]
    assert all("replace_lock" not in c.data for c in given)

    # A parent gives Windows extra time of their own in the Family Safety app
    _fs_platform(hass, "Windows", hold="parent", override="allowUntil", allow_until="2026-11-12T20:00:00")
    await hass.async_block_till_done()
    await hass.services.async_call(DOMAIN, "allow_end", {"id": allow_id}, blocking=True)
    await hass.async_block_till_done()
    assert [c.data["platform"] for c in cancelled] == ["Xbox"]
    status = _household(hass).enforcement.status_of("person.sam")["family_safety"]
    assert status["last"]["extra_time_kept"] == ["Windows"]


async def test_windows_extra_time_is_skipped_quietly_where_family_safety_has_none(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Upstream's Family Safety gives extra time on the Xbox only (its schema takes no other platform)."""
    import voluptuous as vol

    from homeassistant.helpers import config_validation as cv

    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    given: list[ServiceCall] = []

    async def add_time_bonus(call: ServiceCall):
        given.append(call)
        return {"added": True, "until": call.data["until"]}

    xbox_only = vol.Schema(
        {
            vol.Optional("entity_id"): cv.string,
            vol.Optional("account_id"): cv.string,
            vol.Optional("platform", default="Xbox"): vol.In(["Xbox"]),
            vol.Optional("minutes"): int,
            vol.Optional("until"): cv.datetime,
            vol.Optional("replace_lock"): cv.boolean,
        }
    )
    hass.services.async_register(
        "microsoft_family_safety", "add_time_bonus", add_time_bonus, schema=xbox_only,
        supports_response=SupportsResponse.OPTIONAL,
    )
    await _sam_on_xbox_and_windows(hass, hass_client_no_auth)

    await _allow_all(hass, dt_util.now().replace(hour=13, minute=0).isoformat())
    assert [c.data["platform"] for c in given] == ["Xbox"]
    status = _household(hass).enforcement.status_of("person.sam")["family_safety"]
    assert status["last"]["ok"] and "error" not in status["last"]

# E. Explain says what the device does


async def test_explain_names_google_s_own_device_limit(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 0)
    hass.states.async_set(
        "binary_sensor.sam_s_phone_daily_limit_reached", "on", {"child_id": CHILD, "device_id": "dev1"}
    )
    explained = await hass.services.async_call(
        DOMAIN, "explain", {"person": "person.sam", "app": "com.example.chat"}, blocking=True, return_response=True
    )
    assert explained["allowed"] is False
    assert explained["blocked_by"][-1]["kind"] == "device_limit"
    assert explained["blocked_by"][-1]["device"] == "Sam's phone"

    # A bonus on the device: Google's limit doesn't stop it
    _phone(hass, bonus=15)
    explained = await hass.services.async_call(
        DOMAIN, "explain", {"person": "person.sam", "app": "com.example.chat"}, blocking=True, return_response=True
    )
    assert all(b["kind"] != "device_limit" for b in explained["blocked_by"])


async def test_explain_names_a_parent_s_own_family_safety_lock(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    hass.states.async_set(
        "binary_sensor.sam_xbox_allowed_now",
        "off",
        {
            "user_id": 123456,
            "platform": "Xbox",
            "hold": "parent",
            "override": "blockUntil",
            "override_until": "2026-11-08T07:00:00-05:00",
            "allowance_minutes": 60,
            "used_minutes": 10,
            "remaining_minutes": 0,
        },
    )
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    explained = await hass.services.async_call(
        DOMAIN, "explain", {"person": "person.sam", "group": "games"}, blocking=True, return_response=True
    )
    lock = next(b for b in explained["blocked_by"] if b["kind"] == "parent_lock")
    assert lock["platform"] == "Xbox" and lock["until"] == "2026-11-08T07:00:00-05:00"
    first = _household(hass).sync.first_party("person.sam")["family_safety"][0]
    assert first["parent_lock"] and first["allowance_minutes"] == 60


async def test_a_request_answered_in_the_family_safety_app_closes_its_ask(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    hub = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    hass.bus.async_fire(
        "microsoft_family_safety_request", {"account_id": "123456", "request_id": "r1", "platform": "Xbox"}
    )
    await hass.async_block_till_done()
    assert len(hub.asks.pending()) == 1

    # Hearth's own answer comes back as via service: nothing more
    hass.bus.async_fire(
        "microsoft_family_safety_request_resolved",
        {"account_id": "123456", "request_id": "r1", "outcome": "approved", "via": "service"},
    )
    await hass.async_block_till_done()
    assert len(hub.asks.pending()) == 1

    hass.bus.async_fire(
        "microsoft_family_safety_request_resolved",
        {"account_id": "123456", "request_id": "r1", "outcome": "approved", "minutes": 30, "via": "app"},
    )
    await hass.async_block_till_done()
    assert hub.asks.pending() == []
    answered = hub.asks.answered_elsewhere("person.sam")
    assert answered[0]["text"] == "approved in the Family Safety app" and answered[0]["status"] == "approved"


async def test_a_request_gone_without_an_outcome_closes_as_handled_not_expired(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Family Safety only sees a request answered in its app (or on the device) leave Microsoft's list: outcome
    unknown. Someone dealt with it, so it closes as handled outside Hearth, not as expired."""
    from custom_components.hearth.glance import person_glance

    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": "person.sam", "family_safety": FAMILY_SAFETY})
    hub = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    answers = async_capture_events(hass, "hearth_more_time_answered")
    hass.bus.async_fire(
        "microsoft_family_safety_request", {"account_id": "123456", "request_id": "r1", "platform": "Windows"}
    )
    await hass.async_block_till_done()
    hass.bus.async_fire(
        "microsoft_family_safety_request_resolved",
        {"account_id": "123456", "request_id": "r1", "outcome": "unknown", "minutes": None, "via": "app"},
    )
    await hass.async_block_till_done()
    assert hub.asks.pending() == []
    assert answers[-1].data["status"] == "handled" and answers[-1].data["answered_in"] == "family_safety"
    answered = hub.asks.answered_elsewhere("person.sam")
    assert answered[0]["status"] == "handled"
    assert answered[0]["text"] == "handled outside Hearth (the Family Safety app or the device)"
    glance = person_glance(_kid(), [], [], [], dt_util.now(), [], answered)
    line = next(item for item in [glance["headline"], *glance["lines"]] if item["key"].startswith("answered:"))
    assert line["text"] == "request handled outside Hearth (the Family Safety app or the device)"


# Views: the household summary (contract 2), Hearth's page


def _kid(**extra) -> dict:
    return {"id": "person.sam", "name": "Sam", "kind": "kid", "groups": [], "playing": [], **extra}


def _grant(endable: bool, via: str = "nintendo", kind: str = "switch", value: str = "Switch") -> dict:
    return {
        "id": "g1",
        "type": "grant",
        "via": via,
        "source": "from the Nintendo app",
        "target": {"kind": kind, "value": value},
        "until": dt_util.now().replace(hour=21, minute=0).isoformat(),
        "endable": endable,
    }


def test_a_grant_is_news_and_endable_ones_are_actions() -> None:
    from custom_components.hearth.glance import person_glance

    now = dt_util.now().replace(hour=17, minute=0)
    glance = person_glance(_kid(), [], [], [], now, [_grant(True)])
    assert glance["headline"] == {"text": "switch open · the nintendo app till 9:00", "level": "notice", "key": "grant:g1"}
    end = next(a for a in glance["actions"] if a["id"] == "grant_end:g1")
    assert end["service"] == "hearth.allow_end" and end["data"] == {"id": "g1"} and end["confirm"]

    glance = person_glance(_kid(), [], [], [], now, [_grant(False, "family_link", "device", "Devices")])
    assert glance["headline"]["text"].startswith("devices open · the family link app")
    assert not any(a["id"].startswith("grant_end") for a in glance["actions"])


def test_first_party_limits_status_and_answers_are_lines() -> None:
    from custom_components.hearth.glance import person_glance

    now = dt_util.now().replace(hour=17, minute=0)
    person = _kid(
        first_party={
            "family_link": [{"entity_id": PHONE, "device": "Sam's phone", "blocking": True}],
            "family_safety": [{"platform": "Xbox", "parent_lock": True, "override_until": None}],
        },
        sync={"nintendo": {"held": [], "error": "bonus time is active", "last": None}},
    )
    answered = [{"id": "a1", "text": "approved in the Family Safety app"}]
    glance = person_glance(person, [], [], [], now, [], answered)
    keys = [glance["headline"]["key"]] + [line["key"] for line in glance["lines"]]
    assert keys[:4] == [f"device_limit:{PHONE}", "parent_lock:xbox", "sync_error:nintendo", "answered:a1"]
    # Older callers (no grants or answers) get what they always did
    assert person_glance(_kid(), [], [], [], now)["headline"]["key"] == "clear"


async def test_the_summary_shows_grants_first_party_limits_and_sync(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    from custom_components.hearth.websocket import summary

    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    limits = await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 30)
    await _budget(hass, "all", 30)
    assert limits[-1].data["daily_minutes"] == 0
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    _phone(hass, bonus=30)
    await hass.async_block_till_done()

    body = summary(hass.config_entries.async_entries(DOMAIN)[0].runtime_data)
    sam = next(p for p in body["people"] if p["id"] == "person.sam")
    assert sam["grants"][0]["source"] == "from the Family Link app" and sam["grants"][0]["endable"]
    phone = sam["first_party"]["family_link"][0]
    assert phone["device"] == "Sam's phone" and phone["minutes_left"] == 30 and phone["bonus_left"] == 30
    assert sam["sync"]["family_link"]["last"]["outcomes"] == {"Devices": "restored"}
    assert sam["allows"] == [] and sam["answered_elsewhere"] == []
    assert any(a["id"].startswith("grant_end:") for a in sam["actions"])
    assert any(line["key"].startswith("grant:") for line in [sam["headline"], *sam["lines"]])


async def test_a_parent_s_bonus_counts_after_hearth_mirrored_one(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Hearth's 15 mirrored to the phone, then out of time again (held with the phone showing 15): a parent's 10 more
    in the Family Link app (25) is the parent's, never taken for Hearth's own 15 twice over."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    async_mock_service(hass, "familylink", "add_time_bonus")
    async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    grants = async_capture_events(hass, "hearth_parent_grant")
    _phone(hass)
    _remaining(hass, 0)
    await _budget(hass, "all", 30)
    await _bonus(hass, "all", 20)  # 15 mirrored to the phone
    _phone(hass, bonus=15)
    await hass.async_block_till_done()
    await _budget(hass, "all", 10)  # out of time again: held, the phone showing Hearth's 15
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    assert grants == []
    _phone(hass, bonus=25)  # a parent's 10
    await hass.async_block_till_done()
    assert [g.data["reason"] for g in grants] == ["bonus time given in the Family Link app"]


async def test_a_parent_s_bonus_grant_lasts_while_their_minutes_do(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Hearth's 15 mirrored and used up first; a parent's 30 on top: with 30 left, all theirs, the grant goes on."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    async_mock_service(hass, "familylink", "add_time_bonus")
    async_mock_service(hass, "familylink", "reset_bonus")
    await _sam_with_family_link(hass, hass_client_no_auth)
    _phone(hass)
    _remaining(hass, 0)
    await _budget(hass, "all", 30)
    await _bonus(hass, "all", 20)  # 15 mirrored
    _phone(hass, bonus=15)
    await hass.async_block_till_done()
    await _budget(hass, "all", 10)
    hass.states.async_set(_weekday_limit(), "0", {"child_id": CHILD})
    await _settle(hass, freezer)
    _phone(hass, bonus=45)  # a parent's 30
    _remaining(hass, 30)
    await hass.async_block_till_done()
    household = _household(hass)
    assert household.grants.of("person.sam")
    # 35 used: 10 left, all the parent's (Hearth's 15 went first)
    hass.states.async_set(
        "sensor.sam_s_phone_active_bonus", "45", {"child_id": CHILD, "device_id": "dev1", "remaining_minutes": 10}
    )
    _phone(hass, bonus=45, tick=1)
    await hass.async_block_till_done()
    assert household.grants.of("person.sam")
