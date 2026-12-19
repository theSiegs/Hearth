"""Linked apps (app_limits.py AppLinks): one household app on every platform, seeded from the starter list's slugs,
added to only by an adult's "Same app?" tap (hearth.link_app), and taken by hearth.block_app, unblock_app, pause,
allow, explain, set_app_limit and clear_app_limit. An adult's blocks reach Hearth's own TVs and phones."""

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.app_limits import base_slug, plain_name
from test_app_blocks import CHILD, FAMILY_LINK, GAME, _call, _household, _lists, _recompute, settled  # noqa: F401
from helpers.enforce import FAMILY_SAFETY
from helpers.people import _household_with_sam
from helpers.sources import _option

SAM = "person.sam"
ROBLOX = "com.roblox.client"
ROBLOX_PC = "appx:RobloxCorporation.RobloxGDK_55nm5eh3cm0pr"
MINECRAFT = "com.mojang.minecraftpe"
MINECRAFT_TRIAL = "com.mojang.minecrafttrialpe"
FS = "microsoft_family_safety"
APPS = "sensor.sam_applications"


def _applications(hass: HomeAssistant, rows: list[dict]) -> None:
    hass.states.async_set(APPS, str(len(rows)), {"user_id": 123456, "applications": rows, "paused_apps": []})


async def _sam(hass: HomeAssistant, hass_client_no_auth, fs: bool = False):
    calls = {
        name: async_mock_service(hass, "familylink", name)
        for name in ("block_app", "unblock_app", "pause_app", "resume_app", "set_app_daily_limit")
    }
    calls |= {f"fs_{name}": async_mock_service(hass, FS, name) for name in ("block_app", "unblock_app", "pause_app",
                                                                             "resume_app", "remove_app_time_limit")}
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(FAMILY_LINK, "0", {"unit_of_measurement": "min", "child_id": CHILD})
    _lists(hass, [ROBLOX, GAME, MINECRAFT], names={ROBLOX: "Roblox", GAME: "A Game", MINECRAFT: "Minecraft"})
    data = {"person": SAM, "family_link": FAMILY_LINK}
    if fs:
        hass.states.async_set(FAMILY_SAFETY, "Sam", {"user_id": 123456})
        _applications(hass, [{"app_id": ROBLOX_PC, "app_name": "Roblox", "blocked": False}])
        data["family_safety"] = FAMILY_SAFETY
    await _option(hass, "enforce", data)
    return calls


def test_a_product_s_slugs_are_one_app_and_names_match_without_the_platform() -> None:
    assert base_slug("roblox-xbox") == base_slug("roblox-windows") == "roblox"
    assert base_slug("minecraft-windows") == "minecraft" and base_slug("youtube") == "youtube"
    assert plain_name("Roblox - Xbox") == plain_name("Roblox") == "roblox"
    assert plain_name("Minecraft for Windows") == "minecraft"


async def test_the_starter_seeds_linked_apps(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    await _sam(hass, hass_client_no_auth)
    links = _household(hass).app_links.links()
    assert links["roblox"]["name"] == "Roblox"
    assert {"pfn:robloxcorporation.robloxgdk_55nm5eh3cm0pr", "xbox:342226876"} <= links["roblox"]["keys"]
    # Android Roblox has no slug in the starter: not linked on its name
    assert "android:com.roblox.client" not in links["roblox"]["keys"]
    assert {"android:com.mojang.minecraftpe", "pfn:microsoft.minecraftuwp_8wekyb3d8bbwe"} <= links["minecraft"]["keys"]
    assert "minecraft-windows" not in links and "roblox-xbox" not in links


async def test_same_app_is_suggested_by_name_and_linked_only_by_an_adult(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam(hass, hass_client_no_auth)
    household = _household(hass)
    [suggestion] = [s for s in household.app_links.suggestions() if s["app"] == "roblox"]
    assert suggestion == {
        "app": "roblox", "name": "Roblox", "item": ROBLOX, "item_name": "Roblox", "where": "Family Link",
        "key": "android:com.roblox.client",
    }
    # Not linked by the suggestion: a rule naming Roblox doesn't reach the Android app yet
    assert household.app_links.held_keys(SAM, "roblox") == set()
    with pytest.raises(ServiceValidationError, match="link one"):
        await _call(hass, "block_app", {"app": "roblox"})

    answer = await _call(hass, "link_app", {"app": "roblox", "key": ROBLOX}, response=True)
    assert answer["linked"] == "android:com.roblox.client" and "android:com.roblox.client" in answer["keys"]
    assert household.app_links.held_keys(SAM, "roblox") == {ROBLOX}
    assert not [s for s in household.app_links.suggestions() if s["app"] == "roblox"]
    # Kept over a restart
    await household.app_links.async_flush()
    from custom_components.hearth.app_limits import AppLinks

    fresh = AppLinks(hass, household, household.hub.entry.entry_id)
    await fresh.async_load()
    assert fresh.own["roblox"]["added"] == ["android:com.roblox.client"]


async def test_not_the_same_is_never_suggested_again_and_takes_a_starter_key_off(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam(hass, hass_client_no_auth)
    household = _household(hass)
    await _call(hass, "link_app", {"app": "roblox", "key": ROBLOX, "same": False})
    assert not [s for s in household.app_links.suggestions() if s["app"] == "roblox"]
    assert household.app_links.held_keys(SAM, "roblox") == set()
    # A starter key taken off: Minecraft's trial isn't Minecraft for this household
    await _call(hass, "link_app", {"app": "minecraft", "key": MINECRAFT_TRIAL, "same": False})
    assert "android:com.mojang.minecrafttrialpe" not in household.app_links.links()["minecraft"]["keys"]
    # And back with a tap
    await _call(hass, "link_app", {"app": "minecraft", "key": MINECRAFT_TRIAL})
    assert "android:com.mojang.minecrafttrialpe" in household.app_links.links()["minecraft"]["keys"]


async def test_link_app_checks_what_it_is_given(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    await _sam(hass, hass_client_no_auth)
    with pytest.raises(ServiceValidationError, match="lowercase"):
        await _call(hass, "link_app", {"app": "Roblox Game!", "key": ROBLOX})
    # One key is one app: Minecraft's package can't be Roblox too
    with pytest.raises(ServiceValidationError, match="is Minecraft already"):
        await _call(hass, "link_app", {"app": "roblox", "key": MINECRAFT})
    with pytest.raises(ServiceValidationError, match="can't tell"):
        await _call(hass, "link_app", {"app": "roblox", "key": "x:"})
    # A new household app of its own
    answer = await _call(hass, "link_app", {"app": "pins", "key": GAME, "name": "Pins"}, response=True)
    assert answer["name"] == "Pins" and _household(hass).app_links.held_keys(SAM, "pins") == {GAME}


async def test_a_block_of_a_linked_app_reaches_every_platform(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam(hass, hass_client_no_auth, fs=True)
    await _call(hass, "link_app", {"app": "roblox", "key": ROBLOX})
    answer = await _call(hass, "block_app", {"app": "roblox"}, response=True)
    assert answer == {"blocked": {SAM: sorted([ROBLOX, ROBLOX_PC])}}
    assert [c.data["package_name"] for c in calls["block_app"]] == [ROBLOX]
    assert [dict(c.data) for c in calls["fs_block_app"]] == [{"entity_id": FAMILY_SAFETY, "app_id": ROBLOX_PC}]
    # Family Link shows it blocked (Hearth's own): the linked app's unblock lifts it there
    _lists(hass, [ROBLOX, GAME, MINECRAFT], blocked=[ROBLOX])
    await _recompute(hass)
    answer = await _call(hass, "unblock_app", {"app": "roblox"}, response=True)
    assert sorted(answer["unblocked"][SAM]) == sorted([ROBLOX, ROBLOX_PC])
    assert [c.data["package_name"] for c in calls["unblock_app"]] == [ROBLOX]


async def test_a_pause_and_an_allow_of_a_linked_app(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam(hass, hass_client_no_auth)
    household = _household(hass)
    await _call(hass, "pause", {"people": [SAM], "app": "minecraft", "minutes": 30})
    from custom_components.hearth.pause import app_pauses_of

    paused = sorted(p["app"] for p in app_pauses_of(hass, SAM))
    assert paused == sorted(household.app_links.held_keys(SAM, "minecraft"))
    assert MINECRAFT in paused
    assert any(MINECRAFT in c.data["packages"] for c in calls["pause_app"])
    why = await _call(hass, "explain", {"person": SAM, "app": "minecraft"}, response=True)
    assert why["app"] == "minecraft" and why["name"] == "Minecraft" and why["allowed"] is False
    assert MINECRAFT in why["keys"] and "pause" in [b["kind"] for b in why["blocked_by"]]
    await _call(hass, "pause_end", {"people": [SAM], "app": "minecraft"})
    assert app_pauses_of(hass, SAM) == []

    answer = await _call(hass, "allow", {"people": [SAM], "app": "minecraft"}, response=True)
    assert isinstance(answer["id"], list) and len(answer["id"]) == len(paused)
    assert {a.app for a in household.allows.of(SAM)} == set(paused)
    await _call(hass, "allow_end", {"people": [SAM], "app": "minecraft"})
    assert household.allows.of(SAM) == []


async def test_a_pause_of_a_linked_app_for_every_kid_skips_a_kid_without_it(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """Roblox is only Sam's (on Windows): pausing it for every kid pauses Sam's, and isn't refused for Alex's sake."""
    from custom_components.hearth.pause import app_pauses_of

    await _sam(hass, hass_client_no_auth, fs=True)
    alex = "person.alex"
    hass.states.async_set(alex, "home", {"friendly_name": "Alex"})
    entry = hass.config_entries.async_entries("hearth")[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "roles": {SAM: "kid", alex: "kid"}})
    await hass.async_block_till_done()
    household = _household(hass)
    assert household.people() == [alex, SAM]
    assert household.app_links.held_keys(alex, "roblox") == set()

    answer = await _call(hass, "pause", {"app": "roblox", "minutes": 30}, response=True)
    assert answer == {"paused": [SAM], "without_app": [alex]}
    assert [p["app"] for p in app_pauses_of(hass, SAM)] == [ROBLOX_PC]
    assert app_pauses_of(hass, alex) == []

    # Named, a kid without it is refused before anyone is paused; nobody having it is refused too
    await _call(hass, "pause_end", {"app": "roblox"})
    with pytest.raises(ServiceValidationError, match="Alex"):
        await _call(hass, "pause", {"people": [SAM, alex], "app": "roblox", "minutes": 30})
    assert app_pauses_of(hass, SAM) == []
    with pytest.raises(ServiceValidationError, match="Roblox"):
        await _call(hass, "pause", {"people": [alex], "app": "roblox", "minutes": 30})


async def test_an_app_limit_of_a_linked_app_counts_every_key_together(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    calls = await _sam(hass, hass_client_no_auth)
    _lists(hass, [ROBLOX, GAME, MINECRAFT, MINECRAFT_TRIAL])
    hass.states.async_set(
        FAMILY_LINK, "45",
        {"unit_of_measurement": "min", "child_id": CHILD,
         "apps": [{"package": MINECRAFT, "minutes": 20}, {"package": MINECRAFT_TRIAL, "minutes": 25}]},
    )
    await _option(hass, "add_source", {"entity_id": FAMILY_LINK, "person": SAM})
    answer = await _call(hass, "set_app_limit", {"app": "minecraft", "minutes": 40}, response=True)
    assert answer["people"][SAM]["used"] == 45.0 and answer["people"][SAM]["held"] is True
    assert sorted(calls["pause_app"][-1].data["packages"]) == [MINECRAFT, MINECRAFT_TRIAL]
    household = _household(hass)
    [group] = [g for g in household._person_document(SAM)["groups"] if g["id"] == "app_limit:minecraft"]
    assert group["apps"] == [MINECRAFT, MINECRAFT_TRIAL] and group["name"] == "Minecraft (daily limit reached)"
    # Each key's explain names the linked app's limit
    why = await _call(hass, "explain", {"person": SAM, "app": MINECRAFT_TRIAL}, response=True)
    [held] = [b for b in why["blocked_by"] if b["kind"] == "app_limit"]
    assert held["app"] == "minecraft" and held["used_minutes"] == 45.0
    # clear_app_limit takes the slug too: no parent's limit on either key
    cleared = await _call(hass, "clear_app_limit", {"app": "minecraft", "dry_run": True}, response=True)
    assert sorted((r["app"], r["result"]) for r in cleared["results"]) == [
        (MINECRAFT, "refused"), (MINECRAFT_TRIAL, "refused")
    ]  # Hearth holds them now


async def test_an_adult_s_block_reaches_hearth_s_tvs_and_phones(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _sam(hass, hass_client_no_auth)
    household = _household(hass)
    assert not [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("block:")]
    await _call(hass, "block_app", {"app": GAME})
    [group] = [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("block:")]
    assert group == {
        "id": f"block:{GAME}", "name": "A Game (blocked)", "minutes_left": 0, "apps": [GAME],
        "paused": {"until": None, "reason": "Blocked", "name": "A Game"},
    }
    # A parent's unblock in Family Link stays theirs: not sent
    household.blocks.parent_unblocked.setdefault(SAM, {})[GAME] = {"at": "now"}
    assert not [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("block:")]
    household.blocks.parent_unblocked[SAM].pop(GAME)
    await _call(hass, "unblock_app", {"app": GAME})
    assert not [g for g in household._person_document(SAM)["groups"] if g["id"].startswith("block:")]
