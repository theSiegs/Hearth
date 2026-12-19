"""Only real play is timed, and TV off means Xbox off (play_area.py's TV signal, household.py's live sources,
xbox_off.py): a console whose TV set is off or that says paused isn't timed, and one left on with its TV off for 5
minutes is turned off. Anything unsure counts as before and turns nothing off."""

from datetime import timedelta

import pytest

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import voluptuous as vol
from pytest_homeassistant_custom_component.common import async_capture_events, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import enforce
from custom_components.hearth.const import DOMAIN
from custom_components.hearth.play_area import PLAY_AREAS_SCHEMA, console_idle, is_puck, play_areas, tv_on
from custom_components.hearth.xbox_off import EVENT_XBOX_TURNED_OFF, OFF_AFTER, UNTIMED_FOR
from helpers.init import TV_ID
from test_now_playing import _hub, _options
from helpers.people import _household_with_sam
from helpers.sources import XBOX_SENSOR, _minutes_pass, _option

XBOX = "media_player.playroom_xbox"
TV_SET = "media_player.playroom_tv_set"
TV_PLUG = "sensor.playroom_tv_power"
TV_ON = "binary_sensor.playroom_tv_on"
PUCK = "media_player.playroom_google_tv"
GAMES = "sensor.hearth_sam_games_today"
# MediaPlayerEntityFeature.TURN_OFF
CAN_TURN_OFF = {"supported_features": 256}


@pytest.fixture(autouse=True)
def settled(monkeypatch):
    monkeypatch.setattr(enforce, "SETTLE", timedelta(0))


def _signal(tv: str = TV_PLUG, **more) -> dict:
    return {"xbox": XBOX, "tv": tv, **({"above": 20} if tv.startswith("sensor.") else {}), **more}


# The TV signal


async def test_a_tv_signal_says_on_or_off_and_anything_unsure_says_nothing(hass: HomeAssistant) -> None:
    plug = {"play_areas": [_signal()]}
    # No signal set for the console, and no state yet: nothing known
    assert tv_on(hass, {}, XBOX) is None and tv_on(hass, plug, None) is None and tv_on(hass, plug, XBOX) is None
    for state, expected in (("85.5", True), ("20", False), ("0.4", False), ("unknown", None), ("unavailable", None),
                            ("", None), ("nan", None), ("lots", None)):
        hass.states.async_set(TV_PLUG, state, {"unit_of_measurement": "W"})
        assert tv_on(hass, plug, XBOX) is expected, state
    # Another console has no signal
    assert tv_on(hass, plug, "media_player.other_xbox") is None

    flag = {"play_areas": [_signal(TV_ON)]}
    for state, expected in (("on", True), ("off", False), ("unknown", None), ("unavailable", None)):
        hass.states.async_set(TV_ON, state)
        assert tv_on(hass, flag, XBOX) is expected, state

    # The set's own media player: off and standby are off, anything else it says is on
    own = {"play_areas": [_signal(TV_SET)]}
    for state, expected in (("on", True), ("playing", True), ("idle", True), ("off", False), ("standby", False),
                            ("unknown", None), ("unavailable", None)):
        hass.states.async_set(TV_SET, state)
        assert tv_on(hass, own, XBOX) is expected, state


async def test_a_google_tv_puck_never_says_the_tv_is_off(hass: HomeAssistant) -> None:
    """It reads off while the set shows the Xbox's input, exactly when a kid is playing."""
    registry = er.async_get(hass)
    for platform in ("androidtv_remote", "androidtv", "cast", DOMAIN):
        entry = registry.async_get_or_create("media_player", platform, "puck1", suggested_object_id=f"puck_{platform}")
        hass.states.async_set(entry.entity_id, "off")
        assert is_puck(hass, {}, entry.entity_id)
        assert tv_on(hass, {"play_areas": [_signal(entry.entity_id)]}, XBOX) is None, platform
    # A Hearth TV's media player, whatever integration it is
    other = registry.async_get_or_create("media_player", "other", "tv9", suggested_object_id="playroom_google_tv")
    hass.states.async_set(other.entity_id, "off")
    options = {"play_areas": [_signal(other.entity_id)], "media_players": {TV_ID: other.entity_id}}
    assert is_puck(hass, options, other.entity_id) and tv_on(hass, options, XBOX) is None
    # The set's own integration isn't one
    assert not is_puck(hass, {}, other.entity_id)
    assert tv_on(hass, {"play_areas": [_signal(other.entity_id)]}, XBOX) is False


async def test_another_streaming_box_never_says_the_tv_is_off_either(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    """An Apple TV, a Roku player or a Kodi box sits on another input too, and sleeps (standby, off) while the set
    shows the Xbox: taken as the TV, it would turn the console off mid-game."""
    await _household_with_sam(hass, hass_client_no_auth)
    registry = er.async_get(hass)
    boxes = [
        registry.async_get_or_create("media_player", "apple_tv", "box1", suggested_object_id="playroom_apple_tv"),
        registry.async_get_or_create("media_player", "kodi", "box2", suggested_object_id="playroom_kodi"),
        # A Roku player (a stick or box): the Roku integration says so, a receiver
        registry.async_get_or_create(
            "media_player", "roku", "box3", suggested_object_id="playroom_roku", original_device_class="receiver"
        ),
        registry.async_get_or_create("media_player", "roku", "box4", suggested_object_id="playroom_roku_unsaid"),
    ]
    admin = Context(user_id=hass_admin_user.id)
    for box in boxes:
        for state in ("standby", "off"):
            hass.states.async_set(box.entity_id, state)
            assert is_puck(hass, {}, box.entity_id), box.entity_id
            assert tv_on(hass, {"play_areas": [_signal(box.entity_id)]}, XBOX) is None, box.entity_id
        with pytest.raises(ServiceValidationError, match="on one of the TV's inputs"):
            await hass.services.async_call(
                DOMAIN, "set_play_area", {"xbox": XBOX, "tv": box.entity_id}, blocking=True, context=admin
            )
    # A Roku TV is the set itself: standby is the TV off
    roku_tv = registry.async_get_or_create(
        "media_player", "roku", "tv1", suggested_object_id="playroom_roku_tv", original_device_class="tv"
    )
    hass.states.async_set(roku_tv.entity_id, "standby")
    assert not is_puck(hass, {}, roku_tv.entity_id)
    assert tv_on(hass, {"play_areas": [_signal(roku_tv.entity_id)]}, XBOX) is False

    # Straight in the options (an import, a hand edit): an Apple TV asleep all evening turns nothing off
    await _options(hass, play_areas=[_signal(boxes[0].entity_id)])
    hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
    hass.states.async_set(boxes[0].entity_id, "standby")
    calls = async_mock_service(hass, "media_player", "turn_off")
    await _looks(_hub(hass).household.xbox_off, dt_util.utcnow(), 60)
    assert calls == []


async def test_a_console_is_idle_only_when_that_is_known(hass: HomeAssistant) -> None:
    options = {"play_areas": [_signal()]}
    # No console, or a console with no state
    assert console_idle(hass, options, None) is False and console_idle(hass, options, XBOX) is False
    hass.states.async_set(XBOX, "on")
    # The TV's signal not there yet: counted as before
    assert console_idle(hass, options, XBOX) is False
    hass.states.async_set(TV_PLUG, "90")
    assert console_idle(hass, options, XBOX) is False
    hass.states.async_set(TV_PLUG, "2")
    assert console_idle(hass, options, XBOX) is True
    hass.states.async_set(TV_PLUG, "unavailable")
    assert console_idle(hass, options, XBOX) is False
    # Paused is the console's own word, with or without a TV signal
    hass.states.async_set(XBOX, "paused")
    assert console_idle(hass, {}, XBOX) is True


async def test_the_tv_signal_s_shape() -> None:
    assert PLAY_AREAS_SCHEMA([_signal(), {"xbox": "media_player.attic_xbox", "tv": TV_ON}])
    for bad in (
        {"xbox": XBOX, "tv": TV_PLUG},  # a power sensor needs its watts
        {"xbox": XBOX, "tv": TV_ON, "above": 5},  # and only a power sensor takes them
        {"xbox": XBOX, "tv": XBOX},  # the console itself says nothing about the TV
        {"xbox": "sensor.xbox", "tv": TV_ON},
        {"xbox": XBOX, "tv": "light.playroom"},
        {"xbox": XBOX},
        {"xbox": XBOX, "tv": TV_ON, "area_id": "attic"},
    ):
        with pytest.raises(vol.Invalid):
            PLAY_AREAS_SCHEMA([bad])
    # One signal for each Xbox
    with pytest.raises(vol.Invalid):
        PLAY_AREAS_SCHEMA([_signal(), _signal(TV_ON)])
    # A stored entry that doesn't fit is left out, never in the way
    assert play_areas({"play_areas": [{"xbox": XBOX, "tv": TV_PLUG}, _signal(TV_ON)]}) == [_signal(TV_ON)]


async def test_the_service_sets_an_xbox_s_tv_and_refuses_a_puck(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    admin = Context(user_id=hass_admin_user.id)
    er.async_get(hass).async_get_or_create("media_player", "androidtv_remote", "p1", suggested_object_id="playroom_google_tv")
    with pytest.raises(ServiceValidationError, match="Google TV"):
        await hass.services.async_call(DOMAIN, "set_play_area", {"xbox": XBOX, "tv": PUCK}, blocking=True, context=admin)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "set_play_area", {"xbox": XBOX, "tv": TV_ON, "source": "abc"}, blocking=True, context=admin
        )
    answer = await hass.services.async_call(
        DOMAIN, "set_play_area", {"xbox": XBOX, "tv": TV_PLUG, "above": 20}, blocking=True, context=admin,
        return_response=True,
    )
    assert answer == {"play_areas": [{"xbox": XBOX, "tv": TV_PLUG, "above": 20.0}]}
    await hass.async_block_till_done()
    # Set again: replaced, not added
    await hass.services.async_call(DOMAIN, "set_play_area", {"xbox": XBOX, "tv": TV_ON}, blocking=True, context=admin)
    await hass.async_block_till_done()
    assert _hub(hass).entry.options["play_areas"] == [{"xbox": XBOX, "tv": TV_ON}]
    await hass.services.async_call(DOMAIN, "set_play_area", {"xbox": XBOX, "remove": True}, blocking=True, context=admin)
    await hass.async_block_till_done()
    assert _hub(hass).entry.options["play_areas"] == []


# Only real play is timed


async def _xbox_source(hass: HomeAssistant, *signals: dict) -> None:
    """Sam's Xbox now playing as a live source in Games, played on XBOX, with [signals] as the play areas."""
    hass.states.async_set(XBOX_SENSOR, "")
    await _option(
        hass, "add_source", {"entity_id": XBOX_SENSOR, "person": "person.sam", "live": True, "group": "games"}
    )
    source_id = next(s["id"] for s in _hub(hass).entry.options["sources"] if s["entity_id"] == XBOX_SENSOR)
    await _options(hass, play_areas=[{"source": source_id, "console": XBOX}, *signals])


def _games(hass: HomeAssistant) -> int:
    return int(float(hass.states.get(GAMES).state))


def _playing(hass: HomeAssistant) -> dict:
    return next(p for p in hass.states.get("sensor.hearth_sam_playing").attributes["playing"] if p["title"] == "Minecraft")


async def test_a_game_isn_t_timed_while_its_tv_is_off_or_its_console_says_paused(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft"})
    hass.states.async_set(TV_PLUG, "85", {"unit_of_measurement": "W"})
    await _xbox_source(hass, _signal())
    before = _games(hass)  # the TV's own games
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 10

    # The TV set switched off, the console left on with the game running: not played, not timed
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 8)
    assert _games(hass) == before + 10
    assert _playing(hass)["active"] is False

    # The TV's signal gone (its plug offline): nothing is known, so it's timed as before, never free
    hass.states.async_set(TV_PLUG, "unavailable")
    await _minutes_pass(hass, freezer, 11)
    assert _games(hass) == before + 20
    assert _playing(hass)["active"] is None

    # The console says paused (a video app): not timed, whatever the TV says
    hass.states.async_set(TV_PLUG, "85", {"unit_of_measurement": "W"})
    hass.states.async_set(XBOX, "paused", {"media_title": "Minecraft"})
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 20
    assert _playing(hass)["active"] is False

    # Played again
    hass.states.async_set(XBOX, "playing", {"media_title": "Minecraft"})
    await _minutes_pass(hass, freezer, 6)
    assert _games(hass) == before + 25


async def test_a_game_is_timed_as_before_with_no_tv_signal_or_a_puck_s(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    er.async_get(hass).async_get_or_create("media_player", "androidtv_remote", "p1", suggested_object_id="playroom_google_tv")
    # The Google TV on another input of the same set: off, while the set shows the Xbox
    hass.states.async_set(PUCK, "off")
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft"})
    # A puck written straight into the options (the service refuses one)
    await _xbox_source(hass, _signal(PUCK))
    before = _games(hass)
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 10

    # A TV in the room that is off, but not set as this Xbox's: says nothing
    hass.states.async_set(TV_SET, "off")
    await _minutes_pass(hass, freezer, 5)
    assert _games(hass) == before + 15


@pytest.mark.parametrize("turn_off", ["cannot", "fails"])
async def test_a_console_that_stays_on_with_its_tv_off_is_timed_again_after_the_two_tries(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, turn_off: str
) -> None:
    """A console Hearth can't turn off, or whose turn off keeps failing, is still on with a game running (remote
    play, a headset): not timed for UNTIMED_FOR at most, never for the rest of the day."""
    assert UNTIMED_FOR == timedelta(minutes=11)
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    tries = []

    async def refuse(call) -> None:
        tries.append(call)
        raise RuntimeError("the console didn't answer")

    hass.services.async_register("media_player", "turn_off", refuse)
    features = CAN_TURN_OFF if turn_off == "fails" else {"supported_features": 1}
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft", **features})
    hass.states.async_set(TV_PLUG, "85", {"unit_of_measurement": "W"})
    await _xbox_source(hass, _signal())
    before = _games(hass)
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 10

    # The TV off and the console still on an hour later: the first 11 minutes aren't timed, the rest is
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 10 and _playing(hass)["active"] is False
    await _minutes_pass(hass, freezer, 50)
    assert before + 10 + 47 <= _games(hass) <= before + 10 + 50
    # Timed, and nobody can say it's played: not "paused" any more
    assert _playing(hass)["active"] is None
    assert len(tries) >= 2 if turn_off == "fails" else tries == []

    # The TV on for a moment and off again buys no new 11 minutes
    counted = _games(hass)
    for _ in range(3):
        hass.states.async_set(TV_PLUG, "85", {"unit_of_measurement": "W"})
        await _minutes_pass(hass, freezer, 2)
        hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
        await _minutes_pass(hass, freezer, 8)
    assert _games(hass) >= counted + 27

    # The TV's signal gone and back off: none either
    counted = _games(hass)
    hass.states.async_set(TV_PLUG, "unavailable")
    await _minutes_pass(hass, freezer, 3)
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 8)
    assert _games(hass) >= counted + 10

    # Really off, and switched on again later with its TV still off: a console left on is again not timed, at first
    hass.states.async_set(XBOX, "off", features)
    hass.states.async_set(XBOX_SENSOR, "")
    await _minutes_pass(hass, freezer, 3)
    counted = _games(hass)
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft", **features})
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 8)
    assert _games(hass) == counted
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) >= counted + 5


async def test_the_tv_on_for_a_good_while_starts_the_untimed_minutes_anew(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft"})
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _xbox_source(hass, _signal())
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 30)
    # Played on the TV again for as long as the untimed minutes last, then left on once more
    hass.states.async_set(TV_PLUG, "85", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 12)
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 1)
    counted = _games(hass)
    await _minutes_pass(hass, freezer, 8)
    assert _games(hass) == counted and _playing(hass)["active"] is False


async def test_a_reload_gives_no_new_untimed_minutes(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """Any setting saved reloads Hearth: the console's TV has been off just as long."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft"})
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    await _xbox_source(hass, _signal())
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 15)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 2)
    counted = _games(hass)
    await _minutes_pass(hass, freezer, 8)
    assert _games(hass) >= counted + 7


async def test_a_set_console_that_names_no_title_isn_t_taken_as_where_the_game_is_played(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    """The source's set console is on at its dashboard (no title) with its TV off, and the same game is played on a
    PC or the cloud: nothing says it's this console's game, so its TV says nothing about it."""
    options = {"play_areas": [_signal()]}
    hass.states.async_set(TV_PLUG, "0.6", {"unit_of_measurement": "W"})
    hass.states.async_set(XBOX, "on")
    assert console_idle(hass, options, XBOX, "Minecraft") is False
    hass.states.async_set(XBOX, "on", {"media_title": "Forza"})
    assert console_idle(hass, options, XBOX, "Minecraft") is False
    hass.states.async_set(XBOX, "on", {"media_title": "Minecraft"})
    assert console_idle(hass, options, XBOX, "Minecraft") is True
    # Its own word needs no title
    hass.states.async_set(XBOX, "paused")
    assert console_idle(hass, options, XBOX, "Minecraft") is True

    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(XBOX, "on")
    await _xbox_source(hass, _signal())
    before = _games(hass)
    hass.states.async_set(XBOX_SENSOR, "Minecraft")
    await hass.async_block_till_done()
    await _minutes_pass(hass, freezer, 10)
    assert _games(hass) == before + 10
    assert _playing(hass)["active"] is None


# TV off means Xbox off


async def _set_up_xbox(hass: HomeAssistant, hass_client_no_auth, *signals: dict):
    await _household_with_sam(hass, hass_client_no_auth)
    await _options(hass, play_areas=list(signals))
    hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
    return _hub(hass).household.xbox_off, async_mock_service(hass, "media_player", "turn_off")


async def _looks(watch, start, minutes: int) -> None:
    """A look a minute for [minutes], the first at [start]."""
    for n in range(minutes):
        await watch.async_tick(start + timedelta(minutes=n))


async def test_an_xbox_left_on_is_turned_off_once_its_tv_was_off_5_minutes(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    watch, calls = await _set_up_xbox(hass, hass_client_no_auth, _signal(TV_ON))
    hass.states.async_set(TV_ON, "off")
    logbook = async_capture_events(hass, "logbook_entry")
    told = async_capture_events(hass, EVENT_XBOX_TURNED_OFF)
    now = dt_util.utcnow()
    assert OFF_AFTER == timedelta(minutes=5)

    # Looks at 0..4 minutes: not yet
    await _looks(watch, now, 5)
    assert calls == []
    assert await watch.async_tick(now + timedelta(minutes=5)) == [XBOX]
    await hass.async_block_till_done()
    assert [(c.domain, c.service, c.data) for c in calls] == [("media_player", "turn_off", {"entity_id": XBOX})]
    # The adults can see why: the logbook, an event, and the action log's call
    assert [e.data["entity_id"] for e in logbook] == [XBOX] and "its TV had been off for 5 minutes" in logbook[0].data["message"]
    assert told[0].data == {"entity_id": XBOX, "tv": TV_ON, "minutes": 5}
    [record] = [r for r in _hub(hass).household.activity.records if r.get("service") == "media_player.turn_off"]
    assert record["why"] == "tv_off" and record["target"] == [XBOX] and record["result"] == "ok"

    # Still on (the call didn't take): tried again only after another whole wait
    await _looks(watch, now + timedelta(minutes=6), 4)
    assert len(calls) == 1
    await watch.async_tick(now + timedelta(minutes=10))
    assert len(calls) == 2

    # Off now: left alone
    hass.states.async_set(XBOX, "off", CAN_TURN_OFF)
    await _looks(watch, now + timedelta(minutes=11), 30)
    assert len(calls) == 2


async def test_through_the_minute_loop(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer) -> None:
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    _, calls = await _set_up_xbox(hass, hass_client_no_auth, _signal())
    hass.states.async_set(TV_PLUG, "0.5", {"unit_of_measurement": "W"})
    await _minutes_pass(hass, freezer, 5)
    assert calls == []
    await _minutes_pass(hass, freezer, 2)
    assert len(calls) == 1 and calls[0].data == {"entity_id": XBOX}


async def test_an_xbox_with_no_tv_set_for_it_is_never_turned_off(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    # Another Xbox has a signal; this one has a TV in its room that is off, and a puck that is off
    watch, calls = await _set_up_xbox(hass, hass_client_no_auth, {"xbox": "media_player.attic_xbox", "tv": TV_ON})
    hass.states.async_set(TV_ON, "off")
    hass.states.async_set(TV_SET, "off")
    hass.states.async_set(PUCK, "off")
    await _looks(watch, dt_util.utcnow(), 60)
    assert calls == [] and watch.since == {}


async def test_a_puck_as_the_tv_never_turns_the_xbox_off(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    er.async_get(hass).async_get_or_create("media_player", "androidtv_remote", "p1", suggested_object_id="playroom_google_tv")
    # Straight in the options (an import, a hand edit): the service refuses it
    await _options(hass, play_areas=[_signal(PUCK)])
    hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
    hass.states.async_set(PUCK, "off")
    calls = async_mock_service(hass, "media_player", "turn_off")
    await _looks(_hub(hass).household.xbox_off, dt_util.utcnow(), 60)
    assert calls == []


async def test_the_wait_starts_again_whenever_the_tv_isn_t_known_off_or_the_xbox_isn_t_on(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    watch, calls = await _set_up_xbox(hass, hass_client_no_auth, _signal(TV_ON))
    now = dt_util.utcnow()
    minute = 0

    async def look(times: int) -> None:
        nonlocal minute
        for _ in range(times):
            await watch.async_tick(now + timedelta(minutes=minute))
            minute += 1

    # The signal unknown, unavailable or on: nothing, however long
    for state in ("unknown", "unavailable", "on"):
        hass.states.async_set(TV_ON, state)
        await look(20)
        assert calls == [] and watch.since == {}, state

    # Off for 4 minutes, then one look with the signal gone, on again or the console unavailable: from the start
    for blip in ("unavailable", "on", "xbox"):
        hass.states.async_set(TV_ON, "off")
        await look(5)
        if blip == "xbox":
            hass.states.async_set(XBOX, "unavailable")
        else:
            hass.states.async_set(TV_ON, blip)
        await look(1)
        hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
        hass.states.async_set(TV_ON, "off")
        await look(5)
        assert calls == [], blip
        # Reset for the next
        hass.states.async_set(TV_ON, "on")
        await look(1)

    # The TV off all evening and the Xbox off; switched on (its TV's signal may lag): the whole wait from then
    hass.states.async_set(TV_ON, "off")
    hass.states.async_set(XBOX, "off", CAN_TURN_OFF)
    await look(120)
    hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
    await look(5)
    assert calls == []
    hass.states.async_set(TV_ON, "on")
    await look(30)
    assert calls == []

    # A console that can't be turned off is left alone
    hass.states.async_set(TV_ON, "off")
    hass.states.async_set(XBOX, "on", {"supported_features": 1})
    await look(30)
    assert calls == []


async def test_a_failed_turn_off_is_tried_again_and_tells_nothing(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    await _household_with_sam(hass, hass_client_no_auth)
    await _options(hass, play_areas=[_signal(TV_ON)])
    hass.states.async_set(XBOX, "on", CAN_TURN_OFF)
    hass.states.async_set(TV_ON, "off")
    tries = []

    async def refuse(call) -> None:
        tries.append(call)
        raise RuntimeError("the console didn't answer")

    hass.services.async_register("media_player", "turn_off", refuse)
    logbook = async_capture_events(hass, "logbook_entry")
    watch = _hub(hass).household.xbox_off
    now = dt_util.utcnow()
    await _looks(watch, now, 6)
    assert len(tries) == 1 and logbook == []
    await _looks(watch, now + timedelta(minutes=6), 4)
    assert len(tries) == 1
    await watch.async_tick(now + timedelta(minutes=10))
    assert len(tries) == 2 and logbook == []
