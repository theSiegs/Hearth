"""Family Link, a lab stub (Hearth's docs/testing.md): the entities, attributes and services Hearth uses from the
familylink integration, backed by the fake household (testing/fakes/household). Google's quirks live in the fake; this
side shows its snapshot the way the real integration does and sends the service calls on.

Never install it on a real Home Assistant: it talks to the fake household only.
"""

from __future__ import annotations

from datetime import timedelta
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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

DOMAIN = "familylink"
PLATFORMS = [Platform.SWITCH, Platform.NUMBER, Platform.TIME, Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]
# The real integration polls once a minute
SCAN_SECONDS = 60
# A failed poll keeps the last data when it's from today and this fresh (the lab shortens both: config entry data
# scan_seconds and cache_seconds)
CACHE_FOR = timedelta(minutes=15)


class FamilyLinkException(Exception):
    """As the real client's: a plain exception, not a HomeAssistantError (some services let it out raw)."""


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
            if response.status == 401:
                raise FamilyLinkException("Session expired")
            if response.status != 200:
                raise FamilyLinkException(f"Family Link answered {response.status}")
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
                    kind = answer.get("kind")
                    if kind == "validation":
                        raise ServiceValidationError(answer.get("error"))
                    if kind == "raw":
                        raise FamilyLinkException(answer.get("error"))
                    raise HomeAssistantError(answer.get("error"))
                if response.status == 401:
                    raise FamilyLinkException("Session expired")
                if response.status != 200:
                    raise HomeAssistantError(f"Family Link answered {response.status} to {service}")
                return answer.get("result")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Family Link didn't answer {service}: {type(err).__name__}") from err


class Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: Client) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=int(entry.data.get("scan_seconds", SCAN_SECONDS))),
        )
        self.client = client
        self.fetched_at = None
        self.cache_for = timedelta(seconds=int(entry.data.get("cache_seconds", CACHE_FOR.total_seconds())))

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.client.snapshot()
        except (FamilyLinkException, aiohttp.ClientError, TimeoutError) as err:
            now = dt_util.now()
            if (
                self.data is not None
                and self.fetched_at is not None
                and self.fetched_at.date() == now.date()
                and now - self.fetched_at < self.cache_for
            ):
                return self.data
            raise UpdateFailed(str(err) or type(err).__name__) from err
        self.fetched_at = dt_util.now()
        return data

    def child(self, child_id: str) -> dict[str, Any] | None:
        return ((self.data or {}).get("children") or {}).get(str(child_id))

    def device(self, child_id: str, device_id: str) -> dict[str, Any] | None:
        child = self.child(child_id)
        return next((d for d in (child or {}).get("devices", []) if d["device_id"] == device_id), None)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    client = Client(hass, entry.data["base_url"])
    coordinator = Coordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    devices = dr.async_get(hass)
    for child_id, child in coordinator.data["children"].items():
        devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, child_id)},
            name=f"{child['name']} (Family Link)",
            manufacturer="Google",
            model="Family Link Account",
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _coordinator(hass: HomeAssistant) -> Coordinator:
    entries = [e for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)]
    if not entries:
        raise HomeAssistantError("Family Link client is not connected. Please re-authenticate via the add-on.")
    return entries[0].runtime_data


def child_of(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """The child of a call: child_id, else the entity's child_id attribute, else its device's identifier."""
    if data.get("child_id"):
        return str(data["child_id"])
    entity_id = data.get("entity_id")
    if isinstance(entity_id, list):
        entity_id = entity_id[0] if entity_id else None
    if entity_id:
        state = hass.states.get(entity_id)
        if state is not None and state.attributes.get("child_id"):
            return str(state.attributes["child_id"])
        entry = er.async_get(hass).async_get(entity_id)
        device = dr.async_get(hass).async_get(entry.device_id) if entry and entry.device_id else None
        for domain, ident in (device.identifiers if device else ()):
            if domain == DOMAIN:
                return ident.split("_", 1)[0]
    raise ServiceValidationError("Give a Family Link entity or a child_id")


def device_of(hass: HomeAssistant, data: dict[str, Any]) -> str:
    entity_id = data.get("entity_id")
    if isinstance(entity_id, list):
        entity_id = entity_id[0] if entity_id else None
    state = hass.states.get(entity_id) if entity_id else None
    device_id = data.get("device_id") or (state.attributes.get("device_id") if state else None)
    if not device_id:
        raise ValueError("The entity has no device_id: give a device's switch")
    return str(device_id)


async def forward(hass: HomeAssistant, service: str, body: dict[str, Any]) -> Any:
    coordinator = _coordinator(hass)
    result = await coordinator.client.call(service, body)
    await coordinator.async_request_refresh()
    return result


_TARGET = {vol.Optional("entity_id"): cv.entity_ids, vol.Optional("child_id"): cv.string}
_TIME = vol.Match(r"^\d{1,2}:\d{2}(:\d{2})?$")
_WINDOW = vol.Match(r"^\s*\d{1,2}:\d{2}(:\d{2})?\s*-\s*\d{1,2}:\d{2}(:\d{2})?\s*$")
# What each service the stub handles sends on to the fake, beside child_id (and device_id for a device's service):
# the drift test (testing/tests/test_stub_drift.py) checks every field a service takes is sent on
FORWARDED: dict[str, tuple[str, ...]] = {}


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "set_daily_limit"):
        return

    def simple(service: str, extra: dict[str, Any], keys: tuple[str, ...], response: SupportsResponse = SupportsResponse.NONE,
               device: bool = False):
        FORWARDED[service] = (*keys, *(("device_id",) if device else ()))

        async def handle(call: ServiceCall) -> ServiceResponse:
            body: dict[str, Any] = {"child_id": child_of(hass, call.data)}
            if device:
                body["device_id"] = device_of(hass, call.data)
            for key in keys:
                if key in call.data:
                    body[key] = call.data[key]
            result = await forward(hass, service, body)
            return result if response is not SupportsResponse.NONE else None

        hass.services.async_register(DOMAIN, service, handle, schema=vol.Schema({**_TARGET, **extra}),
                                     supports_response=response)

    simple("pause_app", {vol.Required("packages"): [cv.string]}, ("packages",), SupportsResponse.OPTIONAL)
    simple("resume_app", {vol.Optional("packages"): [cv.string]}, ("packages",), SupportsResponse.OPTIONAL)
    simple(
        "set_daily_limit",
        {
            vol.Required("daily_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
            vol.Optional("day"): vol.All(vol.Coerce(int), vol.Range(min=1, max=7)),
            vol.Optional("device_id"): cv.string,
        },
        ("daily_minutes", "day", "device_id"),
    )
    simple(
        "set_school_time",
        {
            # As the real one: start and end, or every window of the day, or enabled on its own (the fake checks which)
            vol.Optional("start_time"): _TIME,
            vol.Optional("end_time"): _TIME,
            vol.Optional("windows"): vol.All(cv.ensure_list, [_WINDOW], vol.Length(min=1, max=2)),
            vol.Optional("enabled"): cv.boolean,
            vol.Optional("day"): vol.All(vol.Coerce(int), vol.Range(min=1, max=7)),
            vol.Optional("scope", default="weekly"): vol.In(["weekly", "today"]),
        },
        ("start_time", "end_time", "windows", "enabled", "day", "scope"),
    )
    simple(
        "set_bedtime",
        {
            vol.Required("start_time"): vol.Match(r"^\d{1,2}:\d{2}$"),
            vol.Required("end_time"): vol.Match(r"^\d{1,2}:\d{2}$"),
            vol.Optional("day"): vol.All(vol.Coerce(int), vol.Range(min=1, max=7)),
            vol.Optional("scope", default="weekly"): vol.In(["weekly", "today"]),
        },
        ("start_time", "end_time", "day", "scope"),
    )
    simple("enable_bedtime", {}, ())
    simple(
        "add_time_bonus",
        {
            vol.Required("bonus_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
            vol.Optional("device_id"): cv.string,
        },
        ("bonus_minutes",),
        device=True,
    )
    simple("reset_bonus", {vol.Optional("device_id"): cv.string}, (), SupportsResponse.OPTIONAL, device=True)
    simple(
        "set_app_daily_limit",
        {
            vol.Required("package_name"): cv.string,
            vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=-2, max=1440)),
            # all_children isn't taken: Hearth never sends it, and the fake has one child per call
        },
        ("package_name", "minutes"),
    )
    simple("set_downtime_unlimited_apps", {vol.Required("allow"): cv.boolean}, ("allow",))
    simple("block_app", {vol.Required("package_name"): cv.string}, ("package_name",))
    simple("unblock_app", {vol.Required("package_name"): cv.string}, ("package_name",))
    simple("get_sites", {}, (), SupportsResponse.ONLY)
    for name in ("block_site", "allow_site", "remove_site"):
        simple(name, {vol.Required("sites"): [cv.string]}, ("sites",), SupportsResponse.OPTIONAL)

    async def not_in_lab(call: ServiceCall) -> None:
        raise HomeAssistantError(f"familylink.{call.service} isn't in the lab stub")

    # Registered so Hearth's has_service checks see the same set; Hearth doesn't call them
    for name in ("block_device_for_school", "unblock_all_apps", "disable_bedtime", "enable_school_time",
                 "disable_school_time", "enable_daily_limit", "disable_daily_limit", "refresh_location",
                 "ring_device", "set_update_interval", "set_filter_level", "sync_site_list"):
        hass.services.async_register(DOMAIN, name, not_in_lab, schema=vol.Schema({}, extra=vol.ALLOW_EXTRA))
