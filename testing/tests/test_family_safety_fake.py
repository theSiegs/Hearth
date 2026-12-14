"""The fake Family Safety keeps the quirks Hearth works around (testing/fakes/household/family_safety.py)."""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from zoneinfo import ZoneInfo

import pytest

from testing.fakes.household import data
from testing.fakes.household.family_safety import FamilySafety, FamilySafetyError

TZ = ZoneInfo("America/New_York")
SAM = data.SAM_FS_ID
RACING = "x:xboxplt:9N0000000001"  # a 60-minute limit in the seed
VIDEO = "x:xboxplt:9N0000000003"  # blocked by a parent in the seed
PAINT = "appx:Example.Paint_8wekyb3d8bbwe"


class Clock:
    def __init__(self, when: datetime) -> None:
        self.when = when

    def __call__(self) -> datetime:
        return self.when


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 14, 10, 0, tzinfo=TZ))  # a Monday


@pytest.fixture
def fs(clock: Clock) -> FamilySafety:
    return FamilySafety(data.household(7)["family_safety"], clock)


def child(fs: FamilySafety) -> dict:
    return fs.snapshot()["children"][SAM]


def platform(fs: FamilySafety, name: str) -> dict:
    return child(fs)["platform_state"][name]


def midnight(clock: Clock) -> str:
    return (clock.when.replace(hour=0, minute=0) + timedelta(days=1)).isoformat()


def app(fs: FamilySafety, app_id: str) -> dict:
    return next(a for a in child(fs)["applications"] if a["app_id"] == app_id)


def test_same_seed_same_parts() -> None:
    assert data.household(3)["family_safety"] == data.household(3)["family_safety"]
    assert data.household(3)["nintendo"] == data.household(3)["nintendo"]


def test_within_limits_and_the_week_runs_from_sunday(fs: FamilySafety) -> None:
    windows = platform(fs, "Windows")
    assert windows["reason"] == "within_limits" and windows["allowed_now"] is True
    assert windows["allowed_ranges"] == [{"begin": "07:00:00", "end": "21:00:00"}]
    assert windows["hold"] == "none" and windows["override"] == "none"
    week = child(fs)["week"]["Windows"]
    assert list(week)[0] == "sunday"
    assert len(week["monday"]["slots"]) == 48 and week["monday"]["slots"][14] is True
    assert week["monday"]["slots"][13] is False


def test_outside_hours_and_allowance_used(fs: FamilySafety, clock: Clock) -> None:
    clock.when = clock.when.replace(hour=6)
    assert platform(fs, "Windows")["reason"] == "outside_allowed_hours"
    clock.when = clock.when.replace(hour=10)
    fs.parent("usage", {"account_id": SAM, "platform": "Windows", "minutes": 200})
    assert platform(fs, "Windows")["reason"] == "allowance_used"
    assert platform(fs, "Windows")["remaining_minutes"] == 0


def test_lock_is_ours_until_midnight(fs: FamilySafety, clock: Clock) -> None:
    answer = fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    assert answer["applied"]["type"] == "blockUntil" and answer["applied"]["valid_until"].endswith("Z")
    xbox = platform(fs, "Xbox")
    assert (xbox["reason"], xbox["hold"], xbox["override"], xbox["blocked"]) == ("locked", "ours", "blockUntil", True)
    assert xbox["override_until"] == midnight(clock)


def test_extra_time_over_our_lock_needs_replace_lock_and_the_lock_comes_back(fs: FamilySafety, clock: Clock) -> None:
    fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    until = (clock.when + timedelta(minutes=30)).replace(tzinfo=None).isoformat()
    with pytest.raises(FamilySafetyError, match="Pass replace_lock: true"):
        fs.call("add_time_bonus", {"account_id": SAM, "platform": "Xbox", "until": until})
    answer = fs.call("add_time_bonus", {"account_id": SAM, "platform": "Xbox", "until": until, "replace_lock": True})
    assert answer["hold_kept"] is True and answer["replaced_lock"] is True
    xbox = platform(fs, "Xbox")
    assert (xbox["reason"], xbox["hold"], xbox["override"]) == ("extra_time", "bonus_ours", "allowUntil")
    clock.when += timedelta(minutes=31)
    xbox = platform(fs, "Xbox")
    assert (xbox["hold"], xbox["override"]) == ("ours", "blockUntil")
    assert xbox["override_until"] == midnight(clock)


def test_extra_time_over_a_parents_lock_is_refused(fs: FamilySafety) -> None:
    fs.parent("lock", {"account_id": SAM, "platform": "Xbox", "hours": 5})
    assert platform(fs, "Xbox")["hold"] == "parent"
    with pytest.raises(FamilySafetyError, match="The Xbox is locked"):
        fs.call("add_time_bonus", {"account_id": SAM, "platform": "Xbox", "minutes": 30, "replace_lock": True})


def test_a_lock_never_shortens_a_parents_longer_one(fs: FamilySafety, clock: Clock) -> None:
    fs.parent("lock", {"account_id": SAM, "platform": "Xbox", "hours": 48})
    answer = fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    assert answer["applied"] == "parent_lock_kept"
    assert platform(fs, "Xbox")["hold"] == "parent"


def test_a_lock_replaces_a_parents_extra_time(fs: FamilySafety, clock: Clock) -> None:
    fs.parent("extra_time", {"account_id": SAM, "platform": "Xbox", "minutes": 60})
    xbox = platform(fs, "Xbox")
    assert (xbox["hold"], xbox["override"]) == ("parent", "allowUntil") and xbox["allow_until"]
    answer = fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    assert answer["prior"]["type"] == "allowUntil"
    assert platform(fs, "Xbox")["hold"] == "ours"
    answer = fs.call("unlock_platform", {"account_id": SAM, "platform": "Xbox"})
    assert answer["applied"]["type"] == "none" and answer["applied"]["not_restored"]["type"] == "allowUntil"


def test_a_parent_unlocking_our_lock(fs: FamilySafety, clock: Clock) -> None:
    fs.call("lock_platform", {"account_id": SAM, "platform": "Windows", "until": midnight(clock)})
    fs.parent("unlock", {"account_id": SAM, "platform": "Windows"})
    windows = platform(fs, "Windows")
    assert (windows["hold"], windows["override"]) == ("parent", "none")
    assert fs.call("unlock_platform", {"account_id": SAM, "platform": "Windows"})["applied"] == "not_locked"
    assert platform(fs, "Windows")["hold"] == "none"


def test_unlock_answers(fs: FamilySafety, clock: Clock) -> None:
    assert fs.call("unlock_platform", {"account_id": SAM, "platform": "Xbox"})["applied"] == "not_locked"
    fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    assert fs.call("unlock_platform", {"account_id": SAM, "platform": "Xbox"})["applied"] == {"type": "none"}
    fs.parent("lock", {"account_id": SAM, "platform": "Xbox", "hours": 2})
    assert fs.call("unlock_platform", {"account_id": SAM, "platform": "Xbox"})["applied"] == "left_parent_override"
    assert platform(fs, "Xbox")["override"] == "blockUntil"


def test_a_windows_lock_shows_no_end_after_a_restart(fs: FamilySafety, clock: Clock) -> None:
    fs.call("lock_platform", {"account_id": SAM, "platform": "Windows", "until": midnight(clock)})
    fs.parent("restart", {"account_id": SAM})
    assert fs.data["children"][SAM]["overrides"]["Windows"]["until"] is None
    windows = platform(fs, "Windows")
    assert windows["hold"] == "ours"
    assert windows["override_until"] == midnight(clock)  # the fork remembers the end it wrote


def test_locks_unknown_reads_unknown(fs: FamilySafety) -> None:
    fs.parent("locks_known", {"account_id": SAM, "known": False})
    windows = platform(fs, "Windows")
    assert windows["reason"] == "unknown" and windows["allowed_now"] is None
    assert windows["hold"] is None and windows["override"] is None and windows["blocked"] is None


def test_lock_and_bonus_validation(fs: FamilySafety, clock: Clock) -> None:
    with pytest.raises(FamilySafetyError, match="not both") as err:
        fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "duration_hours": 2,
                                  "until": midnight(clock)})
    assert err.value.kind == "validation"
    with pytest.raises(FamilySafetyError, match="is not in the future"):
        fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": clock.when.isoformat()})
    with pytest.raises(FamilySafetyError, match="no Mobile device limits"):
        fs.call("lock_platform", {"account_id": SAM, "platform": "Mobile", "duration_hours": 2})
    with pytest.raises(FamilySafetyError, match="Give either minutes or until"):
        fs.call("add_time_bonus", {"account_id": SAM, "platform": "Xbox"})
    with pytest.raises(FamilySafetyError, match="24 hours at most"):
        fs.call("add_time_bonus", {"account_id": SAM, "until": (clock.when + timedelta(hours=30)).isoformat()})


def test_cancel_time_bonus(fs: FamilySafety, clock: Clock) -> None:
    assert fs.call("cancel_time_bonus", {"account_id": SAM}) == {"cancelled": False, "reason": "no_extra_time"}
    fs.call("lock_platform", {"account_id": SAM, "platform": "Xbox", "until": midnight(clock)})
    with pytest.raises(FamilySafetyError, match="locked, so nothing was cancelled"):
        fs.call("cancel_time_bonus", {"account_id": SAM})
    fs.call("add_time_bonus", {"account_id": SAM, "minutes": 30, "replace_lock": True})
    answer = fs.call("cancel_time_bonus", {"account_id": SAM})
    assert answer["cancelled"] is True and answer["lock_restored"] is True
    assert platform(fs, "Xbox")["hold"] == "ours"


def test_pause_is_a_block_and_resume_gives_the_limit_back(fs: FamilySafety) -> None:
    answer = fs.call("pause_app", {"account_id": SAM, "apps": [RACING, VIDEO, "a:com.example.chat", "x:nope"]})
    assert answer["paused"] == [RACING]
    assert answer["skipped"] == {VIDEO: "already blocked", "a:com.example.chat": "not a Windows or Xbox app",
                                 "x:nope": "unknown app"}
    assert app(fs, RACING)["blocked"] is True
    assert child(fs)["paused_apps"] == [{"app_id": RACING, "app_name": "Example Racing Game", "paused": "ours"}]
    fs.call("remove_app_time_limit", {"account_id": SAM, "app_id": RACING, "app_name": "x"})
    answer = fs.call("resume_app", {"account_id": SAM, "apps": [RACING]})
    assert answer["resumed"] == [RACING]
    row = app(fs, RACING)
    assert row["blocked"] is False and row["limit_minutes"] == 60 and row["limit_enabled"] is True
    assert child(fs)["paused_apps"] == []


def test_a_parent_unblocking_a_paused_app(fs: FamilySafety) -> None:
    fs.call("pause_app", {"account_id": SAM, "apps": PAINT})
    fs.parent("unblock_app", {"account_id": SAM, "app_id": PAINT})
    assert child(fs)["paused_apps"][0]["paused"] == "parent"
    answer = fs.call("resume_app", {"account_id": SAM})
    assert answer["released"] == [PAINT] and answer["resumed"] == []


def test_block_keeps_a_limit_and_unknown_apps_fail(fs: FamilySafety) -> None:
    fs.call("block_app", {"account_id": SAM, "app_id": RACING})
    row = app(fs, RACING)
    assert row["blocked"] is True and row["limit_minutes"] == 60
    with pytest.raises(FamilySafetyError, match=f"Application x:none not found for account {SAM}"):
        fs.call("block_app", {"account_id": SAM, "app_id": "x:none"})


def test_today_only_limit_is_put_back_at_midnight(fs: FamilySafety, clock: Clock) -> None:
    fs.call("set_screentime_limit", {"account_id": SAM, "today_only": True, "hours": 0, "minutes": 30})
    snap = child(fs)
    assert snap["week"]["Windows"]["monday"]["limit"] == 30
    assert snap["today_only"]["Windows"]["restore_limit_minutes"] == 120
    clock.when += timedelta(days=1)
    snap = child(fs)
    assert snap["week"]["Windows"]["monday"]["limit"] == 120
    assert snap["today_only"] == {}


def test_today_only_keeps_a_parents_change(fs: FamilySafety, clock: Clock) -> None:
    fs.call("set_screentime_intervals", {"account_id": SAM, "today_only": True, "start_hour": 7, "end_hour": 23})
    assert child(fs)["today_only"]["Windows"]["allowed_hours"] == [{"start": "07:00", "end": "23:00"}]
    fs.parent("day", {"account_id": SAM, "weekday": "monday", "end": 20 * 60})
    clock.when += timedelta(days=1)
    assert fs.data["children"][SAM]["windows_week"]["monday"]["end"] == 20 * 60


def test_schedule_errors(fs: FamilySafety) -> None:
    with pytest.raises(FamilySafetyError, match="day_of_week is required unless today_only is set"):
        fs.call("set_screentime_limit", {"account_id": SAM, "hours": 1})
    with pytest.raises(FamilySafetyError, match=r"today_only changes today \(day_of_week 1\), not day 3"):
        fs.call("set_screentime_limit", {"account_id": SAM, "today_only": True, "day_of_week": 3, "hours": 1})
    with pytest.raises(FamilySafetyError, match="end must be later than start"):
        fs.call("set_screentime_intervals", {"account_id": SAM, "day_of_week": 0, "start_hour": 9, "end_hour": 8})


def test_sunday_is_day_0_and_an_end_of_24_shows_2359(fs: FamilySafety) -> None:
    fs.call("set_screentime_limit", {"account_id": SAM, "day_of_week": 0, "hours": 24})
    fs.call("set_screentime_intervals", {"account_id": SAM, "day_of_week": 0, "start_hour": 0, "end_hour": 24})
    sunday = child(fs)["week"]["Windows"]["sunday"]
    assert sunday["limit"] == 1440 and sunday["allowance"] == "1.00:00:00"
    assert (sunday["start"], sunday["end"]) == ("00:00:00", "23:59:00")
    assert all(sunday["slots"])


def test_xbox_limits_exist_only_with_its_schedule(fs: FamilySafety) -> None:
    fs.parent("xbox_schedule", {"account_id": SAM, "on": False})
    assert child(fs)["week"]["Xbox"] is None
    with pytest.raises(FamilySafetyError, match="Xbox schedule is off"):
        fs.call("set_screentime_limit", {"account_id": SAM, "platform": "Xbox", "day_of_week": 1, "hours": 1})


def test_approving_a_request_gives_extra_time_on_its_platform(fs: FamilySafety, clock: Clock) -> None:
    rid = fs.parent("request", {"account_id": SAM, "platform": "Xbox", "app_id": RACING,
                                "app_name": "Example Racing Game"})["request_id"]
    request = child(fs)["requests"][0]
    assert request["puid"] == SAM and request["requestedTime"] == 3600000
    fs.call("approve_request", {"request_id": rid, "extension_minutes": 45})
    xbox = platform(fs, "Xbox")
    assert (xbox["override"], xbox["hold"]) == ("allowUntil", "parent")
    assert xbox["allow_until"] == (clock.when + timedelta(minutes=45)).isoformat()
    assert child(fs)["requests"] == []
    assert fs.snapshot()["resolved"][rid] == {"outcome": "approved", "minutes": 45, "via": "service"}
    with pytest.raises(FamilySafetyError, match="is no longer pending"):
        fs.call("deny_request", {"request_id": rid})


def test_a_parent_answering_in_the_app_records_nothing(fs: FamilySafety) -> None:
    rid = fs.parent("request", {"account_id": SAM, "platform": "Windows"})["request_id"]
    fs.parent("answer", {"request_id": rid, "approve": False})
    assert child(fs)["requests"] == [] and rid not in fs.snapshot()["resolved"]


def test_website_failures_name_what_was_done(fs: FamilySafety) -> None:
    fs.data["fail_sites"] = ["bad.test"]
    with pytest.raises(FamilySafetyError) as err:
        fs.call("block_website", {"account_id": SAM, "website": ["good.test", "bad.test"]})
    # The text Hearth parses (fs_site_list.split_failure)
    found = re.search(r"Done: (.*?)\. Failed: (.*)$", str(err.value))
    assert found and found.group(1) == "good.test" and found.group(2).startswith("bad.test (")
    sites = fs.call("get_sites", {"account_id": SAM})
    assert "https://good.test/" in sites["blocked"]
    with pytest.raises(FamilySafetyError, match="give at least one website") as err:
        fs.call("allow_website", {"account_id": SAM, "website": []})
    assert err.value.kind == "validation"


def test_sync_site_list_records_what_it_added(fs: FamilySafety) -> None:
    url = "https://lists.example.test/kids.txt"
    fs.parent("site_list", {"url": url, "domains": ["one.test", "two.test", "example-blocked.test"]})
    answer = fs.call("sync_site_list", {"account_id": SAM, "url": url})
    assert answer["added"]["count"] == 2 and answer["kept"] == 1
    assert fs.snapshot()["site_sync"][SAM][url] == ["one.test", "two.test"]
    assert fs.call("get_sites", {"account_id": SAM})["from_list_by_url"] == {url: ["one.test", "two.test"]}


def test_usage_starts_again_each_day(fs: FamilySafety, clock: Clock) -> None:
    assert child(fs)["screen_time"]["minutes"] == sum(fs.data["children"][SAM]["usage_today"].values())
    clock.when += timedelta(days=1)
    assert child(fs)["screen_time"]["minutes"] == 0
