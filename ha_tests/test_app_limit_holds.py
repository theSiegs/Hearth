"""Hearth's own app limits (app_limits.py, hearth.set_app_limit) and the holds they take (enforce.py's app_limit
reason): shared minutes, a ceiling inside the category, held like an adult's pause of the app, and let go only when no
reason to hold it is left (School time, a pause, an allow that lifts a budget, bedtime)."""

from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import enforce
from custom_components.hearth.always_allowed import GLINT
from custom_components.hearth.const import DOMAIN
from test_native_sync import _weekday_limit
from helpers.people import _household_with_sam
from helpers.sources import _option

SAM = "person.sam"
CHILD = "42"
FAMILY_LINK = "sensor.sam_family_link_daily_screen_time"
SCHOOL_SENSOR = "binary_sensor.sam_phone_school_time_active"
WHATSAPP = "com.whatsapp"
YOUTUBE = "com.google.android.youtube"


@pytest.fixture(autouse=True)
def settled(monkeypatch):
    monkeypatch.setattr(enforce, "SETTLE", timedelta(0))


def _household(hass: HomeAssistant):
    return hass.config_entries.async_entries(DOMAIN)[0].runtime_data.household


def _usage(hass: HomeAssistant, **minutes: float) -> None:
    """Sam's phone today, by Family Link: minutes per app (whatsapp=, youtube=)."""
    apps = [{"package": {"whatsapp": WHATSAPP, "youtube": YOUTUBE}[k], "minutes": v} for k, v in minutes.items()]
    hass.states.async_set(
        FAMILY_LINK, str(int(sum(minutes.values()))), {"unit_of_measurement": "min", "child_id": CHILD, "apps": apps}
    )


async def _call(hass: HomeAssistant, service: str, data: dict, response: bool = False):
    result = await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=response)
    await hass.async_block_till_done()
    return result


async def _recompute(hass: HomeAssistant) -> None:
    _household(hass).recompute()
    await hass.async_block_till_done()


async def _sam(hass: HomeAssistant, hass_client_no_auth, freezer, school_apps=(), **minutes):
    freezer.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    calls = {
        name: async_mock_service(hass, "familylink", name)
        for name in ("pause_app", "resume_app", "set_daily_limit", "set_app_daily_limit")
    }
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(SCHOOL_SENSOR, "off", {"child_id": CHILD})
    hass.states.async_set(_weekday_limit(), "600", {"child_id": CHILD})
    _usage(hass, **(minutes or {"whatsapp": 61.0}))
    await _option(hass, "add_source", {"entity_id": FAMILY_LINK, "person": SAM})
    data = {"person": SAM, "family_link": FAMILY_LINK, "fl_backstop": False}
    if school_apps:
        data["school_time_apps"] = list(school_apps)
    await _option(hass, "enforce", data)
    return calls


def _paused(calls) -> list[list[str]]:
    return [sorted(c.data["packages"]) for c in calls["pause_app"]]


def _resumed(calls) -> list[list[str]]:
    return [sorted(c.data["packages"]) for c in calls["resume_app"]]


def _why(hass: HomeAssistant) -> dict[str, str]:
    return _household(hass).enforcement._why.get(f"family_link|{SAM}", {})


async def _limit(hass: HomeAssistant, minutes, app: str = WHATSAPP, **data) -> dict:
    return await _call(hass, "set_app_limit", {"app": app, "minutes": minutes, **data}, True)


# Counting and holding


async def test_an_app_limit_holds_the_app_once_its_shared_minutes_reach_it(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer, whatsapp=30.0)
    events = async_capture_events(hass, "hearth_app_limit_reached")
    answer = await _limit(hass, 60)
    assert answer["people"][SAM] == {
        "weekday": 60, "weekend": 60, "today": 60, "used": 30.0, "held": False, "native": [], "not_covered": [],
    }
    assert calls["pause_app"] == []

    _usage(hass, whatsapp=61.0)
    await hass.async_block_till_done()
    assert _paused(calls) == [[WHATSAPP]]
    assert _why(hass)[WHATSAPP] == "app_limit"
    assert [e.data for e in events] == [{"person": SAM, "app": WHATSAPP, "limit_minutes": 60}]
    # Its time still counts in its category and daily time: the limit is only a ceiling
    household = _household(hass)
    assert household.days[SAM].groups["all"] >= 61 * 60
    # The action log: Hearth's own hold, then Family Link's
    holds = household.activity.query(SAM, "hold_start")
    assert ("app_limit", "hearth") in [(r["reason"], r["by"]) for r in holds]

    # A higher limit lets it go; no native limit was written
    await _limit(hass, 90)
    assert _resumed(calls) == [[WHATSAPP]]
    assert calls["set_app_daily_limit"] == []


async def test_school_days_and_other_days_and_zero(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer, whatsapp=5.0)
    household = _household(hass)
    today = household.app_limits.kind_today(SAM)
    other = "other_days" if today == "weekday" else "school_days"
    # Only the other kind of day: nothing today
    await _limit(hass, 0, days=other)
    assert calls["pause_app"] == []
    # 0 today: closed all day
    await _limit(hass, 0, days="school_days" if today == "weekday" else "other_days")
    assert _paused(calls) == [[WHATSAPP]]
    # Taken off: let go
    await _limit(hass, None)
    assert _resumed(calls) == [[WHATSAPP]]
    assert household.app_limits.rules(SAM) == {}


async def test_unlimited_holds_nothing(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer)
    household = _household(hass)
    monkeypatch.setattr(household.unlimited, "active", lambda person, now=None: {"until": None})
    await _limit(hass, 60)
    assert calls["pause_app"] == []
    monkeypatch.setattr(household.unlimited, "active", lambda person, now=None: None)
    await _recompute(hass)
    assert _paused(calls) == [[WHATSAPP]]


async def test_minutes_used_while_unlimited_don_t_count_toward_an_app_limit(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    from custom_components.hearth import unlimited as unlimited_module

    monkeypatch.setattr(unlimited_module, "SETTLE", timedelta(0))
    calls = await _sam(hass, hass_client_no_auth, freezer, whatsapp=30.0)
    await _limit(hass, 60)
    limits = _household(hass).app_limits
    await _call(hass, "unlimited", {"person": SAM, "until": "turned_off"})
    await _recompute(hass)
    # 50 more minutes while unlimited: nothing held, and none of them count once it ends
    _usage(hass, whatsapp=80.0)
    await hass.async_block_till_done()
    await _recompute(hass)
    assert calls["pause_app"] == []
    await _call(hass, "unlimited_end", {"person": SAM})
    await _recompute(hass)
    assert calls["pause_app"] == []
    assert limits.used[SAM][WHATSAPP] == pytest.approx(30.0, abs=0.2)
    assert limits.held.get(SAM, set()) == set()
    # It picks up where it was: 15 more is 45, then 16 more reaches it (each after that much time)
    freezer.tick(timedelta(minutes=20))
    _usage(hass, whatsapp=95.0)
    await hass.async_block_till_done()
    await _recompute(hass)
    assert limits.used[SAM][WHATSAPP] == pytest.approx(45.0, abs=0.2) and calls["pause_app"] == []
    freezer.tick(timedelta(minutes=20))
    _usage(hass, whatsapp=111.0)
    await hass.async_block_till_done()
    await _recompute(hass)
    assert _paused(calls) == [[WHATSAPP]]


async def test_an_app_limit_set_while_unlimited_runs_counts_what_came_before(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    from custom_components.hearth import unlimited as unlimited_module

    monkeypatch.setattr(unlimited_module, "SETTLE", timedelta(0))
    calls = await _sam(hass, hass_client_no_auth, freezer, whatsapp=30.0)
    await _call(hass, "unlimited", {"person": SAM, "until": "turned_off"})
    await _recompute(hass)
    _usage(hass, whatsapp=40.0)
    await hass.async_block_till_done()
    # Set during the window: the 30 before it still count, the minutes from now on while it runs don't
    await _limit(hass, 35)
    _usage(hass, whatsapp=70.0)
    await hass.async_block_till_done()
    await _call(hass, "unlimited_end", {"person": SAM})
    await _recompute(hass)
    limits = _household(hass).app_limits
    assert limits.used[SAM][WHATSAPP] == pytest.approx(40.0, abs=0.2)
    assert _paused(calls) == [[WHATSAPP]]


async def test_a_limit_reached_today_stays_held_while_the_sources_settle(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60)
    limits = _household(hass).app_limits
    assert limits.held[SAM] == {WHATSAPP}
    now = dt_util.now()
    # Right after a start the count looks low: still held while settling, and after (reached stays reached)
    limits.update({}, now, settling=True)
    assert limits.held[SAM] == {WHATSAPP}
    limits.update({}, now, settling=False)
    assert limits.held[SAM] == {WHATSAPP}
    # A new day starts every count again, settling or not
    limits.reached[SAM] = {WHATSAPP}
    limits.update({}, now + timedelta(days=1), settling=True)
    assert limits.held.get(SAM, set()) == set() and limits.reached.get(SAM, set()) == set()


async def test_a_limit_reached_stays_reached_when_a_later_reading_shows_fewer_minutes(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60)
    assert _paused(calls) == [[WHATSAPP]]
    limits = _household(hass).app_limits
    # A later reading counts fewer minutes, then leaves the app out: still held, nothing resumed
    monkeypatch.setattr(limits, "minutes_used", lambda day, app: 40.0)
    await _recompute(hass)
    monkeypatch.setattr(limits, "minutes_used", lambda day, app: 0.0)
    await _recompute(hass)
    assert calls["resume_app"] == []
    monkeypatch.setattr(limits, "minutes_used", lambda day, app: 40.0)
    assert _household(hass).app_limits.held[SAM] == {WHATSAPP}
    # The same limit set again, or a lower one: still held
    await _limit(hass, 60)
    await _limit(hass, 30)
    assert calls["resume_app"] == []
    # A higher limit than the one it holds at lets it go
    await _limit(hass, 45)
    assert _resumed(calls) == [[WHATSAPP]]
    assert _household(hass).app_limits.held.get(SAM, set()) == set()


async def test_the_limit_reached_at_survives_a_reload(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60)
    household = _household(hass)
    await household.app_limits.async_flush()
    from custom_components.hearth.app_limits import AppLimits

    fresh = AppLimits(hass, household, household.hub.entry.entry_id)
    await fresh.async_load()
    assert fresh.reached_at == {SAM: {WHATSAPP: 60}}
    # After the reload a lower reading still holds it
    fresh.update({}, dt_util.now(), settling=False)
    assert fresh.held[SAM] == {WHATSAPP}


async def test_midnight_lets_it_go(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer)
    freezer.move_to(dt_util.now().replace(hour=23, minute=50))
    await _limit(hass, 60)
    assert _paused(calls) == [[WHATSAPP]]
    # Five past midnight: the source still shows yesterday's minutes, capped to the day so far
    freezer.move_to(dt_util.start_of_local_day(dt_util.now() + timedelta(days=1)) + timedelta(minutes=5))
    await _recompute(hass)
    assert _resumed(calls) == [[WHATSAPP]]
    assert _household(hass).app_limits.reached.get(SAM, set()) == set()


async def test_the_rules_and_today_s_reached_apps_survive_a_reload(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60, days="school_days")
    await _limit(hass, 45, days="other_days")
    household = _household(hass)
    await household.app_limits.async_flush()
    from custom_components.hearth.app_limits import AppLimits

    fresh = AppLimits(hass, household, household.hub.entry.entry_id)
    await fresh.async_load()
    assert fresh.rules(SAM) == {WHATSAPP: {"weekday": 60, "weekend": 45}}
    assert fresh.reached == {SAM: {WHATSAPP}} and fresh.reached_day == dt_util.now().date().isoformat()


# Hold ordering: resumed only when no reason is left


async def test_school_time_and_an_app_limit_resume_only_when_both_are_over(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer, school_apps=[WHATSAPP])
    hass.states.async_set(SCHOOL_SENSOR, "on", {"child_id": CHILD})
    await _recompute(hass)
    assert _paused(calls) == [[WHATSAPP]] and _why(hass)[WHATSAPP] == "school_time"
    await _limit(hass, 60)
    assert len(calls["pause_app"]) == 1  # held already
    # School time ends: the app limit still holds it
    hass.states.async_set(SCHOOL_SENSOR, "off", {"child_id": CHILD})
    await _recompute(hass)
    assert calls["resume_app"] == [] and _why(hass)[WHATSAPP] == "app_limit"
    # School time again, then the limit raised: School time still holds it
    hass.states.async_set(SCHOOL_SENSOR, "on", {"child_id": CHILD})
    await _recompute(hass)
    await _limit(hass, 120)
    assert calls["resume_app"] == [] and _why(hass)[WHATSAPP] == "school_time"
    hass.states.async_set(SCHOOL_SENSOR, "off", {"child_id": CHILD})
    await _recompute(hass)
    assert _resumed(calls) == [[WHATSAPP]]
    assert len(calls["pause_app"]) == 1


async def test_a_pause_and_an_app_limit_resume_only_when_both_are_over(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60)
    assert _paused(calls) == [[WHATSAPP]]
    await _call(hass, "pause", {"people": [SAM], "app": WHATSAPP, "minutes": 30})
    await _limit(hass, 120)
    assert calls["resume_app"] == [] and _why(hass)[WHATSAPP] == "pause"
    await _limit(hass, 60)
    await _call(hass, "pause_end", {"people": [SAM], "app": WHATSAPP})
    assert calls["resume_app"] == [] and _why(hass)[WHATSAPP] == "app_limit"
    await _limit(hass, None)
    assert _resumed(calls) == [[WHATSAPP]]
    assert len(calls["pause_app"]) == 1


async def test_an_allow_doesn_t_lift_an_app_limit_but_lifts_the_budget_under_it(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """YouTube: its category (Video) is out of time and its own limit is used up. An allow of YouTube lifts the
    category's hold of it, not its limit; a higher limit then lets it go."""
    calls = await _sam(hass, hass_client_no_auth, freezer, youtube=6.0)
    await _call(hass, "set_budget", {"person": SAM, "group": "video", "minutes": 10})
    assert YOUTUBE in _paused(calls)[0] and _why(hass)[YOUTUBE] == "budget"
    await _limit(hass, 5, app=YOUTUBE)
    assert _why(hass)[YOUTUBE] == "app_limit"
    held_before = len(calls["resume_app"])
    await _call(hass, "allow", {"people": [SAM], "app": YOUTUBE})
    # Other video apps may go on as they were; YouTube is still held
    assert all(YOUTUBE not in r for r in _resumed(calls)[held_before:])
    assert _why(hass)[YOUTUBE] == "app_limit"
    why = await _call(hass, "explain", {"person": SAM, "app": YOUTUBE}, True)
    assert why["allowed"] is False
    [held] = [b for b in why["blocked_by"] if b["kind"] == "app_limit"]
    assert held["by"] == "hearth.set_app_limit" and held["fix"] == "hearth.set_app_limit"
    assert held["limit_minutes"] == 5 and held["used_minutes"] == 6.0
    await _limit(hass, 30, app=YOUTUBE)
    assert any(YOUTUBE in r for r in _resumed(calls)[held_before:])


async def test_bedtime_and_an_app_limit_let_go_one_at_a_time(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    """The schedule's Sleep locks a Family Link child's devices whole; ending it lets the device lock go, never the
    app its limit still holds."""
    calls = await _sam(hass, hass_client_no_auth, freezer)
    household = _household(hass)
    await _limit(hass, 60)
    assert _paused(calls) == [[WHATSAPP]]
    monkeypatch.setattr(household, "sleep_locks_devices", lambda person: True)
    await _recompute(hass)
    assert [c.data["daily_minutes"] for c in calls["set_daily_limit"]] == [0]
    monkeypatch.setattr(household, "sleep_locks_devices", lambda person: False)
    await _recompute(hass)
    assert [c.data["daily_minutes"] for c in calls["set_daily_limit"]] == [0, 600]
    assert calls["resume_app"] == []
    # And the other way: the limit raised in bedtime lets the app go, the lock stays
    monkeypatch.setattr(household, "sleep_locks_devices", lambda person: True)
    await _recompute(hass)
    await _limit(hass, 120)
    assert _resumed(calls) == [[WHATSAPP]]
    assert [c.data["daily_minutes"] for c in calls["set_daily_limit"]] == [0, 600, 0]


async def test_an_app_a_parent_made_always_allowed_in_family_link_isn_t_paused(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer)
    for suffix, apps in (
        ("_blocked_apps", []), ("_apps_with_time_limits", []), ("_apps_without_limits", []),
        ("_always_allowed_apps", [{"package": WHATSAPP}]),
    ):
        hass.states.async_set(f"sensor.sam{suffix}", str(len(apps)), {"child_id": CHILD, "apps": apps})
    answer = await _limit(hass, 60)
    assert calls["pause_app"] == []
    assert answer["people"][SAM]["not_covered"] == [
        {"provider": "Family Link", "why": "Always allowed in Family Link by a parent: Hearth doesn't pause it"}
    ]
    why = await _call(hass, "explain", {"person": SAM, "app": WHATSAPP}, True)
    assert why["not_covered"] == answer["people"][SAM]["not_covered"]


# Hearth's own devices


async def test_hearth_s_tvs_and_phones_get_a_group_with_no_time_left(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer)
    household = _household(hass)
    assert not [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("app_limit:")]
    await _limit(hass, 60)
    [group] = [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("app_limit:")]
    assert group["id"] == f"app_limit:{WHATSAPP}" and group["minutes_left"] == 0 and group["apps"] == [WHATSAPP]
    assert group["paused"]["reason"] == "Daily limit reached" and group["paused"]["until"]
    await _limit(hass, 120)
    assert not [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("app_limit:")]


# The service


async def test_a_parent_s_own_limit_is_named_and_replaced_only_when_asked(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam(hass, hass_client_no_auth, freezer, whatsapp=10.0)
    for suffix, apps in (
        ("_blocked_apps", []), ("_apps_without_limits", []), ("_always_allowed_apps", []),
        ("_apps_with_time_limits", [{"package": WHATSAPP, "limit_minutes": 132}]),
    ):
        hass.states.async_set(f"sensor.sam{suffix}", str(len(apps)), {"child_id": CHILD, "apps": apps, "paused_apps": []})
    answer = await _limit(hass, 60)
    assert answer["people"][SAM]["native"] == [{"provider": "family_link", "app": WHATSAPP, "limit_minutes": 132}]
    assert "replaced" not in answer and calls["set_app_daily_limit"] == []
    answer = await _limit(hass, 60, replace_native=True)
    assert [(r["result"], r["limit_minutes"]) for r in answer["replaced"]] == [("cleared", 132)]
    assert [dict(c.data) for c in calls["set_app_daily_limit"]] == [
        {"child_id": CHILD, "package_name": WHATSAPP, "minutes": -1}
    ]


async def test_set_app_limit_refuses_what_hearth_never_holds(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, monkeypatch
) -> None:
    await _sam(hass, hass_client_no_auth, freezer)
    household = _household(hass)
    # Glint is never paused at all; an app Hearth keeps Always allowed for the kid isn't either
    with pytest.raises(ServiceValidationError, match="never holds"):
        await _limit(hass, 60, app=GLINT)
    monkeypatch.setattr(household.always, "apps_for", lambda person: {WHATSAPP})
    with pytest.raises(ServiceValidationError, match="always allowed"):
        await _limit(hass, 60)
    monkeypatch.setattr(household.always, "apps_for", lambda person: set())
    with pytest.raises(ServiceValidationError, match="never holds"):
        await _limit(hass, 60, app="com.thesiegs.hearth")
    with pytest.raises(ServiceValidationError, match="package name"):
        await _limit(hass, 60, app="WhatsApp")
    with pytest.raises(ServiceValidationError, match="kids"):
        await _limit(hass, 60, people=["person.nobody"])
    # Taking a limit off Glint is fine (there's none)
    await _limit(hass, None, app=GLINT)


async def test_always_allow_refuses_an_app_with_a_hearth_app_limit(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """The reverse of set_app_limit refusing an app Hearth keeps Always allowed: Always allowed is unlimited time, so
    it would never let the limit hold."""
    await _sam(hass, hass_client_no_auth, freezer)
    await _limit(hass, 60, days="school_days")
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, "always_allow", {"apps": [WHATSAPP]}, True)
    message = str(err.value)
    assert "app limit" in message and "60 min on school days" in message
    assert "hearth.set_app_limit" in message and "minutes: null" in message
    assert WHATSAPP not in (_household(hass).always.configured() or {})
    # Taking one off the list is never refused
    await _call(hass, "always_allow", {"apps": [WHATSAPP], "remove": True}, True)
    # With the limit taken off it's kept always allowed
    await _limit(hass, None)
    answer = await _call(hass, "always_allow", {"apps": [WHATSAPP], "people": [SAM]}, True)
    assert WHATSAPP in answer["always_allowed"]
