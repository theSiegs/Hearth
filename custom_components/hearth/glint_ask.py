"""hearth.glint_ask: an administrator reads a Glint phone through Hearth's agent mailbox (glint_agent.py), for the PC
agent tool when the phone has no adb (Glint's docs/contracts/glint-agent-ha.md, contract 1.1).

Response only, and reads only:
- No `phone`: every paired Glint phone, with whether its "agents in home assistant" switch is on.
- `phone` and `action`: a read. Actions with a section in the phone's state document answer from it (with `as_of`),
  nothing woken, unless `fresh`; the rest (the diagnose actions), and a section the phone didn't publish, become a
  request with `mode: "read"` in the phone's inbox. The call waits up to `wait_s` (at most glint_agent.WAIT_FOR) and
  answers the phone's result or `queued` with the request id (kept MAX_AGE, run the next time Start is in front).
- `phone` and `request`: an earlier queued request's result, from the phone's outbox.

Who: an active administrator who isn't a system user; a call with no user is refused. An administrator may read any
Glint phone whose switch is on, another adult's included; never change one: an action is asked
only when it's in READ_ACTIONS and, when the phone published its action list (glint.hello), listed there as a read.
Glint refuses a write in a `mode: "read"` request whatever Hearth sent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized

from .client_settings import SettingsError
from .const import DOMAIN
from .glint_agent import APPLIED, ASKED, EXPIRED, REFUSED, WAIT_FOR, GlintAgent, InboxFull, iso
from .glint_api import OFF, hello_action
from .history import ASSIST
from .llm_api import _fold

if TYPE_CHECKING:
    from .hub import HearthHub

SERVICE_GLINT_ASK = "glint_ask"

AGENT = "claude_code"
VIA = "service"
MODE_READ = "read"

# The reads an administrator may ask, and the state document's section that answers each without waking the phone
# (None: always asked on the phone)
READ_ACTIONS: dict[str, str | None] = {
    "glint.hello": "hello",
    "start.get": "start",
    "settings.get": "settings",
    "groups.get": "groups",
    "notify.get": "notify",
    "activity.get": "activity",
    "phone.get": "phone",
    "groups.diagnose": None,
    "hearth.diagnose": None,
}
READ_CLASSES = ("read", "meta")

MAX_TEXT = 200

SCHEMA = vol.Schema(
    {
        vol.Optional("phone"): vol.All(str, vol.Length(min=1, max=MAX_TEXT)),
        vol.Optional("action"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("args"): dict,
        vol.Optional("fresh", default=False): bool,
        vol.Optional("wait_s"): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional("request"): vol.All(str, vol.Length(min=1, max=64)),
    }
)


def _hub(hass: HomeAssistant) -> HearthHub:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError("Hearth isn't loaded")
    return entries[0].runtime_data


def channel_of(state: dict[str, Any] | None) -> str:
    """"on", "off", or "unknown" (no state document: counted as off)."""
    if state is None:
        return "unknown"
    return "off" if state.get("channel") == "off" else "on"


def find(agent: GlintAgent, hub: HearthHub, given: str) -> str:
    """The Glint phone [given] names: its device id, its name, or its person's name (when they have one)."""
    phones = sorted(agent.phones())
    wanted = _fold(given)
    for device_id in phones:
        if wanted == _fold(device_id):
            return device_id
    named = [d for d in phones if wanted == _fold(agent.name_of(d))]
    if not named:
        household = hub.household
        named = [
            d
            for d in phones
            if (person := agent.person_of(d)) is not None
            and wanted in (_fold(person), _fold(person.removeprefix("person.")), _fold(household.person_name(person)))
        ]
    if len(named) == 1:
        return named[0]
    listed = "; ".join(f"{agent.name_of(d)} [{d}]" for d in (named or phones))
    if named:
        raise ServiceValidationError(f"ambiguous: more than one phone matches {given}: give its id ({listed})")
    raise ServiceValidationError(f"not_found: no Glint phone called {given} ({listed or 'none paired'})")


def phones(agent: GlintAgent, hub: HearthHub) -> list[dict[str, Any]]:
    out = []
    for device_id in sorted(agent.phones()):
        state = agent.state(device_id)
        seen = agent.last_seen(device_id)
        person = agent.person_of(device_id)
        out.append(
            {
                "id": device_id,
                "name": agent.name_of(device_id),
                "person": person,
                "person_name": hub.household.person_name(person) if person else None,
                "kid_phone": agent.is_kid_phone(device_id),
                "channel": channel_of(state),
                "glint": (state or {}).get("glint"),
                "state_updated": (state or {}).get("updated"),
                "last_seen": iso(seen) if seen else None,
                "bell": device_id in agent.bells,
            }
        )
    return out


def _from_result(phone: str, request_id: str, result: dict[str, Any] | None) -> dict[str, Any]:
    if result is None:
        return {"phone": phone, "status": "queued", "request": request_id,
                "message": "glint answers it the next time Start is in front on that phone"}
    status = result.get("status")
    out: dict[str, Any] = {"phone": phone, "status": status, "request": request_id}
    if status == APPLIED:
        for key in ("result", "result_cut", "said"):
            if key in result:
                out[key] = result[key]
        if "at" in result:
            out["as_of"] = result["at"]
    elif status in (REFUSED, EXPIRED):
        for key in ("code", "message", "retry_after_ms"):
            if key in result:
                out[key] = result[key]
    elif status == ASKED:  # a read is never asked on the phone; an older Glint might
        out["message"] = "waiting for the phone's owner to allow it"
    return out


def _check_read(state: dict[str, Any], action: str) -> None:
    if action not in READ_ACTIONS:
        raise ServiceValidationError(
            f"not_a_read: {action} isn't one of the reads this service asks ({', '.join(READ_ACTIONS)})"
        )
    listed = hello_action(state, action)
    hello = state.get("hello") if isinstance(state.get("hello"), dict) else state
    published = isinstance(hello.get("actions"), list)
    if published and (listed is None or listed.get("class") not in READ_CLASSES):
        raise ServiceValidationError(f"not_a_read: glint on that phone doesn't list {action} as a read")


async def ask(hass: HomeAssistant, call: ServiceCall, user_name: str | None) -> dict[str, Any]:
    hub = _hub(hass)
    agent: GlintAgent = hub.glint_agent
    data = call.data
    if "phone" not in data:
        if "action" in data or "request" in data:
            raise ServiceValidationError("Name the phone")
        return {"phones": phones(agent, hub)}
    phone = find(agent, hub, data["phone"])
    name = agent.name_of(phone)

    if (request_id := data.get("request")) is not None:
        result = agent.results(phone).get(request_id)
        if result is None and not any(str(r.get("id")) == request_id for r in agent.pending(phone)):
            raise ServiceValidationError(f"not_found: no request {request_id} on {name} (kept 24 hours)")
        return _from_result(name, request_id, result)

    action = data.get("action")
    if action is None:
        raise ServiceValidationError("Give an action or a request")
    state = agent.state(phone)
    if state is None or state.get("channel") == "off":
        raise ServiceValidationError(f"off: {OFF}")
    _check_read(state, action)

    section = READ_ACTIONS[action]
    if section is not None and not data["fresh"] and section in state:
        out: dict[str, Any] = {"phone": name, "status": "state", "result": state[section]}
        if "updated" in state:
            out["as_of"] = state["updated"]
        return out

    try:
        request = agent.add(
            phone, action, data.get("args") or {}, agent=AGENT, origin="text", user=call.context.user_id,
            user_name=user_name, mode=MODE_READ,
        )
    except InboxFull as err:
        raise HomeAssistantError(f"inbox_full: {name} has {err.waiting} requests waiting") from err
    except ValueError as err:
        raise ServiceValidationError("bad_args: the arguments are too big (8 KiB at most)") from err
    except SettingsError as err:
        raise HomeAssistantError(f"Hearth couldn't keep the request for {name} ({err.code})") from err
    hub.household.history.log(
        ASSIST, agent.person_of(phone) or "", via=VIA, user=call.context.user_id, tool=SERVICE_GLINT_ASK,
        device=phone, request_id=request["id"],
    )
    futures = {request["id"]: agent.watch(phone, request["id"])}
    await agent.ring(phone)
    results = await agent.wait(phone, futures, data.get("wait_s", WAIT_FOR))
    return _from_result(name, request["id"], results.get(request["id"]))


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.glint_ask (response only): active administrators only, never a call with no user."""

    async def glint_ask(call: ServiceCall) -> ServiceResponse:
        user_id = call.context.user_id
        user = await hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_active or not user.is_admin or user.system_generated:
            raise Unauthorized(context=call.context, user_id=user_id)
        return await ask(hass, call, user.name)

    hass.services.async_register(
        DOMAIN, SERVICE_GLINT_ASK, glint_ask, schema=SCHEMA, supports_response=SupportsResponse.ONLY
    )
