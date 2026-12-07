"""What Hearth gives Mantel (the integration its Glint Panel code moves to), and its hand-off of the panels to it
(docs/home-assistant-integration.md, Mantel). Nothing here imports Mantel, and Mantel imports nothing of Hearth's:
the Parent PIN check is an in-process dispatcher signal, kids' time is a userless service and an event, and Hearth
reads Mantel's public config-entry options and device registry entries.

- The Parent PIN check (SIGNAL_CHECK_PARENT_PIN, with (key, pin, future)): the panel path's own check and lockout
  (HearthPanelHost.verify_pin). It's a signal, not a service: a service call's data is fired as a `call_service`
  event and kept by the recorder, and a PIN must never be. No user can send a dispatcher signal. Nothing answers
  while Hearth isn't loaded: the caller times out (5 s) and takes that as unavailable.
- `hearth.kids_time` (userless calls only) answers kid_time.kids_document unchanged; EVENT_KIDS_TIME_CHANGED
  {version} is fired when its version changes.
- The hand-off option (CONF_PANELS_BY_MANTEL): Hearth stays dormant for panels and never deletes their store.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import IntegrationNotFound, async_get_integration
from homeassistant.util import dt as dt_util

from . import parent_pin
from .act_as import mint_token
from .const import DOMAIN, SIGNAL_PEOPLE

_LOGGER = logging.getLogger(__name__)

MANTEL = "mantel"
# Options: Mantel serves the household's Glint Panels; Hearth is dormant for them (off by default)
CONF_PANELS_BY_MANTEL = "panels_by_mantel"
# The Parent PIN check Mantel sends: async_dispatcher_send(hass, SIGNAL_CHECK_PARENT_PIN, key, pin, future)
SIGNAL_CHECK_PARENT_PIN = "hearth_check_parent_pin"
EVENT_KIDS_TIME_CHANGED = "hearth_kids_time_changed"
SERVICE_KIDS_TIME = "kids_time"
# A key is a panel's ("panel:<device_id>", as the panel path keys its lockout), so a check never touches a TV's or a
# phone's lockout
KEY_PREFIX = "panel:"
MAX_KEY = 128
MAX_PIN = 32
# Mantel's options: the panels' own logins (Home Assistant user ids), chosen in its Configure
MANTEL_PANEL_LOGINS = "panel_logins"
PANEL_IDENTIFIER_PREFIX = "panel:"


def dormant(options: Any) -> bool:
    """Whether Mantel serves the panels (Hearth then serves none)."""
    return bool(options.get(CONF_PANELS_BY_MANTEL))


async def async_mantel_installed(hass: HomeAssistant) -> bool:
    """Mantel has a config entry, or the integration is there to be set up."""
    if hass.config_entries.async_entries(MANTEL):
        return True
    try:
        await async_get_integration(hass, MANTEL)
    except IntegrationNotFound:
        return False
    return True


def mantel_panel_id(hass: HomeAssistant, device_id: str) -> bool:
    """A device in the registry is Mantel's panel [device_id]."""
    return dr.async_get(hass).async_get_device(identifiers={(MANTEL, PANEL_IDENTIFIER_PREFIX + device_id)}) is not None


def mantel_panel_logins(hass: HomeAssistant) -> list[tuple[str | None, str | None, str]]:
    """Read only, as Panels.logins: (user id, token name, name) of the logins Mantel's panels sign in with. The user
    ids come from Mantel's options; a token named as one of Mantel's panel devices is a panel's too."""
    found: list[tuple[str | None, str | None, str]] = []
    for entry in hass.config_entries.async_entries(MANTEL):
        logins = entry.options.get(MANTEL_PANEL_LOGINS)
        for user_id in logins if isinstance(logins, (list, tuple, set)) else []:
            if isinstance(user_id, str) and user_id:
                found.append((user_id, None, "a Glint Panel"))
    for device in dr.async_get(hass).devices.values():
        if any(d == MANTEL and str(i).startswith(PANEL_IDENTIFIER_PREFIX) for d, i in device.identifiers):
            if name := device.name_by_user or device.name:
                found.append((None, name, name))
    return found


# The Parent PIN check


async def async_verify_parent_pin(hass: HomeAssistant, hub, key: str, pin: str) -> dict[str, Any]:
    """A Parent PIN typed on a panel, in [key]'s lockout (shared by every path that takes one: api._check_pin).
    {"person"}, or {"error": "no_pin"}, {"error": "locked_out", "retry_in"}, {"error": "wrong_pin", "retry_in"}."""
    from .api import _check_pin
    from .hub import pin_lockout

    stored = parent_pin.stored_pins(hub.entry.options)
    if not stored:
        return {"error": "no_pin"}
    lock = pin_lockout(hass, key)
    if wait := parent_pin.retry_in(lock.locked_until, dt_util.utcnow()):
        return {"error": "locked_out", "retry_in": wait}
    person, wait_for = await _check_pin(hass, key, stored, pin)
    if person:
        return {"person": person}
    return {"error": "wrong_pin", "retry_in": wait_for}


def _answer(future: Any, answer: dict[str, Any]) -> None:
    """[answer] on [future], on the event loop, unless the caller gave up (done or cancelled)."""
    if isinstance(future, asyncio.Future) and not future.done():
        future.set_result(answer)


@callback
def start_pin_check(hass: HomeAssistant, hub) -> Callable[[], None]:
    """Answers SIGNAL_CHECK_PARENT_PIN while the entry is loaded; returns the stop. Every answer is a result (an error
    too), never an exception, and nothing about the PIN is logged or answered."""

    @callback
    def check(key: Any, pin: Any, future: Any) -> None:
        if not isinstance(future, asyncio.Future) or future.done():
            return
        if (
            not isinstance(key, str)
            or not key.startswith(KEY_PREFIX)
            or len(key) <= len(KEY_PREFIX)
            or len(key) > MAX_KEY
            or not isinstance(pin, str)
            or len(pin) > MAX_PIN
        ):
            _answer(future, {"error": "bad_request", "retry_in": 0})
            return

        async def run() -> None:
            try:
                answer = await async_verify_parent_pin(hass, hub, key, pin)
                if person := answer.get("person"):
                    # Mantel's answer only: a one-use token for hearth.may_act_as (act_as.py), so the PIN itself
                    # never goes in a service call
                    answer = {**answer, "step_up_token": mint_token(hass, person)}
            except Exception:  # noqa: BLE001 - an error is an answer, never the caller's exception
                # Never exc_info: a traceback's text could carry what the check was given
                _LOGGER.warning("Hearth: a panel's Parent PIN check failed")
                answer = {"error": "unavailable", "retry_in": 0}
            _answer(future, answer)

        hub.entry.async_create_background_task(hass, run(), "hearth parent pin check")

    return async_dispatcher_connect(hass, SIGNAL_CHECK_PARENT_PIN, check)


# Kids' time


@callback
def start_kids_time_event(hass: HomeAssistant, hub) -> Callable[[], None]:
    """Fires EVENT_KIDS_TIME_CHANGED {version} after a recompute whose kids_document version differs from the last
    one fired (the first recompute of a load fires, so a reader catches up after a reload)."""
    from .kid_time import kids_document

    last: dict[str, str | None] = {"version": None}

    @callback
    def people_changed(*_args: Any) -> None:
        version = kids_document(hub.household)["version"]
        if version != last["version"]:
            last["version"] = version
            hass.bus.async_fire(EVENT_KIDS_TIME_CHANGED, {"version": version})

    return async_dispatcher_connect(hass, SIGNAL_PEOPLE, people_changed)


def async_register_services(hass: HomeAssistant) -> None:
    """hearth.kids_time: kid_time.kids_document, for calls with no user only (Mantel's)."""

    async def kids_time(call: ServiceCall) -> ServiceResponse:
        if call.context.user_id is not None:
            raise Unauthorized(context=call.context)
        from .kid_time import kids_document

        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        return kids_document(entries[0].runtime_data.household)

    hass.services.async_register(
        DOMAIN, SERVICE_KIDS_TIME, kids_time, schema=vol.Schema({}), supports_response=SupportsResponse.ONLY
    )
