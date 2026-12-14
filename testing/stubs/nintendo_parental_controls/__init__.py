"""Nintendo Switch Parental Controls, a lab stub (Hearth's docs/testing.md): the entities and services Hearth uses from
the nintendo_parental_controls integration (the installed build, ha/core-dev-next-playing with pynintendoparental
2.7.1), backed by the fake household (testing/fakes/household/nintendo.py). Nintendo's quirks live in the fake; this
side shows its snapshot the way the integration does, works out the Playing sensors (minutes that grew in the last
10 minutes) and sends writes on.

Never install it on a real Home Assistant: it talks to the fake household only.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

DOMAIN = "nintendo_parental_controls"
PLATFORMS = [Platform.NUMBER, Platform.SWITCH, Platform.SELECT, Platform.SENSOR, Platform.TIME, Platform.BINARY_SENSOR]
SCAN_SECONDS = 60
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

# The fake's refusals by their text: (translation key, as the integration raises them)
KEYS = (
    ("Extra playing time is currently active", "extra_playing_time_active"),
    ("Daily restrictions can only be set", "requires_daily_restrictions"),
    ("bedtime", "bedtime_out_of_range"),
    ("No application with ID", "application_not_found"),
    ("not a Nintendo device", "invalid_device"),
)


class NintendoLibraryError(Exception):
    """As pynintendoparental's own errors: not a HomeAssistantError (the installed build lets them out)."""


class ExtraPlayingTimeActiveError(NintendoLibraryError):
    """The library's refusal of a play-timer setting while extra playing time runs."""


def _key(message: str) -> str | None:
    return next((key for text, key in KEYS if text.lower() in message.lower()), None)


class Client:
    def __init__(self, hass: HomeAssistant, base_url: str) -> None:
        self.hass = hass
        self.base_url = base_url.rstrip("/")

    async def snapshot(self) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        async with session.get(
            f"{self.base_url}/{DOMAIN}/snapshot",
            params={"tz": self.hass.config.time_zone},
            timeout=aiohttp.ClientTimeout(total=20),
        ) as response:
            if response.status != 200:
                raise NintendoLibraryError(f"Nintendo answered {response.status}")
            return await response.json()

    async def call(self, service: str, body: dict[str, Any]) -> Any:
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self.base_url}/{DOMAIN}/call/{service}",
                json={**body, "tz": self.hass.config.time_zone},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                answer = await response.json(content_type=None)
                if response.status == 400:
                    message, kind = str(answer.get("error")), answer.get("kind")
                    if kind == "raw":
                        if message.startswith("Extra playing time is active"):
                            raise ExtraPlayingTimeActiveError(message)
                        raise NintendoLibraryError(message)
                    error = ServiceValidationError if kind == "validation" else HomeAssistantError
                    key = _key(message)
                    raise error(message, translation_domain=DOMAIN if key else None, translation_key=key)
                if response.status != 200:
                    raise HomeAssistantError(f"Nintendo answered {response.status} to {service}")
                return answer.get("result")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Nintendo didn't answer {service}: {type(err).__name__}") from err


class Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: Client) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=int(entry.data.get("scan_seconds", SCAN_SECONDS))),
        )
        self.entry = entry
        self.client = client
        # Playing: {key: (last minutes, last increase)}; a key's first reading only sets the baseline
        self._growth: dict[str, tuple[int, datetime | None]] = {}

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.client.snapshot()
        except (NintendoLibraryError, aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(str(err) or type(err).__name__) from err
        now = dt_util.utcnow()
        for device_id, console in data.get("consoles", {}).items():
            self._grow(f"{device_id}", console.get("played"), now)
            for player in console.get("players", []):
                self._grow(f"{device_id}_{player['player_id']}", player.get("minutes"), now)
        return data

    def _grow(self, key: str, minutes: Any, now: datetime) -> None:
        if minutes is None:
            return
        minutes = int(minutes)
        last = self._growth.get(key)
        if last is None:
            self._growth[key] = (minutes, None)
        elif minutes > last[0]:
            self._growth[key] = (minutes, now)
        else:
            # The same, or a midnight drop (not growth)
            self._growth[key] = (minutes, last[1])

    def last_increase(self, key: str) -> datetime | None:
        return (self._growth.get(key) or (0, None))[1]

    def playing(self, key: str) -> bool:
        holdover = int(((self.data or {}).get("knobs") or {}).get("playing_holdover", 10))
        since = self.last_increase(key)
        return since is not None and dt_util.utcnow() - since < timedelta(minutes=holdover)

    def console(self, device_id: str) -> dict[str, Any] | None:
        return ((self.data or {}).get("consoles") or {}).get(device_id)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    client = Client(hass, entry.data["base_url"])
    coordinator = Coordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    devices = dr.async_get(hass)
    for device_id, console in coordinator.data["consoles"].items():
        devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            name=console["name"],
            manufacturer="Nintendo",
            model=console.get("model", "Switch"),
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _coordinator_of(hass: HomeAssistant, entry_id: str | None = None) -> Any:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if getattr(entry, "runtime_data", None) and (entry_id is None or entry.entry_id == entry_id):
            return entry.runtime_data
    raise HomeAssistantError("Nintendo Switch Parental Controls is not loaded.")


async def write(coordinator: Coordinator, service: str, body: dict[str, Any]) -> Any:
    """A write; Nintendo's answer shows at once."""
    result = await coordinator.client.call(service, body)
    await coordinator.async_refresh()
    return result


def _console_of(hass: HomeAssistant, device_id: str) -> tuple[Coordinator, str]:
    """The HA device id of a service call -> (its coordinator, the Nintendo device id)."""
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        raise ServiceValidationError(f"Device {device_id} not found", translation_domain=DOMAIN,
                                     translation_key="service_device_not_found")
    nintendo_id = next((ident for domain, ident in device.identifiers if domain == DOMAIN), None)
    entry_id = next(
        (e for e in device.config_entries if (found := hass.config_entries.async_get_entry(e)) and found.domain == DOMAIN),
        None,
    )
    if nintendo_id is None or entry_id is None:
        raise ServiceValidationError(f"Device {device_id} is not a Nintendo Switch Parental Controls device",
                                     translation_domain=DOMAIN, translation_key="service_device_wrong_domain")
    return _coordinator_of(hass, entry_id), nintendo_id


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "add_bonus_time"):
        return

    def register(service: str, fields: dict[Any, Any], response: SupportsResponse = SupportsResponse.NONE,
                 admin: bool = True) -> None:
        async def handle(call: ServiceCall) -> ServiceResponse:
            coordinator, nintendo_id = _console_of(hass, call.data["device_id"])
            body = {k: (v.strftime("%H:%M") if hasattr(v, "strftime") else v) for k, v in call.data.items()}
            body["device_id"] = nintendo_id
            result = await write(coordinator, service, body)
            return result if response is not SupportsResponse.NONE and call.return_response else None

        schema = vol.Schema({vol.Required("device_id"): cv.string, **fields})
        if admin:
            async_register_admin_service(hass, DOMAIN, service, handle, schema=schema, supports_response=response)
        else:
            hass.services.async_register(DOMAIN, service, handle, schema=schema, supports_response=response)

    register(
        "add_bonus_time",
        {vol.Required("bonus_time"): vol.Any(vol.All(vol.Coerce(int), vol.Range(min=5, max=60)), -1)},
    )
    register("cancel_bonus_time", {})
    register(
        "update_daily_restrictions",
        {
            vol.Required("day_of_week"): vol.In(WEEKDAYS),
            vol.Inclusive("bedtime_start", "bedtime"): cv.time,
            vol.Inclusive("bedtime_end", "bedtime"): cv.time,
            vol.Optional("max_play_time"): vol.All(vol.Coerce(int), vol.Range(min=0, max=360)),
        },
    )
    register("list_applications", {}, SupportsResponse.ONLY, admin=False)
    register(
        "set_app_allowed",
        {vol.Required("application_id"): cv.string, vol.Required("allowed"): cv.boolean},
        SupportsResponse.OPTIONAL,
    )
