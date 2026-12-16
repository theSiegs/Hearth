"""The fake Family Link keeps the quirks Hearth works around (testing/fakes/household/familylink.py)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from testing.fakes.household import data
from testing.fakes.household.familylink import FamilyLink, FamilyLinkError

TZ = ZoneInfo("America/New_York")
SAM = data.SAM_ID
ROBIN = data.ROBIN_ID


class Clock:
    def __init__(self, when: datetime) -> None:
        self.when = when

    def __call__(self) -> datetime:
        return self.when


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 14, 10, 0, tzinfo=TZ))  # a Monday, inside School time


@pytest.fixture
def fl(clock: Clock) -> FamilyLink:
    return FamilyLink(data.household(7)["familylink"], clock)


def child(fl: FamilyLink, child_id: str = SAM) -> dict:
    return fl.snapshot()["children"][child_id]


def device(fl: FamilyLink, device_id: str, child_id: str = SAM) -> dict:
    return next(d for d in child(fl, child_id)["devices"] if d["device_id"] == device_id)


def setting(fl: FamilyLink, package: str) -> object:
    return fl.data["children"][SAM]["apps"][package]["setting"]


def test_same_seed_same_household() -> None:
    assert data.household(3) == data.household(3)
    assert data.household(3) != data.household(4)


def test_school_time_runs_in_the_weekly_window(fl: FamilyLink) -> None:
    phone = device(fl, "samphone01")
    assert phone["school_time_active"] is True
    assert phone["schooltime_end"].startswith("2026-12-14T15:00")
    assert child(fl)["policies"]["school_time_today"] is True


def test_switching_school_time_on_opens_it_until_2359(fl: FamilyLink, clock: Clock) -> None:
    fl.call("school_switch", {"child_id": SAM, "on": False})
    assert device(fl, "samphone01")["school_time_active"] is False
    assert fl.data["children"][SAM]["policies"]["school_time_weekly"] is False
    clock.when = clock.when.replace(hour=16)
    fl.call("school_switch", {"child_id": SAM, "on": True})
    phone = device(fl, "samphone01")
    assert phone["school_time_active"] is True
    assert phone["schooltime_end"].startswith("2026-12-14T23:59")


def test_today_scope_pins_the_window_even_with_the_switch_off(fl: FamilyLink) -> None:
    fl.call("school_switch", {"child_id": SAM, "on": False})
    fl.call("set_school_time", {"child_id": SAM, "start_time": "08:10", "end_time": "15:00", "scope": "today"})
    phone = device(fl, "samphone01")
    assert phone["school_time_active"] is True
    assert phone["schooltime_end"].startswith("2026-12-14T15:00")
    # The weekly policy is untouched: still off from the switch
    assert fl.data["children"][SAM]["policies"]["school_time_weekly"] is False


def test_yesterdays_overrides_stop_counting(fl: FamilyLink, clock: Clock) -> None:
    fl.call("school_switch", {"child_id": SAM, "on": True})  # now -> 23:59 today
    clock.when = clock.when.replace(day=15, hour=16)
    assert device(fl, "samphone01")["school_time_active"] is False


def test_school_time_end_before_start_is_refused(fl: FamilyLink) -> None:
    with pytest.raises(FamilyLinkError, match="rejected school time 15:00-08:00"):
        fl.call("set_school_time", {"child_id": SAM, "start_time": "15:00", "end_time": "08:00", "scope": "today"})


def test_one_setting_per_app(fl: FamilyLink) -> None:
    pkg = "com.example.blocks"
    fl.call("pause_app", {"child_id": SAM, "packages": [pkg]})
    assert setting(fl, pkg) == {"limit": 1, "enabled": True}
    fl.call("set_app_daily_limit", {"child_id": SAM, "package_name": pkg, "minutes": 30})
    assert setting(fl, pkg) == {"limit": 30, "enabled": True}
    paused = {p["package"]: p for p in child(fl)["paused_apps"]}
    assert paused[pkg]["pause_intact"] is False


def test_a_limit_lifts_a_block(fl: FamilyLink) -> None:
    pkg = "com.example.racer"  # blocked in the seed
    fl.call("set_app_daily_limit", {"child_id": SAM, "package_name": pkg, "minutes": 30})
    assert setting(fl, pkg) == {"limit": 30, "enabled": True}


def test_pause_skips_blocked_and_resume_gives_back_the_saved_setting(fl: FamilyLink) -> None:
    fl.call("set_app_daily_limit", {"child_id": SAM, "package_name": "com.whatsapp", "minutes": 45})
    answer = fl.call("pause_app", {"child_id": SAM, "packages": ["com.whatsapp", "com.example.racer"]})
    assert answer["paused"] == ["com.whatsapp"]
    assert answer["skipped"] == {"com.example.racer": "blocked"}
    answer = fl.call("resume_app", {"child_id": SAM, "packages": ["com.whatsapp", "com.example.music"]})
    assert answer["resumed"] == {"com.whatsapp": 45}
    assert answer["not_paused"] == ["com.example.music"]
    assert setting(fl, "com.whatsapp") == {"limit": 45, "enabled": True}


def test_resume_keeps_a_parents_change(fl: FamilyLink) -> None:
    fl.call("pause_app", {"child_id": SAM, "packages": ["com.whatsapp"]})
    fl.parent("app_setting", {"child_id": SAM, "package": "com.whatsapp", "value": 20})
    answer = fl.call("resume_app", {"child_id": SAM, "packages": ["com.whatsapp"]})
    assert answer["kept_current"] == {"com.whatsapp": 20}
    assert setting(fl, "com.whatsapp") == {"limit": 20, "enabled": True}


def test_an_app_that_ignores_a_one_minute_limit(fl: FamilyLink) -> None:
    fl.data["children"][SAM]["apps"]["com.example.music"]["ignores_limit"] = True
    fl.call("pause_app", {"child_id": SAM, "packages": ["com.example.music"]})
    paused = {p["package"]: p for p in child(fl)["paused_apps"]}
    assert paused["com.example.music"]["pause_intact"] is False


def test_lock_writes_the_weekly_row_and_an_override(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0, "day": 1})
    week = child(fl)["week"]["1"]
    assert week["weekly_minutes"] == 0
    assert week["applied_override"] is True and week["effective_minutes"] == 0
    assert device(fl, "samphone01")["daily_limit_reached"] is True
    # The TV takes no daily limit and isn't listed
    assert device(fl, "samtv01")["listed"] is False


def test_override_for_another_weekday_cancels_todays(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0})
    fl.data["children"][SAM]["overrides"].append(
        {"uuid": "x", "created_ms": 10**13, "kind": "quota", "device_id": "samphone01", "day": 3, "minutes": 50}
    )
    assert device(fl, "samphone01")["daily_limit_minutes"] == 120


def test_daily_limit_switch_off_deletes_overrides(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0})
    fl.call("daily_limit_switch", {"child_id": SAM, "on": False})
    assert not [o for o in fl.data["children"][SAM]["overrides"] if o["kind"] == "quota"]
    assert device(fl, "samphone01")["daily_limit_enabled"] is False


def test_override_is_enforced_with_the_switch_off(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0})
    fl.data["children"][SAM]["policies"]["daily_limit_switch"] = False  # off without the delete (another path)
    assert device(fl, "samphone01")["daily_limit_reached"] is True


def test_newly_supervised_device_fails_with_the_hint(fl: FamilyLink) -> None:
    with pytest.raises(FamilyLinkError) as err:
        fl.call("set_daily_limit", {"child_id": ROBIN, "daily_minutes": 0})
    text = str(err.value)
    assert "was not applied for device(s): robintablet01." in text
    assert "newly supervised" in text
    assert device(fl, "robintablet01", ROBIN)["listed"] is False


def test_with_the_switch_off_only_the_weekly_row_is_written(fl: FamilyLink) -> None:
    fl.call("daily_limit_switch", {"child_id": SAM, "on": False})
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 30})
    assert fl.data["children"][SAM]["daily_limit_rows"]["1"] == {"minutes": 30}
    assert not [o for o in fl.data["children"][SAM]["overrides"] if o["kind"] == "quota"]


def test_a_bonus_replaces_time_left_and_only_the_newest_shows(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0})
    fl.call("add_time_bonus", {"child_id": SAM, "device_id": "samphone01", "bonus_minutes": 30})
    fl.call("add_time_bonus", {"child_id": SAM, "device_id": "samphone01", "bonus_minutes": 15})
    phone = device(fl, "samphone01")
    assert phone["bonus_minutes"] == 15
    assert phone["remaining_minutes"] == 15.0
    assert phone["usable"] is True
    answer = fl.call("reset_bonus", {"child_id": SAM, "device_id": "samphone01"})
    assert answer["cancelled"] == 2
    assert device(fl, "samphone01")["usable"] is False


def test_unlisted_bonus_succeeds_but_never_shows(fl: FamilyLink) -> None:
    fl.call("add_time_bonus", {"child_id": ROBIN, "device_id": "robintablet01", "bonus_minutes": 30})
    assert not fl.data["children"][ROBIN]["devices"]["robintablet01"]["bonuses"]


def test_bedtime_under_way_isnt_ended_by_moving_its_start(fl: FamilyLink, clock: Clock) -> None:
    clock.when = clock.when.replace(hour=21, minute=30)
    assert device(fl, "samphone01")["bedtime_active"] is True
    fl.call("set_bedtime", {"child_id": SAM, "start_time": "22:30", "end_time": "06:30", "scope": "today"})
    assert device(fl, "samphone01")["bedtime_active"] is True


def test_enable_bedtime_uses_todays_weekly_hours(fl: FamilyLink, clock: Clock) -> None:
    fl.call("bedtime_switch", {"child_id": SAM, "on": False})
    clock.when = clock.when.replace(hour=21, minute=30)
    assert device(fl, "samphone01")["bedtime_active"] is False
    fl.call("enable_bedtime", {"child_id": SAM})
    assert device(fl, "samphone01")["bedtime_active"] is True
    assert device(fl, "samphone01")["bedtime_start"].startswith("2026-12-14T21:00")


def test_parent_unlock_shows_code_4(fl: FamilyLink) -> None:
    fl.parent("unlock", {"child_id": SAM, "device_id": "samphone01"})
    phone = device(fl, "samphone01")
    assert phone["lock_override_code"] == 4
    assert phone["usable"] is True


def test_unknown_service_is_a_validation_error(fl: FamilyLink) -> None:
    with pytest.raises(FamilyLinkError) as err:
        fl.call("nope", {})
    assert err.value.kind == "validation"


def test_a_daily_limit_for_one_device_locks_that_one_only(fl: FamilyLink) -> None:
    fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0, "device_id": "samphone01"})
    assert device(fl, "samphone01")["daily_limit_reached"] is True
    assert device(fl, "samtablet01")["daily_limit_reached"] is not True
    with pytest.raises(FamilyLinkError):
        fl.call("set_daily_limit", {"child_id": SAM, "daily_minutes": 0, "device_id": "nosuchdevice"})


def test_school_time_takes_windows_or_enabled_as_the_real_service(fl: FamilyLink) -> None:
    fl.call("set_school_time", {"child_id": SAM, "day": 1, "windows": ["08:00-11:00", "12:00-14:30"]})
    slot = fl.data["children"][SAM]["school_slots"]["1"]
    assert (slot["start"], slot["end"], slot["windows"]) == ("08:00", "14:30", ["08:00-11:00", "12:00-14:30"])
    fl.call("set_school_time", {"child_id": SAM, "day": 1, "enabled": False})
    assert slot["enabled"] is False
    for wrong in (
        {"enabled": True, "start_time": "08:00", "end_time": "09:00"},
        {"windows": ["08:00-09:00"], "start_time": "08:00"},
        {"start_time": "08:00"},
        {"enabled": True, "scope": "today"},
    ):
        with pytest.raises(FamilyLinkError) as err:
            fl.call("set_school_time", {"child_id": SAM, "day": 1, **wrong})
        assert err.value.kind == "validation"
