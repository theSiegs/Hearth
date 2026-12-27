"""Who may read the household and call Hearth's services (docs/home-assistant-integration.md, Security).

An administrator, or a user whose person is an adult on Hearth's page (a second parent who isn't an administrator).
A service call with no user (an automation, or a script an automation runs) is the household's own and may too.
Anyone else (a kid with a Home Assistant user of their own, say) is refused.

Every service names its tier (register_service, async_check_tier), so who may call it is said in one place:
- ADULTS: no user, or an active administrator or adult (the default);
- ADMIN_OR_SYSTEM: no user (Mantel's calls), or an active administrator;
- ADMIN: an active administrator Home Assistant didn't make itself; never a call with no user;
- SYSTEM: a call with no user only;
- ANYONE: any caller (an answer for the caller themselves, such as hearth.kid_may_control).
A user that no longer exists or is deactivated is refused in every tier but ANYONE.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
import inspect
from typing import Any

from homeassistant.core import Context, Event, EventOrigin, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import Unauthorized

from .const import CONF_ROLES, DOMAIN


ADULTS, ADMIN_OR_SYSTEM, ADMIN, SYSTEM, ANYONE = "adults", "admin_or_system", "admin", "system", "anyone"
TIERS = (ADULTS, ADMIN_OR_SYSTEM, ADMIN, SYSTEM, ANYONE)


def is_adult_user(hass: HomeAssistant, hub, user) -> bool:
    """An active administrator, or an active user whose person is an adult on Hearth's page."""
    if user is None or not user.is_active:
        return False
    if user.is_admin:
        return True
    if hub is None:
        return False
    roles = hub.entry.options.get(CONF_ROLES, {})
    return any(
        roles.get(state.entity_id) == "adult" and state.attributes.get("user_id") == user.id
        for state in hass.states.async_all("person")
    )


def is_kid_user(hass: HomeAssistant, hub, user) -> bool:
    """A user (not an administrator) whose person is a kid on Hearth's page."""
    if user is None or user.is_admin or hub is None:
        return False
    roles = hub.entry.options.get(CONF_ROLES, {})
    return any(
        roles.get(state.entity_id) == "kid" and state.attributes.get("user_id") == user.id
        for state in hass.states.async_all("person")
    )


def _hub(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


async def async_check_caller(hass: HomeAssistant, call: ServiceCall) -> None:
    """Raises Unauthorized unless the call is an automation's, an administrator's or an adult's."""
    await async_check_context(hass, call.context)


async def async_check_context(hass: HomeAssistant, context: Context | None) -> None:
    """async_check_caller for a [context] (an entity's service call, say): no user (or no context) is the
    household's own and may; else an administrator or an adult only."""
    await async_check_tier(hass, context, ADULTS)


async def async_check_tier(hass: HomeAssistant, context: Context | None, tier: str):
    """Raises Unauthorized unless the caller of [context] is in [tier] (see the module's list). Returns the user (None
    for a call with no user)."""
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier}")
    if tier == ANYONE:
        return None
    user_id = context.user_id if context is not None else None
    if user_id is None:
        if tier == ADMIN:
            raise Unauthorized(context=context)
        return None
    if tier == SYSTEM:
        raise Unauthorized(context=context, user_id=user_id)
    user = await hass.auth.async_get_user(user_id)
    if user is None or not user.is_active:
        raise Unauthorized(context=context, user_id=user_id)
    if tier == ADULTS:
        allowed = is_adult_user(hass, _hub(hass), user)
    elif tier == ADMIN_OR_SYSTEM:
        allowed = user.is_admin
    else:  # ADMIN
        allowed = user.is_admin and not user.system_generated
    if not allowed:
        raise Unauthorized(context=context, user_id=user_id)
    return user


def adults_only(
    hass: HomeAssistant, handler: Callable[[ServiceCall], Any], tier: str = ADULTS
) -> Callable[[ServiceCall], Awaitable[Any]]:
    """A service handler that checks the caller first (adults by default, or [tier])."""
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier}")

    async def checked(call: ServiceCall) -> Any:
        await async_check_tier(hass, call.context, tier)
        result = handler(call)
        return await result if inspect.isawaitable(result) else result

    # Not functools.wraps: it would copy @callback's mark onto a coroutine function
    checked.__name__ = getattr(handler, "__name__", "service")
    return checked


def from_here(listener: Callable[[Event], None]) -> Callable[[Event], None]:
    """An event listener that hears only what this Home Assistant fired itself: an integration's or an automation's."""

    @callback
    def heard(event: Event) -> None:
        if event.origin is EventOrigin.local:
            listener(event)

    return heard


def ws_adults_only(func):
    """As websocket_api.require_admin, for every adult: an administrator, or a user whose person is an adult on
    Hearth's page. Anyone else is refused (and may be an adult nobody marked yet: the administrators are asked once)."""
    from homeassistant.components import websocket_api

    @wraps(func)
    def check(hass: HomeAssistant, connection, msg: dict[str, Any]) -> Any:
        hub = _hub(hass)
        if not is_adult_user(hass, hub, connection.user):
            if hub is not None:
                # Late import: adult_offer imports most of Hearth
                from .adult_offer import note_refused

                note_refused(hass, hub, connection.user, connection)
            connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
            return None
        return func(hass, connection, msg)

    return check


def register_service(hass: HomeAssistant, domain: str, name: str, handler, tier: str = ADULTS, **kwargs: Any) -> None:
    """hass.services.async_register, with the caller checked first: adults by default, or [tier]."""
    hass.services.async_register(domain, name, adults_only(hass, handler, tier), **kwargs)
