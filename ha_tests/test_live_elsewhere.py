"""An account's game played on a tablet, a phone or a Switch is one play, not the Xbox's too (live_elsewhere.py)."""

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.counting import DeviceUsage
from custom_components.hearth.live_elsewhere import ANDROID, SWITCH, add_unseen, bare_title, family_of, same_name
from helpers.people import _household_with_sam
from helpers.sources import XBOX_SENSOR, _family_link_phone, _minutes_pass, _option

ALL_TIME = "sensor.hearth_sam_screen_time_today"
GAMES = "sensor.hearth_sam_games_today"
MINECRAFT = "com.mojang.minecraftpe"
ON_ANDROID = ("Minecraft for Android", {"platform": "Android"})
ON_SWITCH = ("Minecraft for Nintendo Switch", {"platform": "Nintendo Switch"})
ON_XBOX = ("Minecraft", {"platform": "Xbox Series X|S"})


def test_the_family_a_title_is_played_on() -> None:
    assert family_of("Minecraft for Android", "Android") == ANDROID
    assert family_of("Minecraft for Nintendo Switch", "Nintendo Switch") == SWITCH
    # The platform counts over the title
    assert family_of("Minecraft for Android", "Xbox Series X|S") is None
    assert family_of("Minecraft", "Windows") is None
    # No platform: the title's end
    assert family_of("Minecraft for Android", None) == ANDROID
    assert family_of("Minecraft for Nintendo Switch 2", None) == SWITCH
    assert family_of("Minecraft", None) is None
    assert bare_title("Minecraft for Android") == "Minecraft"
    assert same_name("Racer for Android", "Racer: Drive it!")
    assert not same_name("Racer for Android", "Racers")


def _same(title: str, item: str) -> bool | None:
    return None if item == "com.example.unnamed" else item == f"app.{title}"


def test_only_what_the_device_does_not_show_is_added() -> None:
    devices = {"tablet": DeviceUsage(100.0, {"app.a": 60.0, "app.video": 40.0})}
    add_unseen(devices, {"a": 90.0}, ["tablet"], "xbox", "live:x@android", _same, "games")
    assert devices["tablet"].total_s == 130 and devices["tablet"].items["app.a"] == 90
    # Another game's time never covers it, nor one title's time two titles
    devices = {"tablet": DeviceUsage(100.0, {"app.a": 60.0, "app.b": 40.0})}
    add_unseen(devices, {"a": 60.0, "b": 50.0, "c": 20.0}, ["tablet"], "xbox", "l", _same, "games")
    assert devices["tablet"].total_s == 130 and devices["tablet"].items["c"] == 20
    # An app with no name, and time on no app, may be the game
    devices = {"tablet": DeviceUsage(50.0, {"com.example.unnamed": 30.0}, 20.0)}
    add_unseen(devices, {"a": 60.0}, ["tablet"], "xbox", "l", _same, "games")
    assert devices["tablet"].total_s == 60
    # Never a TV's, which covers only the game itself
    devices = {"tv": DeviceUsage(90.0, {"com.example.unnamed": 30.0, "app.a": 40.0}, 20.0)}
    add_unseen(devices, {"a": 60.0, "b": 10.0}, ["tablet"], "xbox", "l", _same, "games", ["tv"])
    assert devices["tv"].total_s == 110 and devices["tablet"].total_s == 10


def test_play_on_a_device_hearth_cannot_see_still_counts() -> None:
    # Next to the Xbox's own time, never instead of it
    devices = {"xbox": DeviceUsage(600.0, {"Halo": 600.0})}
    add_unseen(devices, {"a": 300.0}, [], "xbox", "l", _same, "games")
    assert devices["xbox"].total_s == 900
    devices = {}
    add_unseen(devices, {"a": 300.0}, ["phone", "tablet"], "xbox", "l", _same, "games")
    assert devices["xbox"].total_s == 300
    # On two tablets: both cover it, and the rest goes on the one that shows the game
    devices = {"one": DeviceUsage(60.0, {"app.video": 60.0}), "two": DeviceUsage(60.0, {"app.a": 60.0})}
    add_unseen(devices, {"a": 90.0}, ["one", "two"], "xbox", "l", _same, "games")
    assert devices["one"].total_s == 60 and devices["two"].total_s == 90


def _tablet(hass: HomeAssistant, entity_id: str, minutes: float, **apps: float) -> None:
    packages = {"minecraft": (MINECRAFT, "Minecraft: Dream it, Build it!"), "video": ("com.example.video", "Video")}
    hass.states.async_set(entity_id, str(minutes), {
        "unit_of_measurement": "min", "child_id": "42", "device_id": "tablet",
        "apps": [{"package": packages[a][0], "name": packages[a][1], "minutes": m} for a, m in apps.items()],
    })


async def _sam(hass: HomeAssistant, client: ClientSessionGenerator, freezer) -> tuple[str, int, int]:
    """Sam with a Family Link tablet and an Xbox account; the tablet's sensor, and the minutes there before."""
    freezer.move_to(dt_util.now().replace(hour=9, minute=0, second=0))
    await _household_with_sam(hass, client)
    tablet = _family_link_phone(hass, "sam_tablet", "tablet", 0)
    hass.states.async_set(XBOX_SENSOR, "unknown", {"platform": None})
    await _option(hass, "add_source", {"entity_id": tablet, "person": "person.sam", "name": "Tablet"})
    await _option(
        hass, "add_source",
        {"entity_id": XBOX_SENSOR, "person": "person.sam", "live": True, "group": "games", "name": "Xbox"},
    )
    return tablet, _minutes(hass, ALL_TIME), _minutes(hass, GAMES)


def _minutes(hass: HomeAssistant, entity_id: str) -> int:
    return int(float(hass.states.get(entity_id).state))


async def _play(hass: HomeAssistant, freezer, what: tuple[str, dict], minutes: int) -> None:
    hass.states.async_set(XBOX_SENSOR, *what)
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, minutes)
    hass.states.async_set(XBOX_SENSOR, "unknown", {"platform": None})
    await hass.async_block_till_done()


async def test_a_morning_on_the_tablet_counts_once(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """The shape of a real morning: two plays, Family Link up to an hour behind and catching up in steps."""
    tablet, before, games = await _sam(hass, hass_client_no_auth, freezer)
    await _play(hass, freezer, ON_ANDROID, 50)
    # Family Link has said nothing yet: the live timing already counts
    assert _minutes(hass, ALL_TIME) == before + 50
    _tablet(hass, tablet, 51, minecraft=51)
    await hass.async_block_till_done()
    assert _minutes(hass, ALL_TIME) == before + 51
    await _minutes_pass(hass, freezer, 25)
    await _play(hass, freezer, ON_ANDROID, 40)
    assert _minutes(hass, ALL_TIME) in (before + 90, before + 91)
    _tablet(hass, tablet, 95, minecraft=92, video=3)
    await hass.async_block_till_done()
    await _play(hass, freezer, ON_ANDROID, 26)
    _tablet(hass, tablet, 121, minecraft=118, video=3)
    await hass.async_block_till_done()
    assert _minutes(hass, ALL_TIME) == before + 121
    assert _minutes(hass, GAMES) == games + 118


async def test_real_xbox_play_still_adds_up(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    tablet, before, games = await _sam(hass, hass_client_no_auth, freezer)
    _tablet(hass, tablet, 30, minecraft=30)
    await _play(hass, freezer, ON_XBOX, 20)
    assert _minutes(hass, ALL_TIME) == before + 50
    assert _minutes(hass, GAMES) == games + 50
    await _play(hass, freezer, ON_ANDROID, 30)
    assert _minutes(hass, ALL_TIME) == before + 50


async def test_a_switch_s_minutes_cover_the_account_s_play_there(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    _tablet_id, before, games = await _sam(hass, hass_client_no_auth, freezer)
    # With no Switch Hearth sees, it counts by itself
    await _play(hass, freezer, ON_SWITCH, 20)
    assert _minutes(hass, ALL_TIME) == before + 20
    switch = er.async_get(hass).async_get_or_create(
        "sensor", "nintendo_parental_controls", "sw_used", suggested_object_id="sam_switch_used"
    ).entity_id
    hass.states.async_set(switch, "0", {"unit_of_measurement": "min"})
    await _option(hass, "add_source", {"entity_id": switch, "person": "person.sam", "group": "games", "name": "Switch"})
    # Nintendo gives a total, no game: it's the same play
    hass.states.async_set(switch, "25", {"unit_of_measurement": "min"})
    await hass.async_block_till_done()
    assert _minutes(hass, ALL_TIME) == before + 25
    assert _minutes(hass, GAMES) == games + 25
