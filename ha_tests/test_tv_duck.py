"""hearth.tv_duck / tv_duck_end (tv_duck.py): a TV muted for a few seconds while a voice assistant listens. Only a TV
that's on and not muted; unmuted when the time is up, on tv_duck_end or on unload, and only when it's still muted;
a second duck extends; who may call it."""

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
from test_init import TV_ID, _pair, _set_up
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
    return [(c.data["entity_id"], c.data["is_volume_muted"]) for c in calls]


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
        assert answer == {"ducked": [], "skipped": [{"tv": player, "why": why}], "until": None}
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
