"""Microsoft Family Safety, a lab stub (Hearth's docs/testing.md): the entities, attributes, services and events Hearth
uses from the microsoft_family_safety integration (the installed fork, 2.3.0), backed by the fake household
(testing/fakes/household/family_safety.py). Microsoft's quirks live in the fake; this side shows its snapshot the way
the fork does, sends the service calls on and fires the request events.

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
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

DOMAIN = "microsoft_family_safety"
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.NUMBER, Platform.TIME]
# The fork polls every 5 minutes; Allowed Now and Time Remaining are worked out again every minute
SCAN_SECONDS = 300
TICK = timedelta(minutes=1)
# A failed poll keeps the last data when it's from today and this fresh
CACHE_FOR = timedelta(minutes=15)
# A request missing this many polls in a row was answered elsewhere
MISSING_POLLS = 3
EVENT_REQUEST = f"{DOMAIN}_request"
EVENT_RESOLVED = f"{DOMAIN}_request_resolved"
SITE_SYNC_STORE = f"{DOMAIN}.site_sync"


class FamilySafetyException(Exception):
    """A plain error from the backend (wrapped as HomeAssistantError by the service handlers)."""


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
                raise FamilySafetyException(f"Microsoft answered {response.status}")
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
                        raise HomeAssistantError(f"Microsoft Family Safety {service} failed: {answer.get('error')}")
                    raise HomeAssistantError(answer.get("error"))
                if response.status != 200:
                    raise HomeAssistantError(f"Microsoft Family Safety {service} failed: answer {response.status}")
                return answer.get("result")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"Microsoft Family Safety {service} failed: {type(err).__name__}") from err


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
        self.fetched_at: datetime | None = None
        self._minute = False
        # Requests: the ids seen at the last poll (None until the first poll, which only sets the baseline)
        self._known: dict[str, dict[str, Any]] | None = None
        self._missing: dict[str, int] = {}

    async def minute(self, _now=None) -> None:
        """Allowed Now and Time Remaining move with the clock: a fresh reading that isn't a poll."""
        self._minute = True
        try:
            await self.async_refresh()
        finally:
            self._minute = False

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self.client.snapshot()
        except (FamilySafetyException, aiohttp.ClientError, TimeoutError) as err:
            now = dt_util.now()
            if (
                self.data is not None
                and self.fetched_at is not None
                and self.fetched_at.date() == now.date()
                and now - self.fetched_at < CACHE_FOR
            ):
                return self.data
            raise UpdateFailed(str(err) or type(err).__name__) from err
        self.fetched_at = dt_util.now()
        if not self._minute and (data.get("knobs") or {}).get("request_events", True):
            self._requests(data)
        return data

    def _requests(self, data: dict[str, Any]) -> None:
        """New request ids announced once; a gone one resolved at once when answered here, else after 3 polls."""
        children = data.get("children") or {}
        current = {
            str(r["id"]): {"account": account, "first_name": child.get("first_name"), "request": r}
            for account, child in children.items()
            for r in child.get("requests") or []
        }
        if self._known is None:
            self._known = current
            return
        for request_id, found in current.items():
            self._missing.pop(request_id, None)
            if request_id in self._known:
                continue
            request = found["request"]
            self.hass.bus.async_fire(
                EVENT_REQUEST,
                {
                    "entry_id": self.entry.entry_id,
                    "account_id": str(found["account"]) if found["account"] is not None else None,
                    "first_name": found["first_name"],
                    "request_id": request_id,
                    "type": request.get("type"),
                    "platform": request.get("platform"),
                    "app_id": request.get("appId"),
                    "app_name": request.get("displayName") or request.get("appName"),
                    "requested_time": request.get("requestedTime"),
                },
            )
        resolved = data.get("resolved") or {}
        keep = dict(current)
        for request_id, found in self._known.items():
            if request_id in current:
                continue
            answered = resolved.get(request_id)
            if answered and answered.get("via") == "service":
                outcome, minutes, via = answered.get("outcome"), answered.get("minutes"), "service"
            else:
                self._missing[request_id] = self._missing.get(request_id, 0) + 1
                if self._missing[request_id] < MISSING_POLLS:
                    keep[request_id] = found
                    continue
                outcome, minutes, via = "unknown", None, "app"
            self._missing.pop(request_id, None)
            self.hass.bus.async_fire(
                EVENT_RESOLVED,
                {
                    "entry_id": self.entry.entry_id,
                    "account_id": str(found["account"]),
                    "request_id": request_id,
                    "outcome": outcome,
                    "minutes": minutes,
                    "via": via,
                },
            )
        self._known = keep

    def child(self, account: str) -> dict[str, Any] | None:
        return ((self.data or {}).get("children") or {}).get(str(account))


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    client = Client(hass, entry.data["base_url"])
    coordinator = Coordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    devices = dr.async_get(hass)
    for account, child in coordinator.data["children"].items():
        devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, account)},
            name=f"{child['first_name']} {child['surname']} (Family Safety)",
            manufacturer="Microsoft",
            model="Family Safety Account",
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(async_track_time_interval(hass, coordinator.minute, TICK))
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _coordinators(hass: HomeAssistant) -> list[Coordinator]:
    return [e.runtime_data for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)]


def _coordinator(hass: HomeAssistant, account: str | None = None) -> Coordinator:
    found = _coordinators(hass)
    if not found:
        raise HomeAssistantError("Microsoft Family Safety is not loaded.")
    if account is not None:
        for coordinator in found:
            if coordinator.child(account) is not None:
                return coordinator
        raise ServiceValidationError(f"No Microsoft Family Safety child with account id {account} is loaded.")
    return found[0]


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def account_of(hass: HomeAssistant, data: dict[str, Any]) -> str:
    """The child of a call: account_id, else the child of the entities or devices given (one child only)."""
    if data.get("account_id"):
        return str(data["account_id"])
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    found: set[str] = set()

    def from_device(device_id: str) -> str | None:
        device = devices.async_get(device_id)
        if device is None:
            return None
        for domain, ident in device.identifiers:
            if domain == DOMAIN:
                return str(ident)
        return None

    for entity_id in _list(data.get("entity_id")):
        entry = entities.async_get(entity_id)
        account = from_device(entry.device_id) if entry and entry.device_id and entry.platform == DOMAIN else None
        if account is None:
            state = hass.states.get(entity_id)
            account = state.attributes.get("user_id") if state is not None and entry and entry.platform == DOMAIN else None
        if account is None:
            raise ServiceValidationError(
                f"{entity_id} is not a Microsoft Family Safety entity. Select an entity of the child, or pass "
                "account_id."
            )
        found.add(str(account))
    for device_id in _list(data.get("device_id")):
        account = from_device(device_id)
        if account is None:
            raise ServiceValidationError(
                f"Device {device_id} is not a Microsoft Family Safety device. Select a device of the child, or pass "
                "account_id."
            )
        found.add(account)
    if len(found) > 1:
        raise ServiceValidationError(
            "The entities and devices given belong to more than one child. Select one child's, or pass account_id."
        )
    if not found:
        raise ServiceValidationError(
            "Give the child: account_id, or entity_id / device_id of one of its Microsoft Family Safety entities or "
            "devices"
        )
    return found.pop()


def _need_target(data: dict[str, Any]) -> dict[str, Any]:
    if not (data.get("account_id") or data.get("entity_id") or data.get("device_id")):
        raise vol.Invalid(
            "Give the child: account_id, or entity_id / device_id of one of its Microsoft Family Safety entities or "
            "devices"
        )
    return data


def _one_of(*options: str):
    """Case-insensitive choice, given back as listed."""

    def check(value: Any) -> str:
        for option in options:
            if str(value).lower() == option.lower():
                return option
        raise vol.Invalid(f"expected one of {', '.join(options)}")

    return check


def _when(value: datetime) -> str:
    """A cv.datetime as ISO with an offset (one without is Home Assistant's local time)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt_util.get_default_time_zone())
    return value.isoformat()


async def forward(hass: HomeAssistant, service: str, body: dict[str, Any]) -> Any:
    coordinator = _coordinator(hass, body.get("account_id"))
    result = await coordinator.client.call(service, body)
    # Writes show at once (the fork patches its cache and pushes state)
    await coordinator.async_refresh()
    return result


_TARGET = {
    vol.Optional("account_id"): vol.Coerce(str),
    vol.Optional("entity_id"): cv.entity_ids,
    vol.Optional("device_id"): vol.Any(cv.string, [cv.string]),
}
_HOURS = vol.All(vol.Coerce(int), vol.Range(min=0, max=24))
_MINUTES = vol.All(vol.Coerce(int), vol.Range(min=0, max=59))
_WEEKDAY = vol.All(vol.Coerce(int), vol.Range(min=0, max=6))
_HALF = vol.All(vol.Coerce(int), vol.In([0, 30]))
_APPS = vol.All(cv.ensure_list, [cv.string])
_SITES = vol.All(cv.ensure_list, [cv.string])

OPTIONAL = SupportsResponse.OPTIONAL
ONLY = SupportsResponse.ONLY
NO = SupportsResponse.NONE


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "lock_platform"):
        return

    def targeted(service: str, fields: dict[Any, Any], response: SupportsResponse = NO, after=None) -> None:
        async def handle(call: ServiceCall) -> ServiceResponse:
            body: dict[str, Any] = {"account_id": account_of(hass, call.data)}
            for key, value in call.data.items():
                if key in ("account_id", "entity_id", "device_id"):
                    continue
                body[key] = _when(value) if isinstance(value, datetime) else value
            result = await forward(hass, service, body)
            if after is not None:
                await after(body, result)
            return result if response is not NO and call.return_response else None

        hass.services.async_register(
            DOMAIN, service, handle, schema=vol.All(vol.Schema({**_TARGET, **fields}), _need_target),
            supports_response=response,
        )

    targeted(
        "lock_platform",
        {
            vol.Required("platform"): _one_of("Windows", "Xbox", "Mobile"),
            vol.Optional("duration_hours"): vol.All(vol.Coerce(int), vol.Range(min=1, max=168)),
            vol.Optional("until"): cv.datetime,
        },
        OPTIONAL,
    )
    targeted("unlock_platform", {vol.Required("platform"): _one_of("Windows", "Xbox", "Mobile")}, OPTIONAL)
    targeted(
        "add_time_bonus",
        {
            vol.Optional("platform", default="Xbox"): _one_of("Xbox", "Windows"),
            vol.Optional("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
            vol.Optional("until"): cv.datetime,
            vol.Optional("replace_lock", default=False): cv.boolean,
        },
        OPTIONAL,
    )
    targeted("cancel_time_bonus", {vol.Optional("platform", default="Xbox"): _one_of("Xbox", "Windows")}, OPTIONAL)
    targeted("pause_app", {vol.Required("apps"): vol.All(_APPS, vol.Length(min=1))}, OPTIONAL)
    targeted("resume_app", {vol.Optional("apps"): _APPS}, OPTIONAL)
    targeted("block_app", {vol.Required("app_id"): cv.string})
    targeted("unblock_app", {vol.Required("app_id"): cv.string})
    targeted(
        "remove_app_time_limit",
        {
            vol.Required("app_id"): cv.string,
            vol.Required("app_name"): cv.string,
            vol.Optional("platform", default="windows"): vol.In(["windows", "xbox", "mobile"]),
        },
    )
    targeted(
        "set_app_time_limit",
        {
            vol.Required("app_id"): cv.string,
            vol.Required("app_name"): cv.string,
            vol.Optional("platform", default="windows"): vol.In(["windows", "xbox", "mobile"]),
            vol.Required("hours"): _HOURS,
            vol.Optional("minutes", default=0): _MINUTES,
            vol.Optional("start_time"): cv.string,
            vol.Optional("end_time"): cv.string,
        },
    )
    targeted(
        "set_screentime_limit",
        {
            vol.Optional("today_only", default=False): cv.boolean,
            vol.Optional("day_of_week"): _WEEKDAY,
            vol.Required("hours"): _HOURS,
            vol.Optional("minutes", default=0): _MINUTES,
            vol.Optional("platform", default="Windows"): _one_of("Windows", "Xbox"),
        },
    )
    targeted(
        "set_screentime_intervals",
        {
            vol.Optional("today_only", default=False): cv.boolean,
            vol.Optional("day_of_week"): _WEEKDAY,
            vol.Required("start_hour"): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
            vol.Optional("start_minute", default=0): _HALF,
            vol.Required("end_hour"): vol.All(vol.Coerce(int), vol.Range(min=0, max=24)),
            vol.Optional("end_minute", default=0): _HALF,
            vol.Optional("platform", default="Windows"): _one_of("Windows", "Xbox"),
        },
    )
    targeted("get_sites", {}, ONLY)
    for name in ("block_website", "allow_website", "remove_website"):
        targeted(name, {vol.Required("website"): _SITES}, OPTIONAL)

    async def keep_site_sync(body: dict[str, Any], _result: Any) -> None:
        """The fork's record of what each list added, which Hearth reads when it takes a list over."""
        coordinator = _coordinator(hass, body["account_id"])
        records = (coordinator.data or {}).get("site_sync") or {}
        await Store(hass, 1, f"{SITE_SYNC_STORE}.{coordinator.entry.entry_id}").async_save(records)

    targeted(
        "sync_site_list",
        {
            vol.Required("url"): vol.All(cv.string, vol.Match(r"^https://")),
            vol.Optional("max_domains"): vol.All(vol.Coerce(int), vol.Range(min=1, max=2000)),
            vol.Optional("stop", default=False): cv.boolean,
        },
        OPTIONAL,
        after=keep_site_sync,
    )

    def untargeted(service: str, fields: dict[Any, Any]) -> None:
        async def handle(call: ServiceCall) -> None:
            body = dict(call.data)
            for coordinator in _coordinators(hass):
                await coordinator.client.call(service, body)
                await coordinator.async_refresh()
                return
            raise HomeAssistantError("Microsoft Family Safety is not loaded.")

        hass.services.async_register(DOMAIN, service, handle, schema=vol.Schema(fields))

    untargeted(
        "approve_request",
        {
            vol.Required("request_id"): cv.string,
            vol.Optional("extension_minutes", default=60): vol.All(vol.Coerce(int), vol.Range(min=15, max=480)),
        },
    )
    untargeted("deny_request", {vol.Required("request_id"): cv.string})
