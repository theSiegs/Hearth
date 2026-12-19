"""Per-app limits across providers (app_limits.py).

hearth.clear_app_limit: a parent's own Family Link or Family Safety app limit taken off through Hearth, with the
guards always_allowed.py and stray_pauses.py use (blocked apps, Hearth's Always allowed apps, apps Hearth holds, whole
lists only); and hearth.explain's fix hint and Family Safety app limits reached."""

from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import enforce
from custom_components.hearth.always_allowed import GLINT
from custom_components.hearth.enforce import Held
from test_app_blocks import CHILD, GAME, _call, _household, _sam, settled  # noqa: F401
from helpers.enforce import FAMILY_SAFETY
from helpers.people import _household_with_sam
from helpers.sources import _option

SAM = "person.sam"
WHATSAPP = "com.whatsapp"
LIMITS = "sensor.sam_apps_with_time_limits"
FS = "microsoft_family_safety"
APPS = "sensor.sam_applications"
RACER = "x:xboxplt:00000000000000a1"
PAINT = "appx:Example.Paint"


def _limited(hass: HomeAssistant, apps: dict[str, int], paused=(), truncated: bool = False) -> None:
    hass.states.async_set(
        LIMITS,
        str(len(apps)),
        {
            "child_id": CHILD,
            "apps": [{"package": p, "name": p.split(".")[-1].title(), "limit_minutes": m} for p, m in apps.items()],
            "paused_apps": [{"package": p, "pause_intact": True, "prior": 132} for p in paused],
            **({"truncated": True} if truncated else {}),
        },
    )


def _blocked(hass: HomeAssistant, apps: list[str], truncated: bool = False) -> None:
    hass.states.async_set(
        "sensor.sam_blocked_apps",
        str(len(apps)),
        {"child_id": CHILD, "apps": [{"package": p} for p in apps], **({"truncated": True} if truncated else {})},
    )


async def _sam_with_whatsapp_limit(hass: HomeAssistant, hass_client_no_auth):
    calls = await _sam(hass, hass_client_no_auth, [WHATSAPP, GAME])
    calls["set_limit"] = async_mock_service(hass, "familylink", "set_app_daily_limit")
    _limited(hass, {WHATSAPP: 132})
    return calls


def _rows(answer: dict) -> list[tuple]:
    return [(r["person"], r["app"], r["provider"], r["result"], r.get("limit_minutes")) for r in answer["results"]]


# Family Link


async def test_a_parent_s_family_link_limit_is_cleared_through_hearth(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    preview = await _call(hass, "clear_app_limit", {"app": WHATSAPP, "dry_run": True}, response=True)
    assert preview["dry_run"] is True
    assert _rows(preview) == [(SAM, WHATSAPP, "family_link", "would_clear", 132)]
    assert calls["set_limit"] == []

    done = await _call(hass, "clear_app_limit", {"app": WHATSAPP, "people": [SAM]}, response=True)
    assert _rows(done) == [(SAM, WHATSAPP, "family_link", "cleared", 132)]
    assert [dict(c.data) for c in calls["set_limit"]] == [{"child_id": CHILD, "package_name": WHATSAPP, "minutes": -1}]

    # Hearth's own write: the limit taken off isn't told to the adults as made outside Hearth
    household = _household(hass)
    household.outside_apps.check()
    _limited(hass, {})
    household.outside_apps.check()
    await hass.async_block_till_done()
    assert household.activity.query(SAM, "outside_app_change") == []
    # The action log has the call, by app
    [record] = household.activity.query(SAM, "call")[:1]
    assert record["service"] == "familylink.set_app_daily_limit" and record["why"] == "clear_app_limit"


async def test_an_app_with_no_limit_of_its_own_is_left_alone(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    # -1 (the device's limits) and -2 (unlimited) aren't limits of its own; one that's off isn't either
    hass.states.async_set(
        LIMITS, "3",
        {"child_id": CHILD, "paused_apps": [], "apps": [
            {"package": WHATSAPP, "limit_minutes": 60, "enabled": False},
            {"package": GAME, "limit_minutes": -1},
        ]},
    )
    for app in (WHATSAPP, GAME, "com.example.not_installed"):
        answer = await _call(hass, "clear_app_limit", {"app": app}, response=True)
        assert _rows(answer) == [(SAM, app, "family_link", "no_limit", None)]
    assert calls["set_limit"] == []


async def test_a_blocked_app_is_refused_and_an_unknown_blocked_list_too(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """A limit written to a blocked app can lift its block."""
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    _blocked(hass, [WHATSAPP])
    answer = await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True)
    [row] = answer["results"]
    assert row["result"] == "refused" and "blocked" in row["why"]
    _blocked(hass, [], truncated=True)
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused" and "blocked apps" in row["why"]
    hass.states.async_remove("sensor.sam_blocked_apps")
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused"
    assert calls["set_limit"] == []


async def test_an_app_hearth_keeps_always_allowed_is_refused(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """That -2 is Hearth's own: always_allowed.py would write it again, or a -1 would take Glint off the list."""
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    _limited(hass, {WHATSAPP: 132, GLINT: 30})
    [row] = (await _call(hass, "clear_app_limit", {"app": GLINT}, response=True))["results"]
    assert row["result"] == "refused" and "Always allowed" in row["why"]
    # (always_allowed.py's own -2 may go out meanwhile; never a -1)
    assert [c for c in calls["set_limit"] if c.data["minutes"] == -1] == []


async def test_an_app_hearth_holds_waits(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    """Its setting is then Hearth's 1-minute pause: -1 would lift the pause, and the resume would keep the -1."""
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    household = _household(hass)
    key = f"family_link|{SAM}"
    for held in (Held(items={WHATSAPP}), Held(restore={"maybe_paused": [WHATSAPP]})):
        household.enforcement.held[key] = held
        [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
        assert row["result"] == "refused" and "holds it" in row["why"], held
    household.enforcement.held.pop(key)
    # Family Link has a pause record of it (a pause Hearth no longer counts as its own)
    _limited(hass, {WHATSAPP: 1}, paused=[WHATSAPP])
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused"
    assert calls["set_limit"] == []


async def test_nothing_right_after_hearth_let_go_or_from_a_list_cut_short(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    calls = await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    household = _household(hass)
    household.activity.hold(False, SAM, [GAME], "limit", "family_link")
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused" and "a moment ago" in row["why"]
    freezer.tick(timedelta(minutes=4))
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP, "dry_run": True}, response=True))["results"]
    assert row["result"] == "would_clear"
    _limited(hass, {WHATSAPP: 132}, truncated=True)
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused" and "cut short" in row["why"]
    hass.states.async_remove(LIMITS)
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "refused"
    assert calls["set_limit"] == []


async def test_a_call_that_fails_is_said(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    """Family Link's own errors (a session that expired) are plain Exceptions."""
    await _sam(hass, hass_client_no_auth, [WHATSAPP])
    _limited(hass, {WHATSAPP: 132})

    async def set_limit(call: ServiceCall) -> None:
        raise RuntimeError("Session expired")

    hass.services.async_register("familylink", "set_app_daily_limit", set_limit)
    [row] = (await _call(hass, "clear_app_limit", {"app": WHATSAPP}, response=True))["results"]
    assert row["result"] == "failed" and row["why"] == "Session expired"


async def test_the_call_checks_what_it_is_given(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    with pytest.raises(ServiceValidationError, match="package name"):
        await _call(hass, "clear_app_limit", {"app": "WhatsApp"})
    with pytest.raises(ServiceValidationError, match="kids"):
        await _call(hass, "clear_app_limit", {"app": WHATSAPP, "people": ["person.nobody"]})
    # An Xbox app for a kid without Family Safety
    with pytest.raises(ServiceValidationError, match="Family Safety"):
        await _call(hass, "clear_app_limit", {"app": RACER})


async def test_explain_names_the_fix_for_a_parent_s_family_link_limit(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam_with_whatsapp_limit(hass, hass_client_no_auth)
    phone = {"child_id": CHILD, "device_id": "d1", "device_name": "Sam's phone"}
    hass.states.async_set(
        "sensor.sam_phone_daily_screen_time", "140", {**phone, "apps": [{"package": WHATSAPP, "minutes": 133.0}]}
    )
    why = await _call(hass, "explain", {"person": SAM, "app": WHATSAPP}, response=True)
    [held] = [b for b in why["blocked_by"] if b["kind"] == "app_limit"]
    assert held["fix"] == "hearth.clear_app_limit" and held["limit_minutes"] == 132


# Family Safety


def _applications(hass: HomeAssistant, rows: list[dict], **attrs) -> None:
    hass.states.async_set(APPS, str(len(rows)), {"user_id": 123456, "applications": rows, "paused_apps": [], **attrs})


def _racer(**row) -> dict:
    return {"app_id": RACER, "app_name": "Racer", "blocked": False, "usage_minutes": 10, "limit_minutes": 60, **row}


async def _sam_on_family_safety(hass: HomeAssistant, hass_client_no_auth) -> dict:
    calls = {s: async_mock_service(hass, FS, s) for s in ("remove_app_time_limit", "pause_app", "resume_app")}
    hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
    _applications(hass, [_racer(), {"app_id": PAINT, "app_name": "Paint", "blocked": False, "limit_minutes": None}])
    await _household_with_sam(hass, hass_client_no_auth)
    await _option(hass, "enforce", {"person": SAM, "family_safety": FAMILY_SAFETY})
    return calls


async def test_a_parent_s_family_safety_limit_is_cleared_with_its_name_and_platform(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam_on_family_safety(hass, hass_client_no_auth)
    household = _household(hass)
    household.outside_apps.check()
    preview = await _call(hass, "clear_app_limit", {"app": RACER, "dry_run": True}, response=True)
    assert _rows(preview) == [(SAM, RACER, "family_safety", "would_clear", 60)]
    done = await _call(hass, "clear_app_limit", {"app": RACER}, response=True)
    assert _rows(done) == [(SAM, RACER, "family_safety", "cleared", 60)]
    assert [dict(c.data) for c in calls["remove_app_time_limit"]] == [
        {"entity_id": FAMILY_SAFETY, "app_id": RACER, "app_name": "Racer", "platform": "xbox"}
    ]
    # Family Safety shows it gone: Hearth's own, not told
    _applications(hass, [_racer(limit_minutes=None), {"app_id": PAINT, "app_name": "Paint", "blocked": False}])
    household.outside_apps.check()
    await hass.async_block_till_done()
    assert household.activity.query(SAM, "outside_app_change") == []
    # The record names the app
    [record] = [r for r in household.activity.query(SAM, "call") if r.get("why") == "clear_app_limit"]
    assert record["args"]["app_id"] == RACER
    # A Windows app takes its platform from its id; one with no limit isn't touched
    answer = await _call(hass, "clear_app_limit", {"app": PAINT}, response=True)
    assert _rows(answer) == [(SAM, PAINT, "family_safety", "no_limit", None)]
    assert len(calls["remove_app_time_limit"]) == 1


async def test_family_safety_guards(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer) -> None:
    calls = await _sam_on_family_safety(hass, hass_client_no_auth)
    household = _household(hass)

    async def refused(why: str) -> None:
        [row] = (await _call(hass, "clear_app_limit", {"app": RACER}, response=True))["results"]
        assert row["result"] == "refused" and why in row["why"], row

    # Blocked: a parent's block, or Family Safety's pause (a block there)
    _applications(hass, [_racer(blocked=True)])
    await refused("blocked")
    _applications(hass, [_racer()])
    # Hearth holds it, or may hold it (a pause call cut off)
    household.enforcement.held[f"family_safety|{SAM}"] = Held(items={RACER})
    await refused("holds it")
    household.enforcement.held[f"family_safety|{SAM}"] = Held(restore={enforce.FS_MAYBE_PAUSED: [RACER]})
    await refused("holds it")
    household.enforcement.held.pop(f"family_safety|{SAM}")
    # A list cut short, or none
    _applications(hass, [_racer()], truncated=True)
    await refused("cut short")
    hass.states.async_remove(APPS)
    await refused("isn't known")
    _applications(hass, [_racer()])
    # Just let go of a Family Safety hold
    household.activity.hold(False, SAM, [RACER], "limit", "family_safety")
    await refused("a moment ago")
    freezer.tick(timedelta(minutes=4))
    # A Family Safety without the service
    hass.services.async_remove(FS, "remove_app_time_limit")
    await refused("update it")
    assert calls["remove_app_time_limit"] == []


async def test_hearth_s_own_limit_of_an_xbox_app_pauses_it_through_family_safety(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, monkeypatch
) -> None:
    """Shared minutes of an Xbox app: its Family Safety usage counts (a source of the kid's), and once used up it is
    paused through Family Safety's pause_app; a Windows app on a platform Hearth doesn't hold is said, not held."""
    calls = await _sam_on_family_safety(hass, hass_client_no_auth)
    household = _household(hass)
    answer = await _call(hass, "set_app_limit", {"app": PAINT, "minutes": 30}, response=True)
    assert answer["people"][SAM]["not_covered"] == [
        {"provider": "Family Safety", "why": "Hearth doesn't hold Windows apps for them (Configure > Enforce)"}
    ]
    await _call(hass, "set_app_limit", {"app": RACER, "minutes": 30}, response=True)
    assert calls["pause_app"] == []
    # Used up (as counted): Family Safety pauses it, and lets it go once raised
    monkeypatch.setattr(household.app_limits, "minutes_used", lambda day, app: 31.0 if app == RACER else 0.0)
    household.recompute()
    await hass.async_block_till_done()
    assert [dict(c.data) for c in calls["pause_app"]] == [{"entity_id": FAMILY_SAFETY, "apps": [RACER]}]
    assert household.enforcement._why[f"family_safety|{SAM}"][RACER] == "app_limit"
    await _call(hass, "set_app_limit", {"app": RACER, "minutes": 60}, response=True)
    assert [dict(c.data) for c in calls["resume_app"]] == [{"entity_id": FAMILY_SAFETY, "apps": [RACER]}]


async def test_explain_says_a_family_safety_app_limit_was_used_up(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam_on_family_safety(hass, hass_client_no_auth)
    why = await _call(hass, "explain", {"person": SAM, "app": RACER}, response=True)
    assert "app_limit" not in [b["kind"] for b in why["blocked_by"]]
    _applications(hass, [_racer(usage_minutes=61)])
    why = await _call(hass, "explain", {"person": SAM, "app": RACER}, response=True)
    [held] = [b for b in why["blocked_by"] if b["kind"] == "app_limit"]
    assert held == {
        "kind": "app_limit", "by": APPS, "provider": "Family Safety", "app": RACER, "limit_minutes": 60,
        "used_minutes": 61.0, "until": held["until"], "fix": "hearth.clear_app_limit",
    }
    assert why["allowed"] is False
    # From a list cut short, nothing is said
    _applications(hass, [_racer(usage_minutes=61)], truncated=True)
    why = await _call(hass, "explain", {"person": SAM, "app": RACER}, response=True)
    assert "app_limit" not in [b["kind"] for b in why["blocked_by"]]
