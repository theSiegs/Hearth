"""The fake Nintendo keeps the quirks Hearth works around (testing/fakes/household/nintendo.py)."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from testing.fakes.household import data
from testing.fakes.household.nintendo import Nintendo, NintendoError

TZ = ZoneInfo("America/New_York")
FAMILY = data.FAMILY_SWITCH_ID  # shared by Sam and Robin, each day of the week
ROBINS = data.ROBIN_SWITCH_ID  # daily mode


class Clock:
    def __init__(self, when: datetime) -> None:
        self.when = when

    def __call__(self) -> datetime:
        return self.when


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 14, 10, 0, tzinfo=TZ))  # a Monday


@pytest.fixture
def ns(clock: Clock) -> Nintendo:
    return Nintendo(data.household(7)["nintendo"], clock)


def console(ns: Nintendo, device_id: str = FAMILY) -> dict:
    return ns.snapshot()["consoles"][device_id]


def test_the_seed_has_a_shared_switch_and_robins_own() -> None:
    consoles = data.household(7)["nintendo"]["consoles"]
    assert [p["nickname"] for p in consoles[FAMILY]["players"]] == ["Sam", "Robin"]
    assert [p["nickname"] for p in consoles[ROBINS]["players"]] == ["Robin"]
    assert all("_" not in device_id for device_id in consoles)


def test_daily_mode_writes_every_day(ns: Nintendo, clock: Clock) -> None:
    ns.call("set_limit", {"device_id": ROBINS, "value": 0})
    assert console(ns, ROBINS)["limit"] == 0
    clock.when += timedelta(days=1)
    assert console(ns, ROBINS)["limit"] == 0


def test_each_day_mode_writes_today_only(ns: Nintendo, clock: Clock) -> None:
    ns.call("set_limit", {"device_id": FAMILY, "value": 0})
    assert console(ns)["limit"] == 0
    clock.when += timedelta(days=1)
    assert console(ns)["limit"] == 120
    ns.call("set_limit", {"device_id": FAMILY, "value": -1})
    assert console(ns)["limit"] == -1


def test_extra_time_blocks_every_play_timer_setter(ns: Nintendo) -> None:
    ns.parent("extra", {"device_id": FAMILY, "minutes": 30})
    for service, body in (("set_limit", {"value": 0}), ("set_suspend", {"on": True}),
                          ("set_timer_mode", {"mode": "daily"}), ("set_bedtime", {"which": "alarm", "value": "20:00"})):
        with pytest.raises(NintendoError, match="Extra playing time is active for the current day: 30") as err:
            ns.call(service, {"device_id": FAMILY, **body})
        assert err.value.kind == "raw"
    with pytest.raises(NintendoError, match="Extra playing time is currently active") as err:
        ns.call("update_daily_restrictions", {"device_id": FAMILY, "day_of_week": "monday", "max_play_time": 60})
    assert err.value.kind == "validation"


def test_unlimited_extra_time_blocks_too(ns: Nintendo) -> None:
    ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": -1})
    assert console(ns)["time_extended"] == -1
    with pytest.raises(NintendoError, match=": -1 minutes"):
        ns.call("set_limit", {"device_id": FAMILY, "value": 0})
    with pytest.raises(NintendoError, match="can't be extended any more today"):
        ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 10})


def test_extra_time_ends_at_midnight(ns: Nintendo, clock: Clock) -> None:
    ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 30})
    assert console(ns)["time_extended"] == 30
    clock.when += timedelta(days=1)
    assert console(ns)["time_extended"] is None
    ns.call("set_limit", {"device_id": FAMILY, "value": 0})


def test_cancel_bonus_time(ns: Nintendo) -> None:
    ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 15})
    ns.call("cancel_bonus_time", {"device_id": FAMILY})
    assert console(ns)["time_extended"] is None


def test_extra_time_into_bedtime_pushes_the_alarm(ns: Nintendo, clock: Clock) -> None:
    clock.when = clock.when.replace(hour=20, minute=30)
    ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 60})
    snap = console(ns)
    assert snap["bedtime_alarm"] == "22:00:00"
    ns.call("cancel_bonus_time", {"device_id": FAMILY})
    assert console(ns)["bedtime_alarm"] == "21:00:00"


def test_no_extra_time_in_bedtime(ns: Nintendo, clock: Clock) -> None:
    clock.when = clock.when.replace(hour=21, minute=30)
    with pytest.raises(NintendoError, match="past the set bedtime") as err:
        ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 10})
    assert err.value.kind == "raw"


def test_time_remaining(ns: Nintendo, clock: Clock) -> None:
    played = console(ns)["played"]
    assert console(ns)["time_remaining"] == max(0, 120 - played)
    ns.call("add_bonus_time", {"device_id": FAMILY, "bonus_time": 20})
    assert console(ns)["time_remaining"] == max(0, 140 - played)
    clock.when = clock.when.replace(hour=20, minute=50)
    assert console(ns)["time_remaining"] == min(max(0, 140 - played), 10)  # to the bedtime alarm
    ns.call("cancel_bonus_time", {"device_id": FAMILY})
    ns.call("set_limit", {"device_id": FAMILY, "value": -1})
    assert console(ns)["time_remaining"] == 24 * 60 - (20 * 60 + 50)  # no limit: to midnight


def test_update_daily_restrictions_replaces_the_weekday(ns: Nintendo) -> None:
    ns.call("update_daily_restrictions", {"device_id": FAMILY, "day_of_week": "monday"})
    snap = console(ns)
    assert snap["limit"] == -1 and snap["bedtime_alarm"] == "00:00:00" and snap["bedtime_end_time"] == "00:00:00"
    ns.call("update_daily_restrictions", {"device_id": FAMILY, "day_of_week": "monday", "max_play_time": 45,
                                          "bedtime_start": "20:00", "bedtime_end": "07:00"})
    snap = console(ns)
    assert (snap["limit"], snap["bedtime_alarm"], snap["bedtime_end_time"]) == (45, "20:00:00", "07:00:00")
    with pytest.raises(NintendoError, match="out of range") as err:
        ns.call("update_daily_restrictions", {"device_id": FAMILY, "day_of_week": "monday",
                                              "bedtime_start": "12:00", "bedtime_end": "07:00"})
    assert err.value.key == "bedtime_out_of_range"


def test_update_daily_restrictions_needs_each_day_mode(ns: Nintendo) -> None:
    with pytest.raises(NintendoError, match="different for each day") as err:
        ns.call("update_daily_restrictions", {"device_id": ROBINS, "day_of_week": "monday"})
    assert err.value.kind == "validation"


def test_an_upload_moves_the_console_and_its_players_together(ns: Nintendo, clock: Clock) -> None:
    before = console(ns)
    ns.parent("upload", {"device_id": FAMILY, "players": {"Sam": 7}})
    after = console(ns)
    assert after["played"] == before["played"] + 7
    minutes = {p["nickname"]: p["minutes"] for p in after["players"]}
    assert minutes["Sam"] == before["players"][0]["minutes"] + 7
    assert minutes["Robin"] == before["players"][1]["minutes"]
    assert after["last_sync"] == clock.when.isoformat()


def test_yesterdays_summary_reads_zero(ns: Nintendo, clock: Clock) -> None:
    ns.parent("upload", {"device_id": FAMILY, "players": {"Robin": 5}})
    clock.when += timedelta(days=1)
    snap = console(ns)
    assert snap["played"] == 0 and all(p["minutes"] == 0 for p in snap["players"])
    ns.parent("upload", {"device_id": FAMILY, "players": {"Robin": 3}})
    assert console(ns)["played"] == 3


def test_a_parent_changes_the_limit_through_extra_time(ns: Nintendo) -> None:
    ns.parent("extra", {"device_id": FAMILY, "minutes": 10})
    ns.parent("limit", {"device_id": FAMILY, "minutes": 200})
    assert console(ns)["limit"] == 200


def test_the_allow_list(ns: Nintendo) -> None:
    apps = ns.call("list_applications", {"device_id": FAMILY})["applications"]
    assert apps[0] == {"application_id": "0100ABCDEF012000", "name": "Example Kart Game", "allowed": False,
                       "image": None}
    answer = ns.call("set_app_allowed", {"device_id": FAMILY, "application_id": "0100ABCDEF012000", "allowed": True})
    assert answer == {"application_id": "0100ABCDEF012000", "name": "Example Kart Game", "allowed": True,
                      "changed": True}
    with pytest.raises(NintendoError, match="No application with ID 0100FFFFFFFFF000") as err:
        ns.call("set_app_allowed", {"device_id": FAMILY, "application_id": "0100FFFFFFFFF000", "allowed": True})
    assert err.value.key == "application_not_found"


def test_unknown_console_and_an_unavailable_one(ns: Nintendo) -> None:
    with pytest.raises(NintendoError, match="not a Nintendo device") as err:
        ns.call("cancel_bonus_time", {"device_id": "nope"})
    assert err.value.kind == "validation"
    ns.parent("available", {"device_id": ROBINS, "available": False})
    assert console(ns, ROBINS)["available"] is False
    with pytest.raises(NintendoError, match="didn't answer"):
        ns.call("set_limit", {"device_id": ROBINS, "value": 30})
