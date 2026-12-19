"""hearth.tv_duck / tv_duck_end (tv_duck.py): a TV paused or muted for a few seconds while a voice assistant listens.
Muted: only a TV that's on and not muted; unmuted when the time is up, on tv_duck_end or on unload, and only when it's
still muted and nobody asked to mute it meanwhile; a second duck extends; who may call it. Paused: only a TV that
declared voice_pause and says it's playing; through its document and its long poll; muted instead when it can't."""

import asyncio
from datetime import timedelta

import pytest

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from helpers.init import STATUS, TV_ID, _pair, _post, _set_up
from test_now_playing import _options

FEATURES = MediaPlayerEntityFeature.VOLUME_MUTE | MediaPlayerEntityFeature.PAUSE


async def _tv(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, area: str = "Den") -> str:
    await _set_up(hass)
    await _pair(hass, await hass_client_no_auth())
    player = er.async_get(hass).async_get_or_create("media_player", "androidtv_remote", "tv1", suggested_object_id="den_tv")
    er.async_get(hass).async_update_entity(player.entity_id, area_id=ar.async_get(hass).async_get_or_create(area).id)
    await _options(hass, media_players={TV_ID: player.entity_id})
    return player.entity_id


def _set(hass: HomeAssistant, entity_id: str, state: str = "on", muted: bool | None = False) -> None:
    attrs = {"supported_features": FEATURES}
    if muted is not None:
        attrs["is_volume_muted"] = muted
    hass.states.async_set(entity_id, state, attrs)


async def _call(hass: HomeAssistant, service: str, user=None, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True, context=Context(user_id=user.id if user else None)
    )


def _sent(calls) -> list[tuple[str, bool]]:
    # Hearth's own calls name the player (a voice assistant's may name an area)
    return [(c.data["entity_id"], c.data["is_volume_muted"]) for c in calls if "entity_id" in c.data]


async def test_mutes_then_unmutes_when_the_time_is_up(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    answer = await _call(hass, "tv_duck", area="Den")
    await hass.async_block_till_done()
    assert answer["ducked"] == [player] and answer["skipped"] == [] and answer["until"]
    assert _sent(calls) == [(player, True)]
    _set(hass, player, muted=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True), (player, False)]
    # Nothing left to end
    assert (await _call(hass, "tv_duck_end", area="Den"))["ended"] == []


async def test_never_touches_what_it_didn_t_change(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    for state, muted, why in (("off", None, "off"), ("unavailable", None, "off"), ("on", True, "already_muted"),
                              ("on", None, "mute_unknown")):
        _set(hass, player, state, muted)
        answer = await _call(hass, "tv_duck", tv=TV_ID)
        assert answer == {"ducked": [], "skipped": [{"tv": player, "why": why}], "until": None, "how": {}}
    hass.states.async_set(player, "on", {"supported_features": MediaPlayerEntityFeature.PAUSE, "is_volume_muted": False})
    assert (await _call(hass, "tv_duck", tv=player))["skipped"] == [{"tv": player, "why": "unsupported"}]
    await hass.async_block_till_done()
    assert calls == []

    # Someone unmuted it during the duck: left alone at the end
    _set(hass, player)
    await _call(hass, "tv_duck", tv="Kitchen")
    _set(hass, player, muted=False)
    assert (await _call(hass, "tv_duck_end", tv=player))["ended"] == [player]
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True)]


async def test_a_second_duck_extends_and_end_unmutes_at_once(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    await _call(hass, "tv_duck", area="Den", seconds=5)
    _set(hass, player, muted=True)
    # Ours, so still ducked although it's muted now: extended, not pressed again
    again = await _call(hass, "tv_duck", area="Den", seconds=20)
    assert again["ducked"] == [player]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True)]
    assert (await _call(hass, "tv_duck_end"))["ended"] == [player]
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True), (player, False)]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=25))
    await hass.async_block_till_done()
    assert len(calls) == 2


async def test_unload_gives_the_sound_back(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    await _call(hass, "tv_duck", area="Den", seconds=30)
    _set(hass, player, muted=True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True), (player, False)]


async def test_areas_names_and_callers(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user, hass_read_only_user
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    ar.async_get(hass).async_get_or_create("Kitchen")
    assert (await _call(hass, "tv_duck", area="Kitchen"))["ducked"] == []
    with pytest.raises(ServiceValidationError, match="not_found"):
        await _call(hass, "tv_duck", area="Nowhere")
    with pytest.raises(ServiceValidationError, match="not_found"):
        await _call(hass, "tv_duck", tv="media_player.other")
    with pytest.raises(ServiceValidationError, match="Give an area or a tv"):
        await _call(hass, "tv_duck")
    with pytest.raises(Unauthorized):
        await _call(hass, "tv_duck", hass_read_only_user, area="Den")
    assert (await _call(hass, "tv_duck", hass_admin_user, area="Den"))["ducked"] == [player]


async def _paired(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, *, player: bool = True):
    """A paired TV that declared voice_pause and is playing: (client, secret, its key for tv_duck)."""
    await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    key = TV_ID
    if player:
        entry = er.async_get(hass).async_get_or_create("media_player", "androidtv_remote", "tv1", suggested_object_id="den_tv")
        er.async_get(hass).async_update_entity(entry.entity_id, area_id=ar.async_get(hass).async_get_or_create("Den").id)
        await _options(hass, media_players={TV_ID: entry.entity_id})
        key = entry.entity_id
        _set(hass, key)
    await _status(client, secret)
    return client, secret, key


async def _status(client, secret: str, **extra) -> dict:
    body = {**STATUS, "caps": ["events", "notices", "voice_pause"], **extra}
    response = await _post(client, secret, body=body)
    assert response.status == 200
    return (await response.json())["state"]


def _document(hass: HomeAssistant) -> dict:
    hub = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    return hub.household.document_for(TV_ID)


async def test_pauses_a_tv_that_says_it_can_then_lets_it_play(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret, player = await _paired(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    answer = await _call(hass, "tv_duck", area="Den")
    assert answer["ducked"] == [player] and answer["how"] == {player: "pause"}
    held = _document(hass)["voice_pause"]
    assert held["hold"] is True and len(held["id"]) == 16 and held["until"] > dt_util.utcnow().timestamp() * 1000
    # The status answer carries it too
    assert (await _status(client, secret))["voice_pause"] == held
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9))
    await hass.async_block_till_done()
    assert _document(hass)["voice_pause"] == {"id": held["id"], "hold": False, "resume": True}
    # Gone once the TV has had time to hear it
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=9 + 121))
    await hass.async_block_till_done()
    assert "voice_pause" not in _document(hass)
    assert calls == []


async def test_a_tv_without_the_cap_or_not_playing_is_muted(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret, player = await _paired(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    for extra, why in (
        ({"state": "paused"}, "not_playing"),
        ({"media_can_pause": False}, "cannot_pause"),
        ({"caps": ["events"]}, "no_voice_pause"),
    ):
        await _status(client, secret, **extra)
        assert (await _call(hass, "tv_duck", tv=TV_ID, how="pause")) == {
            "ducked": [], "skipped": [{"tv": player, "why": why}], "until": None, "how": {}
        }
        answer = await _call(hass, "tv_duck", tv=TV_ID)
        assert answer["how"] == {player: "mute"}
        assert "voice_pause" not in _document(hass)
        await _call(hass, "tv_duck_end", tv=TV_ID)
    await hass.async_block_till_done()
    assert [m for _, m in _sent(calls)] == [True, True, True]
    # how: mute never pauses
    await _status(client, secret)
    assert (await _call(hass, "tv_duck", tv=TV_ID, how="mute"))["how"] == {player: "mute"}


async def test_a_tv_that_couldn_t_pause_is_muted_instead(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret, player = await _paired(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    await _call(hass, "tv_duck", area="Den")
    pause_id = _document(hass)["voice_pause"]["id"]
    # Another id changes nothing
    await _status(client, secret, voice_pause={"id": "0" * 16, "result": "cannot_pause"})
    await hass.async_block_till_done()
    assert calls == []
    state = await _status(client, secret, voice_pause={"id": pause_id, "result": "cannot_pause"})
    await hass.async_block_till_done()
    assert "voice_pause" not in state
    assert _sent(calls) == [(player, True)]
    _set(hass, player, muted=True)
    assert (await _call(hass, "tv_duck_end", area="Den"))["ended"] == [player]
    await hass.async_block_till_done()
    assert _sent(calls) == [(player, True), (player, False)]
    assert "voice_pause" not in _document(hass)


async def test_a_mute_asked_during_the_duck_stays(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    await _call(hass, "tv_duck", area="Den")
    await hass.async_block_till_done()
    _set(hass, player, muted=True)
    # "Mute the TV", heard during the duck: by area, as a voice assistant may name it
    await hass.services.async_call(
        "media_player", "volume_mute", {"area_id": ar.async_get(hass).async_get_area_by_name("Den").id,
                                        "is_volume_muted": True}, blocking=True
    )
    assert (await _call(hass, "tv_duck_end", area="Den"))["ended"] == [player]
    await hass.async_block_till_done()
    assert _sent(calls)[-1] == (player, True) and (player, False) not in _sent(calls)


async def test_an_unmute_or_another_tv_s_mute_doesn_t_keep_it(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    player = await _tv(hass, hass_client_no_auth)
    calls = async_mock_service(hass, "media_player", "volume_mute")
    _set(hass, player)
    await _call(hass, "tv_duck", area="Den")
    await hass.async_block_till_done()
    _set(hass, player, muted=True)
    await hass.services.async_call(
        "media_player", "volume_mute", {"entity_id": "media_player.other", "is_volume_muted": True}, blocking=True
    )
    await hass.services.async_call(
        "media_player", "volume_mute", {"entity_id": player, "is_volume_muted": False}, blocking=True
    )
    _set(hass, player, muted=True)
    await _call(hass, "tv_duck_end", area="Den")
    await hass.async_block_till_done()
    assert _sent(calls)[-1] == (player, False)


async def test_a_pause_asked_during_the_duck_stays(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    _client, _secret, player = await _paired(hass, hass_client_no_auth)
    async_mock_service(hass, "media_player", "media_pause")
    await _call(hass, "tv_duck", area="Den")
    pause_id = _document(hass)["voice_pause"]["id"]
    await hass.services.async_call("media_player", "media_pause", {"entity_id": player}, blocking=True)
    await _call(hass, "tv_duck_end", tv=TV_ID)
    assert _document(hass)["voice_pause"] == {"id": pause_id, "hold": False, "resume": False}


async def test_a_tv_with_no_media_player_is_paused_not_muted(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret, key = await _paired(hass, hass_client_no_auth, player=False)
    assert key == TV_ID
    assert (await _call(hass, "tv_duck", tv="Kitchen"))["how"] == {TV_ID: "pause"}
    await _call(hass, "tv_duck_end", tv="Kitchen")
    await _status(client, secret, state="paused")
    assert (await _call(hass, "tv_duck", tv=TV_ID))["skipped"] == [{"tv": TV_ID, "why": "no_player"}]


async def test_the_tv_s_wait_hears_the_pause_at_once(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret, _player = await _paired(hass, hass_client_no_auth)
    version = (await _status(client, secret))["version"]
    await hass.async_block_till_done()
    held = asyncio.ensure_future(
        client.get(f"/api/hearth/device/{TV_ID}/wait", params={"version": version, "timeout": "30"},
                   headers={"X-Hearth-Secret": secret})
    )
    await asyncio.sleep(0.1)
    assert not held.done()
    await _call(hass, "tv_duck", area="Den")
    # No debounce: answered without time moving on
    answer = await (await asyncio.wait_for(held, 5)).json()
    assert answer["changed"] is True and answer["voice_pause"] == _document(hass)["voice_pause"]
    await _call(hass, "tv_duck_end", area="Den")
