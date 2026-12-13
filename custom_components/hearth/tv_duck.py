"""hearth.tv_duck / hearth.tv_duck_end: pause or mute a TV for a few seconds while a voice assistant listens, for Mantel.

`how`: "auto" (the default) pauses when it can and mutes when it can't; "pause" and "mute" do only that.

Pause, through Hearth TV itself (cap voice_pause, docs/contracts/hearth-tv.md, Pause for voice): the TV knows its
media sessions. A TV is paused only when it declared the cap, its last status says it's playing, and it didn't say its
front app can't pause (media_can_pause false: live TV). Hearth puts `voice_pause` {id, hold, until} in the TV's state
document and in its long poll's answer, and wakes that wait at once. The TV pauses, remembers that it did, and says
what it did in its next status (`voice_pause` {id, result}). At the end Hearth says hold false, with resume false when
someone asked for a pause or stop meanwhile; the TV plays again only what it paused, only while it's still paused, and
by itself at `until` when Home Assistant has gone quiet. A TV that says it couldn't pause is muted instead, when it
can be, for the rest of the duck.

Mute, through the TV's media player in Home Assistant (options' media_players, a Hearth TV device id -> its
media_player):
- A TV is muted only when its player is on, can mute, and says it isn't muted. Hearth then asks for mute (HA's
  volume_mute sets a state, it doesn't toggle) and remembers that it did.
- When the time is up, on tv_duck_end, or when Hearth unloads, Hearth unmutes only the TVs it muted, and only when
  they're still muted: someone who unmuted meanwhile is left alone, as is a TV that was already muted.
- Someone who asked to mute it meanwhile (a "mute the TV" during the duck: media_player.volume_mute on it, not
  Hearth's own call) keeps it muted: the end leaves it so. Likewise a media_pause or media_stop during a pause.
- No lowering: these players have no volume level to put back.

A second duck of a TV that Hearth ducked extends it (to the later end); nothing is pressed twice. A TV with no media
player in the options can still be paused. Callers: no user (Mantel's system calls) or administrators. The key presses
run in the background: the call answers at once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import secrets
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.const import (
    ATTR_SUPPORTED_FEATURES,
    EVENT_CALL_SERVICE,
    STATE_OFF,
    STATE_STANDBY,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    HassJob,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .activity import call_service
from .const import CAP_VOICE_PAUSE, CONF_KIND, CONF_MEDIA_PLAYERS, DOMAIN, KIND_TV

_LOGGER = logging.getLogger(__name__)

SERVICE_TV_DUCK = "tv_duck"
SERVICE_TV_DUCK_END = "tv_duck_end"

MUTE = "mute"
PAUSE = "pause"
AUTO = "auto"
DEFAULT_SECONDS = 8
MAX_SECONDS = 30
NOT_ON = (STATE_OFF, STATE_STANDBY, STATE_UNAVAILABLE, STATE_UNKNOWN)

DUCK_SCHEMA = vol.Schema(
    {
        vol.Optional("area"): vol.All(cv.string, vol.Length(min=1, max=100)),
        vol.Optional("tv"): vol.All(cv.string, vol.Length(min=1, max=255)),
        vol.Optional("seconds", default=DEFAULT_SECONDS): vol.All(vol.Coerce(float), vol.Range(min=1, max=MAX_SECONDS)),
        vol.Optional("how", default=AUTO): vol.In((AUTO, PAUSE, MUTE)),
    }
)
END_SCHEMA = vol.Schema(
    {
        vol.Optional("area"): vol.All(cv.string, vol.Length(min=1, max=100)),
        vol.Optional("tv"): vol.All(cv.string, vol.Length(min=1, max=255)),
    }
)


# How long an ended pause stays in the TV's document (hold false), so a TV that was between waits still hears it
ENDED_KEEP = 120
# What a TV may say it did with a pause for voice (its status, voice_pause.result); anything else is "failed"
VOICE_RESULTS = ("paused", "not_playing", "cannot_pause", "resumed", "left_paused", "failed")
# Results after which the duck mutes instead, when it can
NOT_PAUSED = ("not_playing", "cannot_pause", "failed")
# Someone else's call on a ducked TV's player that means "keep it so": a mute during a mute, a pause or stop during a
# pause
_KEEPERS = {MUTE: ("volume_mute",), PAUSE: ("media_pause", "media_stop")}
_WATCHED = {"volume_mute", "media_pause", "media_stop"}


@dataclass
class _Duck:
    until: datetime
    unsub: CALLBACK_TYPE
    # MUTE or PAUSE: what Hearth did
    how: str = MUTE
    # The Hearth TV (a pause goes to it); None for a player Hearth no longer knows
    device_id: str | None = None
    # The pause's id, as the TV's document carries it
    pause_id: str | None = None
    # Someone asked for what Hearth did (a mute, a pause) meanwhile: the end leaves the TV so
    keep: bool = False
    # Hearth's own calls, so the watch below doesn't take them for someone else's
    context: Context = field(default_factory=Context)


def _ducks(hass: HomeAssistant) -> dict[str, _Duck]:
    return hass.data.setdefault(f"{DOMAIN}_tv_ducks", {})


def _voice(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """{Hearth TV device id: its voice_pause document}: held pauses, and ended ones for ENDED_KEEP seconds."""
    return hass.data.setdefault(f"{DOMAIN}_tv_voice", {})


def voice_document(hass: HomeAssistant, device_id: str) -> dict[str, Any] | None:
    """The TV's voice_pause, for its state document and its long poll's answer; None when there is none."""
    held = _voice(hass).get(device_id)
    return dict(held) if held is not None else None


def _options(hass: HomeAssistant) -> tuple[Any, Any] | None:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        return None
    return entries[0], entries[0].runtime_data


def tv_players(hass: HomeAssistant) -> dict[str, str]:
    """{key: Hearth TV device id} for the household's TVs: the key is the TV's media player in the options, or the
    device id itself for a TV with none (it can be paused, not muted)."""
    loaded = _options(hass)
    if loaded is None:
        return {}
    entry, hub = loaded
    players = entry.options.get(CONF_MEDIA_PLAYERS, {})
    found: dict[str, str] = {}
    for device_id, device in hub.devices.items():
        if (device or {}).get(CONF_KIND) != KIND_TV:
            continue
        entity = players.get(device_id)
        found[entity if isinstance(entity, str) else device_id] = device_id
    return found


def _hearth_device(hass: HomeAssistant, device_id: str) -> dr.DeviceEntry | None:
    devices = dr.async_get(hass)
    by_identifier = getattr(devices, "async_get_device_by_identifier", None)
    loaded = _options(hass)
    if by_identifier is not None and loaded is not None:
        return by_identifier((DOMAIN, device_id), loaded[0].entry_id)
    return devices.async_get_device(identifiers={(DOMAIN, device_id)})


def _area_of(hass: HomeAssistant, entity_id: str) -> str | None:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None:
        # A TV with no media player: its Hearth device's area
        device = _hearth_device(hass, entity_id) if "." not in entity_id else None
        return device.area_id if device else None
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
            raise ServiceValidationError(f"not_found: no Hearth TV {given}")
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


def _why_not_pause(hass: HomeAssistant, device_id: str | None) -> str | None:
    loaded = _options(hass)
    if device_id is None or loaded is None:
        return "no_voice_pause"
    hub = loaded[1]
    if not hub.has_cap(device_id, CAP_VOICE_PAUSE):
        return "no_voice_pause"
    status = hub.state(device_id).status or {}
    if status.get("screen") == "off" or status.get("state") != "playing":
        return "not_playing"
    if status.get("media_can_pause") is False:
        return "cannot_pause"
    return None


def _tell_tv(hass: HomeAssistant, device_id: str | None, document: dict[str, Any] | None) -> None:
    """Puts the TV's voice_pause in its document (None takes it out) and wakes its long poll at once."""
    if device_id is None:
        return
    if document is None:
        _voice(hass).pop(device_id, None)
    else:
        _voice(hass)[device_id] = document
    loaded = _options(hass)
    if loaded is not None:
        loaded[1].waits.wake(device_id)


def _pause(hass: HomeAssistant, duck: _Duck) -> None:
    _tell_tv(
        hass, duck.device_id, {"id": duck.pause_id, "hold": True, "until": int(duck.until.timestamp() * 1000)}
    )


def _unpause(hass: HomeAssistant, duck: _Duck) -> None:
    device_id, pause_id = duck.device_id, duck.pause_id
    if device_id is None:
        return
    _tell_tv(hass, device_id, {"id": pause_id, "hold": False, "resume": not duck.keep})

    @callback
    def forget(_now: datetime) -> None:
        if (_voice(hass).get(device_id) or {}).get("id") == pause_id:
            _voice(hass).pop(device_id, None)

    async_call_later(hass, ENDED_KEEP, HassJob(forget, "hearth tv voice pause ended", cancel_on_shutdown=True))


def _mute(hass: HomeAssistant, entity_id: str, muted: bool, context: Context | None = None) -> None:
    async def run() -> None:
        try:
            await call_service(
                hass, "media_player", "volume_mute", {"entity_id": entity_id, "is_volume_muted": muted}, blocking=True,
                context=context, why="tv_duck",
            )
        except Exception as err:  # noqa: BLE001 - a TV that doesn't answer only stays as it was
            _LOGGER.warning("Couldn't %s %s: %s", "mute" if muted else "unmute", entity_id, err)

    hass.async_create_background_task(run(), f"hearth tv duck {entity_id}")


@callback
def end(hass: HomeAssistant, entity_id: str) -> bool:
    """Ends Hearth's duck of [entity_id]: tells the TV to play what it paused, or unmutes it when it's still muted,
    unless someone asked for that meanwhile. Whether there was one."""
    duck = _ducks(hass).pop(entity_id, None)
    if duck is None:
        return False
    duck.unsub()
    if duck.how == PAUSE:
        _unpause(hass, duck)
        return True
    state = hass.states.get(entity_id)
    if not duck.keep and state is not None and state.attributes.get("is_volume_muted") is True:
        _mute(hass, entity_id, False, duck.context)
    return True


@callback
def end_all(hass: HomeAssistant) -> None:
    for entity_id in list(_ducks(hass)):
        end(hass, entity_id)


def duck(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    ducks = _ducks(hass)
    how = data.get("how", AUTO)
    until = dt_util.utcnow() + timedelta(seconds=data["seconds"])
    players = tv_players(hass)
    done: list[str] = []
    hows: dict[str, str] = {}
    skipped: list[dict[str, str]] = []
    for entity_id in targets(hass, data):
        if (held := ducks.get(entity_id)) is not None:
            # Ours already: only ever later
            if until > held.until:
                held.unsub()
                held.until = until
                held.unsub = async_track_point_in_utc_time(hass, _ender(hass, entity_id), until)
                if held.how == PAUSE:
                    _pause(hass, held)
            done.append(entity_id)
            hows[entity_id] = held.how
            continue
        device_id = players.get(entity_id)
        why_pause = _why_not_pause(hass, device_id) if how != MUTE else None
        if how != MUTE and why_pause is None:
            held = _Duck(
                until,
                async_track_point_in_utc_time(hass, _ender(hass, entity_id), until),
                how=PAUSE,
                device_id=device_id,
                pause_id=secrets.token_hex(8),
            )
            ducks[entity_id] = held
            _pause(hass, held)
            done.append(entity_id)
            hows[entity_id] = PAUSE
            continue
        if how == PAUSE:
            skipped.append({"tv": entity_id, "why": why_pause or "no_voice_pause"})
            continue
        if (why := _why_not(hass, entity_id)) is not None:
            skipped.append({"tv": entity_id, "why": why})
            continue
        held = _Duck(
            until, async_track_point_in_utc_time(hass, _ender(hass, entity_id), until), device_id=device_id
        )
        ducks[entity_id] = held
        _mute(hass, entity_id, True, held.context)
        done.append(entity_id)
        hows[entity_id] = MUTE
    return {"ducked": done, "skipped": skipped, "until": until.isoformat() if done else None, "how": hows}


@callback
def on_report(hass: HomeAssistant, device_id: str, report: dict[str, Any] | None) -> None:
    """A TV's status said what it did with a pause for voice: one it couldn't pause is muted instead, when it can be,
    for the rest of the duck."""
    if not report or report.get("result") not in NOT_PAUSED:
        return
    for entity_id, held in _ducks(hass).items():
        if held.how != PAUSE or held.device_id != device_id or held.pause_id != report.get("id"):
            continue
        # The TV holds nothing: its document no longer asks it to
        _tell_tv(hass, device_id, None)
        held.how = MUTE
        held.pause_id = None
        if _why_not(hass, entity_id) is None:
            _mute(hass, entity_id, True, held.context)
        return


def _referenced(hass: HomeAssistant, data: dict[str, Any]) -> set[str]:
    """The entities a service call's data names, by entity, device, area, floor or label."""
    try:
        from homeassistant.helpers.target import TargetSelection, async_extract_referenced_entity_ids

        selected = async_extract_referenced_entity_ids(hass, TargetSelection(data))
        return set(selected.referenced) | set(selected.indirectly_referenced)
    except Exception:  # noqa: BLE001 - an older Home Assistant, or data it can't read: by entity id only
        given = data.get("entity_id")
        if isinstance(given, str):
            return {e.strip() for e in given.split(",")}
        return {e for e in given if isinstance(e, str)} if isinstance(given, list) else set()


@callback
def _on_call(hass: HomeAssistant, event: Event) -> None:
    """Someone else asked to mute a TV Hearth muted, or to pause or stop one it paused: the end leaves it so."""
    ducks = _ducks(hass)
    data = event.data.get("service_data") or {}
    service = event.data.get("service")
    if service == "volume_mute" and data.get("is_volume_muted") is not True:
        return
    named = _referenced(hass, data)
    for entity_id, held in ducks.items():
        if entity_id in named and service in _KEEPERS[held.how] and event.context.id != held.context.id:
            held.keep = True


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
    @callback
    def watched(event_data: dict[str, Any]) -> bool:
        return (
            event_data.get("domain") == "media_player"
            and event_data.get("service") in _WATCHED
            and bool(hass.data.get(f"{DOMAIN}_tv_ducks"))
        )

    @callback
    def heard(event: Event) -> None:
        _on_call(hass, event)

    hass.bus.async_listen(EVENT_CALL_SERVICE, heard, event_filter=watched)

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
