"""hearth.tv_duck / hearth.tv_duck_end: mute a TV for a few seconds while a voice assistant listens, for Mantel.

Mute only, through the TV's media player in Home Assistant (options' media_players, a Hearth TV device id -> its
media_player): Hearth's own channel to a TV is the TV's status post, minutes apart, too slow for a wake word.
- A TV is ducked only when its player is on, can mute, and says it isn't muted. Hearth then asks for mute (HA's
  volume_mute sets a state, it doesn't toggle) and remembers that it did.
- When the time is up, on tv_duck_end, or when Hearth unloads, Hearth unmutes only the TVs it muted, and only when
  they're still muted: someone who unmuted meanwhile is left alone, as is a TV that was already muted.
- A second duck of a TV that Hearth ducked extends it (to the later end); nothing is pressed twice.
- No pause and no lowering: these players can't say playing from paused, and have no volume level to put back.
Callers: no user (Mantel's system calls) or administrators. The key presses run in the background: the call answers
at once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_OFF, STATE_STANDBY, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .activity import call_service
from .const import CONF_KIND, CONF_MEDIA_PLAYERS, DOMAIN, KIND_TV

_LOGGER = logging.getLogger(__name__)

SERVICE_TV_DUCK = "tv_duck"
SERVICE_TV_DUCK_END = "tv_duck_end"

MUTE = "mute"
DEFAULT_SECONDS = 8
MAX_SECONDS = 30
NOT_ON = (STATE_OFF, STATE_STANDBY, STATE_UNAVAILABLE, STATE_UNKNOWN)

DUCK_SCHEMA = vol.Schema(
    {
        vol.Optional("area"): vol.All(cv.string, vol.Length(min=1, max=100)),
        vol.Optional("tv"): vol.All(cv.string, vol.Length(min=1, max=255)),
        vol.Optional("seconds", default=DEFAULT_SECONDS): vol.All(vol.Coerce(float), vol.Range(min=1, max=MAX_SECONDS)),
        vol.Optional("how", default=MUTE): vol.In((MUTE,)),
    }
)
END_SCHEMA = vol.Schema(
    {
        vol.Optional("area"): vol.All(cv.string, vol.Length(min=1, max=100)),
        vol.Optional("tv"): vol.All(cv.string, vol.Length(min=1, max=255)),
    }
)


@dataclass
class _Duck:
    until: datetime
    unsub: CALLBACK_TYPE


def _ducks(hass: HomeAssistant) -> dict[str, _Duck]:
    return hass.data.setdefault(f"{DOMAIN}_tv_ducks", {})


def _options(hass: HomeAssistant) -> tuple[Any, Any] | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        return None
    return entries[0], entries[0].runtime_data


def tv_players(hass: HomeAssistant) -> dict[str, str]:
    """{media_player: Hearth TV device id} for the TVs with a media player in the options."""
    loaded = _options(hass)
    if loaded is None:
        return {}
    entry, hub = loaded
    players = entry.options.get(CONF_MEDIA_PLAYERS, {})
    return {
        entity: device_id
        for device_id, entity in players.items()
        if isinstance(entity, str) and (hub.devices.get(device_id) or {}).get(CONF_KIND) == KIND_TV
    }


def _area_of(hass: HomeAssistant, entity_id: str) -> str | None:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None:
        return None
    if entry.area_id:
        return entry.area_id
    device = dr.async_get(hass).async_get(entry.device_id) if entry.device_id else None
    return device.area_id if device else None


def _area_id(hass: HomeAssistant, given: str) -> str | None:
    areas = ar.async_get(hass)
    if areas.async_get_area(given) is not None:
        return given
    found = areas.async_get_area_by_name(given)
    return found.id if found else None


def targets(hass: HomeAssistant, data: dict[str, Any], *, ducked_only: bool = False) -> list[str]:
    """The media players [data] names: by `tv` (device id, media player or the TV's name), by `area`, or all."""
    players = tv_players(hass)
    pool = list(_ducks(hass)) if ducked_only else list(players)
    if "tv" in data:
        given = data["tv"]
        loaded = _options(hass)
        names = {}
        if loaded is not None:
            hub = loaded[1]
            names = {e: str((hub.devices.get(d) or {}).get("name") or "").casefold() for e, d in players.items()}
        found = [e for e, d in players.items() if given in (e, d) or given.casefold() == names.get(e)]
        if not found and given in pool:
            found = [given]
        if not found and not ducked_only:
            raise ServiceValidationError(f"not_found: no Hearth TV {given} with a media player")
        return [e for e in found if e in pool] if ducked_only else found
    if "area" in data:
        area = _area_id(hass, data["area"])
        if area is None:
            if ducked_only:
                return []
            raise ServiceValidationError(f"not_found: no area {data['area']}")
        return [e for e in pool if _area_of(hass, e) == area]
    if not ducked_only:
        raise ServiceValidationError("Give an area or a tv")
    return pool


def _why_not(hass: HomeAssistant, entity_id: str) -> str | None:
    state = hass.states.get(entity_id)
    if state is None:
        return "no_player"
    if state.state in NOT_ON:
        return "off"
    if not int(state.attributes.get(ATTR_SUPPORTED_FEATURES) or 0) & MediaPlayerEntityFeature.VOLUME_MUTE:
        return "unsupported"
    muted = state.attributes.get("is_volume_muted")
    if muted is True:
        return "already_muted"
    if muted is not False:
        return "mute_unknown"
    return None


def _mute(hass: HomeAssistant, entity_id: str, muted: bool) -> None:
    async def run() -> None:
        try:
            await call_service(
                hass, "media_player", "volume_mute", {"entity_id": entity_id, "is_volume_muted": muted}, blocking=True,
                why="tv_duck",
            )
        except Exception as err:  # noqa: BLE001 - a TV that doesn't answer only stays as it was
            _LOGGER.warning("Couldn't %s %s: %s", "mute" if muted else "unmute", entity_id, err)

    hass.async_create_background_task(run(), f"hearth tv duck {entity_id}")


@callback
def end(hass: HomeAssistant, entity_id: str) -> bool:
    """Ends Hearth's duck of [entity_id]: unmutes it when it's still muted. Whether there was one."""
    duck = _ducks(hass).pop(entity_id, None)
    if duck is None:
        return False
    duck.unsub()
    state = hass.states.get(entity_id)
    if state is not None and state.attributes.get("is_volume_muted") is True:
        _mute(hass, entity_id, False)
    return True


@callback
def end_all(hass: HomeAssistant) -> None:
    for entity_id in list(_ducks(hass)):
        end(hass, entity_id)


def duck(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    ducks = _ducks(hass)
    until = dt_util.utcnow() + timedelta(seconds=data["seconds"])
    done: list[str] = []
    skipped: list[dict[str, str]] = []
    for entity_id in targets(hass, data):
        if (held := ducks.get(entity_id)) is not None:
            # Ours already: only ever later
            if until > held.until:
                held.unsub()
                held.until = until
                held.unsub = async_track_point_in_utc_time(hass, _ender(hass, entity_id), until)
            done.append(entity_id)
            continue
        if (why := _why_not(hass, entity_id)) is not None:
            skipped.append({"tv": entity_id, "why": why})
            continue
        ducks[entity_id] = _Duck(until, async_track_point_in_utc_time(hass, _ender(hass, entity_id), until))
        _mute(hass, entity_id, True)
        done.append(entity_id)
    return {"ducked": done, "skipped": skipped, "until": until.isoformat() if done else None}


def _ender(hass: HomeAssistant, entity_id: str):
    @callback
    def at(_now: datetime) -> None:
        held = _ducks(hass).get(entity_id)
        if held is not None:
            held.unsub = lambda: None
            end(hass, entity_id)

    return at


async def _check(hass: HomeAssistant, call: ServiceCall) -> None:
    if (user_id := call.context.user_id) is not None:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_active or not user.is_admin:
            raise Unauthorized(context=call.context, user_id=user_id)


def async_register_services(hass: HomeAssistant) -> None:
    async def tv_duck(call: ServiceCall) -> ServiceResponse:
        await _check(hass, call)
        return duck(hass, dict(call.data))

    async def tv_duck_end(call: ServiceCall) -> ServiceResponse:
        await _check(hass, call)
        ended = [e for e in targets(hass, dict(call.data), ducked_only=True) if end(hass, e)]
        return {"ended": ended}

    hass.services.async_register(
        DOMAIN, SERVICE_TV_DUCK, tv_duck, schema=DUCK_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_TV_DUCK_END, tv_duck_end, schema=END_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
