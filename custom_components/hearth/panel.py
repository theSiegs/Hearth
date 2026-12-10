"""Hearth's own page in Home Assistant's sidebar (frontend/hearth-panel.js) and the WebSocket commands it uses.

The page shows the household (websocket.py's summary) and sets everything the Configure menu does, in one place: who's
a kid and who's an adult, devices waiting to pair, TV profiles, screen time sources, groups, budgets, locks, other
parental controls, school days and parent PINs. Administrators only. Settings go to the entry's options as the
Configure menu writes them (the entry reloads); budgets and extra time go to the day's limits, as the services do.
The integration also serves hearth-family-card.js, a Lovelace card for a TV's dashboard (any adult's), and adds it to
every dashboard as noiwid's integrations add theirs. A kid's Switch has commands of its own (Nintendo's extra playing time, its cancel and the allow list), offered as the
installed Nintendo integration allows (nintendo.py), and the page shows how each parental control integration is doing.
"""

from __future__ import annotations

from datetime import timedelta
import hmac
from pathlib import Path
import re
from typing import Any

import voluptuous as vol

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .always_allowed import CONF_ALWAYS_ALLOWED, CONF_ALWAYS_ALLOWED_BEDTIME, EVERY_KID, MAX_APPS as ALWAYS_MAX_APPS
from .app_blocks import CONF_BLOCK_AI_COMPANIONS, CONF_BLOCK_UNSUPPORTED_BROWSERS
from .backstop import CONF_FL_BACKSTOP, CONF_FL_BACKSTOP_MARGIN
from .time_model import BACKSTOP_MARGIN
from .apps import CONF_APP_WATCH, CONF_ASK_NOTIFY
from .asks import AMOUNTS, CONF_OFFER_MORE
from .const import (
    CONF_GROUP_APPS,
    CONF_GROUPS,
    CONF_KIND,
    CONF_LOCKS,
    CONF_MEDIA_PLAYERS,
    CONF_OUTSIDE_ALL,
    CONF_PERSON,
    CONF_PROFILES,
    CONF_PUSH_SERVER,
    CONF_ROLES,
    CONF_CLIENT,
    CONF_VOICE_ASSISTANTS,
    DOMAIN,
    KIND_MOBILE,
    KIND_PANEL,
)
from .counting import ALL
from .enforce import CONF_ENFORCE, FAMILY_LINK, FAMILY_SAFETY, FS_DOMAIN, NINTENDO, NINTENDO_DOMAIN, PLATFORMS
from .categories import AI_DEFAULT, AI_OFF, BUILTIN_VALUES, CONF_CATEGORY_AI, CONF_CATEGORY_LOOKUP, DETAILS, KNOWN_CATEGORIES
from .limits import (
    BUILTIN_GROUPS,
    CATEGORY_VALUES,
    CONF_APP_GROUPS,
    CONF_CATEGORY_POOLS,
    DETAIL_VALUES,
    CONF_INSIDE_ALL,
    DEFAULT_OUTSIDE_ALL,
    OTHER,
    OTHER_DAY,
    SCHOOL_DAY,
    never_counted_group,
    never_held_group,
    one_pool_per_app,
    slug,
)
from .notifications import clear_pairing
from . import outside_apps
from .client import locked
from .play_area import CONF_PLAY_AREAS, KEYS as PLAY_AREA_KEYS, PLAY_AREAS_SCHEMA, is_puck, play_areas
from .places import CONF_PLACES, FAVORITES, MAX_FAVORITES, MAX_NAME, RESERVED, SCHOOLS, TRACKERS
from .presence_rules import CONF_AWAY_MESSAGES, CONF_AWAY_MESSAGES_APPS, MAX_APPS as AWAY_MAX_APPS
from .schooldays import CONF_SCHOOL_DAYS
from .sources import CONF_SOURCES, CONF_TITLES
from .suggest_push import CONF_SUGGEST_PUSH, pairs as suggest_pairs
from .profiles import OPTION_KEY
from . import fs_capabilities, nintendo, parent_pin, phones
from .switch_play import WINDOW_MAX, WINDOW_MIN, players
from .bedtime_sync import fl_capabilities
from .push import clean_server
from .activity import call_service
from .auth import ws_adults_only

URL_PATH = "hearth"
STATIC_URL = "/hearth_static"
FRONTEND = Path(__file__).parent / "frontend"
CARD = "hearth-family-card.js"
ROLES = ("kid", "adult")

# Integrations whose entities Hearth knows how to read or hold, offered first on the page
SCREEN_TIME_PLATFORMS = ("familylink", "microsoft_family_safety", NINTENDO_DOMAIN, "xbox")
# The parental controls Hearth works through, as the page names them
PARENTAL_CONTROLS = (
    ("familylink", "Family Link"),
    ("microsoft_family_safety", "Microsoft Family Safety"),
    (NINTENDO_DOMAIN, "Nintendo Switch"),
)


def _hub(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


async def async_register_panel(hass: HomeAssistant) -> None:
    """The sidebar entry, and the page's script (its version in the URL, so a new one isn't cached). Not without
    Home Assistant's frontend (a test, or a headless install): the WebSocket commands still work."""
    if "frontend" not in hass.config.components or hass.data.get(f"{DOMAIN}_panel"):
        return
    script = FRONTEND / "hearth-panel.js"
    version = int(script.stat().st_mtime) if script.exists() else 0
    if not hass.data.get(f"{DOMAIN}_static"):
        await hass.http.async_register_static_paths([StaticPathConfig(STATIC_URL, str(FRONTEND), False)])
        hass.data[f"{DOMAIN}_static"] = True
    async_register_card(hass)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=URL_PATH,
        webcomponent_name="hearth-panel",
        module_url=f"{STATIC_URL}/hearth-panel.js?v={version}",
        sidebar_title="Hearth",
        sidebar_icon="mdi:fireplace",
        # Every adult (each command checks), and a kid's login sees "Hearth is for adults"
        require_admin=False,
        config={},
    )
    hass.data[f"{DOMAIN}_panel"] = True


@callback
def async_register_card(hass: HomeAssistant) -> None:
    """The family card (frontend/hearth-family-card.js) on every dashboard, once per run (it stays through a reload,
    like the static path): its file date in the URL, so a changed card is fetched after the next restart."""
    if hass.data.get(f"{DOMAIN}_card"):
        return
    card = FRONTEND / CARD
    version = int(card.stat().st_mtime) if card.exists() else 0
    add_extra_js_url(hass, f"{STATIC_URL}/{CARD}?v={version}")
    hass.data[f"{DOMAIN}_card"] = True


@callback
def async_remove_panel(hass: HomeAssistant) -> None:
    if "frontend" in hass.config.components:
        frontend.async_remove_panel(hass, URL_PATH, warn_if_unknown=False)
    hass.data.pop(f"{DOMAIN}_panel", None)


def _entity_choices(hass: HomeAssistant) -> dict[str, list[dict[str, Any]]]:
    """Entities the page offers for sources, locks and other parental controls, by what they're likely for."""
    registry = er.async_get(hass)
    out: dict[str, list[dict[str, Any]]] = {"screen_time": [], "locks": [], "family_link": [], "family_safety": []}
    out["nintendo"] = []
    out["app_lists"] = []
    out["media_player"] = []
    out["nintendo_playing"] = []
    # Each Switch's players (their used screen time), with the Switch's limit entity the page picks by
    out["nintendo_players"] = []
    switch_of_device: dict[str | None, str] = {}
    # Family Link's location trackers only (a router's or Wi-Fi tracker is never a place's source)
    out["location"] = []
    for entry in registry.entities.values():
        if entry.disabled_by is not None:
            continue
        state = hass.states.get(entry.entity_id)
        name = state.name if state else (entry.name or entry.original_name or entry.entity_id)
        item = {"entity_id": entry.entity_id, "name": name, "platform": entry.platform}
        eid = entry.entity_id
        unit = state.attributes.get("unit_of_measurement") if state else None
        if entry.domain == "sensor" and (
            entry.platform in SCREEN_TIME_PLATFORMS or (state and state.attributes.get("device_class") == "duration")
        ):
            if unit in ("s", "min", "h", "d") or "screen" in eid or "playing" in eid:
                out["screen_time"].append(item)
        if entry.domain in ("binary_sensor", "switch", "input_boolean") and (
            "bedtime" in eid or "school_time" in eid or "downtime" in eid
        ):
            out["locks"].append(item)
        if entry.platform == "familylink":
            out["family_link"].append(item)
            if entry.domain == "sensor" and ("allowed" in eid or "apps" in eid):
                out["app_lists"].append(item)
        if entry.platform == "microsoft_family_safety" and entry.domain == "sensor":
            out["family_safety"].append(item)
        if entry.platform == NINTENDO_DOMAIN and entry.domain == "number":
            out["nintendo"].append(item)
        if entry.domain == "binary_sensor" and (entry.platform == NINTENDO_DOMAIN or "playing" in eid or "presence" in eid):
            out["nintendo_playing"].append(item)
        if entry.domain == "media_player":
            out["media_player"].append(item)
        if entry.platform == NINTENDO_DOMAIN and entry.domain == "number" and entry.unique_id.endswith(
            f"_{nintendo.LIMIT}"
        ):
            switch_of_device[entry.device_id] = entry.entity_id
        if entry.domain == "device_tracker" and entry.platform == "familylink":
            out["location"].append(item)
    for player in players(hass):
        state = hass.states.get(player["entity_id"])
        out["nintendo_players"].append(
            {
                "entity_id": player["entity_id"],
                "name": state.name if state else player["nickname"] or player["entity_id"],
                "platform": NINTENDO_DOMAIN,
                "nickname": player["nickname"],
                "switch": switch_of_device.get(player["device_id"]),
            }
        )
    for found in out.values():
        found.sort(key=lambda i: i["name"].lower())
    return out


def _parental_controls(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Each parental control integration that's installed, and whether it works now: its entries' states (loaded, a
    failed setup, waiting to retry) and, for Family Safety, its Connection sensor (connected, degraded, disconnected)
    and what Hearth does with less on the version installed (reduced: fs_capabilities.py). The page tells a parent
    when one needs them, as the integrations' own dashboards do."""
    registry = er.async_get(hass)
    found = []
    for domain, name in PARENTAL_CONTROLS:
        entries = hass.config_entries.async_entries(domain)
        if not entries:
            continue
        row: dict[str, Any] = {
            "domain": domain,
            "name": name,
            "entries": [
                {"entry_id": e.entry_id, "title": e.title, "state": e.state.value, "reason": e.reason}
                for e in entries
            ],
        }
        connection = next(
            (
                e.entity_id
                for e in registry.entities.values()
                if e.platform == domain and e.domain == "sensor" and e.entity_id.endswith("_connection")
            ),
            None,
        )
        if connection is not None and (state := hass.states.get(connection)) is not None:
            row["connection"] = {
                "entity_id": connection,
                "state": state.state,
                "reauth_required": bool(state.attributes.get("reauth_required")),
            }
        if domain == FS_DOMAIN:
            row["reduced"] = fs_capabilities.reduced(fs_capabilities.capabilities(hass))
        found.append(row)
    return found


def _screen_time_sensors(hass: HomeAssistant, hub) -> dict[str, str]:
    """{person: entity id} of each person's Screen time today sensor (sensor.py's PersonScreenTime), by unique id."""
    registry = er.async_get(hass)
    found = {}
    for person in hub.household.people():
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{hub.entry.entry_id}_{person}_screen_time_today")
        if entity_id is not None:
            found[person] = entity_id
    return found


def _panel_hellos(hass: HomeAssistant, hub) -> dict[str, Any]:
    panels = getattr(hub, "glint_panel", None)
    if panels is None or not panels.waiting_hellos():
        return {"panel_hellos": [], "panels_offline": [], "areas": []}
    return {
        "panel_hellos": panels.waiting_hellos(),
        "panels_offline": panels.offline_panels(),
        "areas": sorted(
            ({"id": a.id, "name": a.name} for a in ar.async_get(hass).async_list_areas()), key=lambda a: a["name"].lower()
        ),
    }


def config_document(hass: HomeAssistant, hub) -> dict[str, Any]:
    """Everything the page sets, as it's set now."""
    household = hub.household
    options = hub.entry.options
    persons = sorted(
        ({"id": s.entity_id, "name": s.name} for s in hass.states.async_all("person")), key=lambda p: p["name"].lower()
    )
    roles: dict[str, str] = dict(options.get(CONF_ROLES, {}))
    kids = [p for p, r in roles.items() if r == "kid"]
    budgets = {
        person: {
            group.id: {
                "school": household.limits.budget(person, group.id, SCHOOL_DAY),
                "other": household.limits.budget(person, group.id, OTHER_DAY),
            }
            for group in household.groups
        }
        for person in sorted(set(kids) | set(household.people()))
    }
    membership = household.membership()
    groups = [
        {
            "id": g.id,
            "name": g.name,
            "builtin": g.builtin,
            "in_all": g.in_all,
            # The Accessibility pool: never paused, so no budget to set
            "never_held": never_held_group(g),
            # System screens: never screen time, whatever the options say
            "never_counted": never_counted_group(g),
            "apps": [] if g.id == ALL else household._group_apps(g, membership, with_fs=True),
            "added_apps": list(options.get(CONF_GROUP_APPS, {}).get(g.id, [])),
        }
        for g in household.groups
    ]
    devices = [
        {
            "id": device_id,
            "name": device.get("name"),
            "kind": device.get(CONF_KIND),
            "person": device.get(CONF_PERSON),
            "connected": hub.connected(device_id),
            # Contract 3 (client.py): the client locked at pairing, the one it reports now (with its version), and its
            # checks as given, Hearth's client check after them
            "client": device.get(CONF_CLIENT),
            "client_reported": (hub.state(device_id).status or {}).get("client"),
            "checks": hub.checks(device_id),
        }
        for device_id, device in sorted(hub.devices.items())
    ]
    pairings = [
        {
            "pairing_id": p.pairing_id,
            "name": p.name,
            "kind": p.kind,
            "code": p.code,
            "expires": p.expires.isoformat(),
            # The client the adult approves along with the device (locked when they do)
            "client": locked(p.client),
            # Who the phone says it's for (untrusted), and the household's person of that name (the one to choose)
            "for_name": p.for_name,
            "for_role": p.for_role,
            "for_person": p.for_person,
        }
        for p in hub.pending_pairings()
    ]
    return {
        "title": hub.entry.title,
        "persons": persons,
        "roles": roles,
        "profiles": dict(options.get(CONF_PROFILES, {})),
        "seen_profiles": household.seen_profiles(),
        "devices": devices,
        "pairings": pairings,
        # Glint Panels waiting after their hello (no room, or a login that can't approve one): each needs a room, and
        # may take the place of a panel that isn't connected (glint_panel/)
        **_panel_hellos(hass, hub),
        # People who signed in from a phone, that Hearth asks the administrators about (adult_offer.py)
        "adult_offers": hub.adult_offers.open_offers(),
        "groups": groups,
        "builtin_groups": [g.id for g in BUILTIN_GROUPS],
        "budgets": budgets,
        "sources": list(options.get(CONF_SOURCES, [])),
        "titles": list(options.get(CONF_TITLES, [])),
        "locks": list(options.get(CONF_LOCKS, [])),
        "enforce": list(options.get(CONF_ENFORCE, [])),
        # Family Link's daily limit as a backstop (backstop.py): on by default, its margin in minutes
        "fl_backstop": bool(options.get(CONF_FL_BACKSTOP, True)),
        "fl_backstop_margin": int(options.get(CONF_FL_BACKSTOP_MARGIN, BACKSTOP_MARGIN)),
        # Where each of today's changes came from (bonus time, raised limits, Unlimited, Pause screens), by person
        "origins": {p: household.origins_of(p) for p in household.people()},
        "platforms": list(PLATFORMS),
        "outside_all": list(options.get(CONF_OUTSIDE_ALL, [])),
        "inside_all": list(options.get(CONF_INSIDE_ALL, [])),
        "default_outside_all": sorted(DEFAULT_OUTSIDE_ALL),
        "app_groups": dict(options.get(CONF_APP_GROUPS, {})),
        "media_players": dict(options.get(CONF_MEDIA_PLAYERS, {})),
        # Where play is (play_area.py): a Switch's dock signal, a live source's console
        "play_areas": play_areas(options),
        **(overview := household.apps_overview()),
        # What's kept for each client (client_settings.py): {client: {"count", "bytes"}}, never the contents
        "client_settings": hub.client_settings.summary(),
        # App categories (categories.py): store lookups and the AI Task entity, how the apps are known (a count per
        # source), the values an adult may pick, and what each value goes to here
        "categories": {
            **household.categories_book.page(a["package"] for a in overview["apps"]),
            "pools": household.pools(),
            "own_pools": dict(options.get(CONF_CATEGORY_POOLS) or {}),
            "values": [*DETAIL_VALUES, *CATEGORY_VALUES],
            "labels": {value: props["label"] for value, props in BUILTIN_VALUES.items()},
            "category_choices": list(KNOWN_CATEGORIES),
            "detail_choices": {detail: parent for detail, parent in DETAILS.items()},
            "ai_entities": sorted(s.entity_id for s in hass.states.async_all("ai_task")),
        },
        # Voice assistants may use Hearth (llm_api.py): off unless chosen
        "voice_assistants": bool(options.get(CONF_VOICE_ASSISTANTS)),
        # Hearth's app blocks (app_blocks.py): the browser rule, the supported browsers, each kid's blocks and web filter
        "app_blocks": household.blocks.page(),
        # The apps Hearth keeps Always allowed in Family Link, and the bedtime setting (always_allowed.py)
        "always_allowed": household.always.page(),
        # Hearth's own app limits, each kid's, with today's minutes (app_limits.py)
        "app_limits": household.app_limits.page(),
        # The household's linked apps in use, and "Same app?" suggestions (app_limits.py)
        "app_links": household.app_links.page(),
        "push_server": options.get(CONF_PUSH_SERVER),
        "parent_pins": sorted(parent_pin.stored_pins(options)),
        "school_days": dict(options.get(CONF_SCHOOL_DAYS) or {}),
        "app_watch": list(options.get(CONF_APP_WATCH, [])),
        "ask_notify": options.get(CONF_ASK_NOTIFY),
        # Each adult's phones, and whether they get requests (and open hearth://ask/<id> on Android)
        "ask_phones": phones.page_view(hass, options),
        # Which kids' suggestions also go to the adults' phones, and the amount each offers (suggest_push.py)
        "suggest_push": suggest_pairs(options),
        "notify_services": sorted(
            f"notify.{name}" for name in hass.services.async_services().get("notify", {}) if name.startswith("mobile_app_")
        ),
        "known_apps": household.known_apps(),
        "choices": _entity_choices(hass),
        # Configure > Places, the zones to pick from, and where each kid is now (a place's name, never coordinates)
        "places": dict(options.get(CONF_PLACES) or {}),
        "zones": sorted(
            ({"entity_id": s.entity_id, "name": s.name} for s in hass.states.async_all("zone")),
            key=lambda z: z["name"].lower(),
        ),
        "places_now": {person: household.places.page(person) for person in household.places.people()},
        # Messages when away from adults (presence_rules.py): on or off, the apps added per kid, and each kid's
        # Messaging apps to add from
        "away_messages": household.away.enabled(),
        "away_messages_apps": {person: household.away.added(person) for person in household.places.people()},
        "away_messages_choices": {person: household.away.choices(person) for person in household.places.people()},
        # The text app Hearth found for each kid ({package, name}), so the page can say which one it is
        "away_messages_text_app": {person: household.away.text_app_view(person) for person in household.places.people()},
        # Each person's Screen time today sensor, whose hourly statistics draw Today's hour-by-hour chart
        "screen_time_sensors": _screen_time_sensors(hass, hub),
        # What the installed integrations can do, found now: the page offers only those (nintendo.py)
        "capabilities": {
            "nintendo": nintendo.capabilities(hass),
            # The Family Safety version's features (today_only, hold_attributes, ...): fs_capabilities.py
            "family_safety": fs_capabilities.capabilities(hass),
            # Family Link's bedtime: weekly slots, and tonight-only overrides (bedtime_sync.py)
            "family_link": fl_capabilities(hass),
        },
        "parental_controls": _parental_controls(hass),
    }


def _unique_keys(favorites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = [f["key"] for f in favorites]
    if len(set(keys)) != len(keys):
        raise vol.Invalid("Each favorite place needs its own key")
    return favorites


def _raise(message: str):
    raise vol.Invalid(message)


def _one_pair_each(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A suggest_push list: each kid and group (or device) once."""
    keys = [(p["person"], p.get("device") or p.get("group")) for p in found]
    if len(set(keys)) != len(keys):
        raise vol.Invalid("Each kid and group is listed once")
    return found


# A pushed pair: a kid's group or one device of theirs (a target id), and maybe the amount it offers
_SUGGEST_PAIR = vol.All(
    vol.Schema(
        {
            vol.Required("person"): cv.entity_domain("person"),
            vol.Exclusive("group", "what"): vol.All(cv.string, vol.Match(r"^[a-z0-9_]{1,64}$")),
            vol.Exclusive("device", "what"): vol.All(cv.string, vol.Length(min=1, max=200)),
            vol.Optional("minutes"): vol.In(AMOUNTS),
        }
    ),
    lambda pair: pair if ("group" in pair) != ("device" in pair) else _raise("A group or a device"),
)


# What the page may write to the options, each checked as the Configure menu would leave it
_PERSON = cv.entity_domain("person")
_ID = vol.All(cv.string, vol.Match(r"^[a-z0-9_]{1,64}$"))
OPTION_SCHEMAS: dict[str, Any] = {
    CONF_ROLES: vol.Schema({_PERSON: vol.In(ROLES)}),
    CONF_PROFILES: vol.Schema({vol.Match(OPTION_KEY): _PERSON}),
    CONF_GROUPS: [
        vol.Schema({vol.Required("id"): _ID, vol.Required("name"): cv.string, "apps": [cv.string], "category": cv.string})
    ],
    CONF_GROUP_APPS: vol.Schema({_ID: [cv.string]}),
    CONF_OUTSIDE_ALL: [_ID],
    CONF_CATEGORY_POOLS: vol.Schema({vol.In((*DETAIL_VALUES, *CATEGORY_VALUES)): vol.Any(OTHER, _ID)}),
    CONF_CATEGORY_LOOKUP: bool,
    CONF_CATEGORY_AI: vol.Any(AI_DEFAULT, AI_OFF, cv.entity_domain("ai_task")),
    CONF_VOICE_ASSISTANTS: bool,
    # Messages when away from adults (presence_rules.py): on by default, and the apps added for each kid
    CONF_AWAY_MESSAGES: bool,
    CONF_AWAY_MESSAGES_APPS: vol.Schema(
        {_PERSON: vol.All([vol.All(cv.string, vol.Length(min=3, max=200))], vol.Length(max=AWAY_MAX_APPS))}
    ),
    CONF_BLOCK_UNSUPPORTED_BROWSERS: bool,
    # Block AI companion apps (app_blocks.py): on unless turned off
    CONF_BLOCK_AI_COMPANIONS: bool,
    # Apps kept Always allowed in Family Link (always_allowed.py): package -> "kids" or the kids it's kept for
    CONF_ALWAYS_ALLOWED: vol.All(
        vol.Schema({vol.All(cv.string, vol.Match(r"^[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+$")): vol.Any(EVERY_KID, [_PERSON])}),
        vol.Length(max=ALWAYS_MAX_APPS),
    ),
    # ... and the kids' "Allow apps with unlimited time during downtime" kept on for them: off unless chosen
    CONF_ALWAYS_ALLOWED_BEDTIME: bool,
    # Family Link's daily limit as a backstop (backstop.py)
    CONF_FL_BACKSTOP: bool,
    CONF_FL_BACKSTOP_MARGIN: vol.All(vol.Coerce(int), vol.Range(min=0, max=240)),
    CONF_SOURCES: [
        vol.Schema(
            {
                vol.Required("id"): _ID,
                vol.Required("entity_id"): cv.entity_id,
                vol.Required("person"): _PERSON,
                vol.Optional("name"): cv.string,
                vol.Optional("live"): bool,
                vol.Optional("same_as"): vol.Any(None, cv.string),
                vol.Optional("group"): vol.Any(None, _ID),
                # A companion app's Last used app: now playing only while [screen] (its Interactive sensor) is on
                vol.Optional("phone_app"): bool,
                vol.Optional("screen"): vol.Any(None, cv.entity_domain("binary_sensor")),
            }
        )
    ],
    CONF_TITLES: [vol.Schema({vol.Required("id"): _ID, vol.Required("name"): cv.string, "matches": [cv.string]})],
    CONF_LOCKS: [vol.Schema({vol.Required("entity_id"): cv.entity_id, vol.Required("person"): _PERSON})],
    CONF_ENFORCE: [
        vol.Schema(
            {
                vol.Required("kind"): vol.In((FAMILY_LINK, FAMILY_SAFETY, NINTENDO)),
                vol.Required("person"): _PERSON,
                vol.Required("entity_id"): cv.entity_id,
                vol.Optional("groups"): [_ID],
                vol.Optional("platforms"): [vol.In(PLATFORMS)],
                vol.Optional("playing"): [cv.entity_id],
                # A shared Switch: the person's player's minutes (switch_play.py), and how long growth says "playing"
                vol.Optional("player"): [cv.entity_id],
                vol.Optional("window"): vol.All(int, vol.Range(min=WINDOW_MIN, max=WINDOW_MAX)),
                vol.Optional("school_time_apps"): [cv.string],
            }
        )
    ],
    CONF_SCHOOL_DAYS: vol.Schema({cv.string: vol.Any(None, cv.string)}),
    CONF_APP_WATCH: [cv.entity_id],
    CONF_APP_GROUPS: vol.Schema({cv.string: vol.Any(OTHER, _ID)}),
    CONF_INSIDE_ALL: [_ID],
    CONF_MEDIA_PLAYERS: vol.Schema({cv.string: cv.entity_domain("media_player")}),
    CONF_PLAY_AREAS: PLAY_AREAS_SCHEMA,
    CONF_ASK_NOTIFY: vol.Any(None, cv.string),
    phones.CONF_ASK_NOTIFY_OFF: [_PERSON],
    phones.CONF_ASK_DEEP_LINK: [_PERSON],
    CONF_PUSH_SERVER: clean_server,
    CONF_SUGGEST_PUSH: vol.All([_SUGGEST_PAIR], vol.Length(max=200), _one_pair_each),
    CONF_PLACES: vol.Schema(
        {
            vol.Optional(SCHOOLS): vol.Schema({_PERSON: cv.entity_domain("zone")}),
            vol.Optional(TRACKERS): vol.Schema({_PERSON: cv.entity_domain("device_tracker")}),
            vol.Optional(FAVORITES): vol.All(
                [
                    vol.Schema(
                        {
                            vol.Required("key"): vol.All(_ID, vol.NotIn(RESERVED)),
                            vol.Required("zone"): cv.entity_domain("zone"),
                            vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=MAX_NAME)),
                        }
                    )
                ],
                vol.Length(max=MAX_FAVORITES),
                _unique_keys,
            ),
        }
    ),
}

# The settings that wire Hearth to the house (who is who, which devices and integrations count, where phones and
# notices go): an administrator's. Every other key is a parent's, so any adult on Hearth's page may set it.
ADMIN_KEYS = frozenset(
    {
        CONF_ROLES,
        CONF_PROFILES,
        CONF_SOURCES,
        CONF_LOCKS,
        CONF_ENFORCE,
        CONF_APP_WATCH,
        CONF_MEDIA_PLAYERS,
        CONF_PLAY_AREAS,
        CONF_ASK_NOTIFY,
        CONF_PUSH_SERVER,
        CONF_PLACES,
        CONF_CATEGORY_LOOKUP,
        CONF_CATEGORY_AI,
        CONF_VOICE_ASSISTANTS,
    }
)


@ws_adults_only
@websocket_api.websocket_command({vol.Required("type"): "hearth/config"})
@callback
def ws_config(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    admin = bool(connection.user and connection.user.is_admin)
    connection.send_result(
        msg["id"], {**config_document(hass, hub), "admin": admin, "admin_keys": sorted(ADMIN_KEYS)}
    )


@ws_adults_only
@websocket_api.websocket_command(
    {vol.Required("type"): "hearth/config/set", vol.Required("key"): vol.In(tuple(OPTION_SCHEMAS)), "value": object}
)
@callback
def ws_config_set(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """One setting; the entry reloads with it, as after the Configure menu."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    key = msg["key"]
    if key in ADMIN_KEYS and not connection.user.is_admin:
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "An administrator changes this")
        return
    try:
        # vol.Schema: a list ([_PERSON]) is a schema too, but not a callable
        value = vol.Schema(OPTION_SCHEMAS[key])(msg.get("value"))
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    options = {**hub.entry.options, key: value}
    if key == CONF_GROUPS:
        # A pool's category (the Video pool retire_video kept) stays when the page sends the pool without it
        categories = {g["id"]: g["category"] for g in hub.entry.options.get(CONF_GROUPS, []) if g.get("category")}
        options[CONF_GROUPS] = [
            {**g, "category": categories[g["id"]]} if g["id"] in categories and "category" not in g else g
            for g in options[CONF_GROUPS]
        ]
    if key in (CONF_GROUPS, CONF_GROUP_APPS):
        # An app is in one pool: one just put in a pool's list leaves the others
        options = one_pool_per_app(hub.entry.options, options)
    if key == CONF_SUGGEST_PUSH:
        # The older offer_more (moved into suggest_push when the household loads) mustn't come back with it
        options.pop(CONF_OFFER_MORE, None)
    hass.config_entries.async_update_entry(hub.entry, options=options)
    connection.send_result(msg["id"])


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/apps/category",
        vol.Required("app"): vol.All(cv.string, vol.Length(min=1, max=200)),
        # A category, "none" (none of Hearth's kinds) or "auto" (take the adult's answer back)
        vol.Required("category"): vol.In((*KNOWN_CATEGORIES, "none", "auto")),
        vol.Optional("detail"): vol.Any(None, vol.In(tuple(DETAILS))),
    }
)
@callback
def ws_app_category(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """An adult says what an app is (categories.py: their override wins over the starter list, a store and an AI),
    or takes that back. The entry reloads with it, as after any setting."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    category = msg["category"]
    if category == "auto":
        hub.household.categorize_app(msg["app"], None, None, clear=True)
    else:
        hub.household.categorize_app(msg["app"], None if category == "none" else category, msg.get("detail"))
    connection.send_result(msg["id"])


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/budget",
        vol.Required("person"): _PERSON,
        vol.Required("group"): _ID,
        vol.Required("days"): vol.In(("both", "school_days", "other_days")),
        vol.Required("minutes"): vol.Any(None, vol.All(int, vol.Range(min=0, max=1440))),
    }
)
@callback
def ws_budget(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """A person's budget for a group (null: no limit), for school days, other days or both."""
    hub = _hub(hass)
    if hub is None or hub.household.group(msg["group"]) is None:
        connection.send_error(msg["id"], "not_found", "No such group")
        return
    kinds = {"both": (SCHOOL_DAY, OTHER_DAY), "school_days": (SCHOOL_DAY,), "other_days": (OTHER_DAY,)}[msg["days"]]
    for kind in kinds:
        hub.household.set_budget(msg["person"], msg["group"], kind, msg["minutes"])
    connection.send_result(msg["id"])


async def async_answer_pairing(
    hass: HomeAssistant, hub, pairing_id: str, answer: str, person: str | None, area_id: str | None = None
) -> bool:
    """Approves (as [person], for a phone; in [area_id], for a Glint Panel) or denies a device waiting to pair; its
    notifications and its discovered device in Settings > Devices & services go. False when it's gone (expired or
    answered)."""
    pairing = hub.pairing(pairing_id) if hub else None
    if pairing is None or pairing.secret is not None or pairing.denied:
        return False
    if answer == "deny":
        hub.deny(pairing_id)
    elif not await hub.async_approve(
        pairing_id, person if pairing.kind == KIND_MOBILE else None, area_id if pairing.kind == KIND_PANEL else None
    ):
        return False
    clear_pairing(hass, pairing_id)
    for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN):
        if flow.get("context", {}).get("unique_id") == pairing.device_id or (
            flow.get("context", {}).get("title_placeholders", {}).get("name") == pairing.name
        ):
            hass.config_entries.flow.async_abort(flow["flow_id"])
    return True


# A user who isn't an administrator gets this many wrong pairing codes in PAIR_TRIES_WINDOW, then waits
MAX_PAIR_TRIES = 5
PAIR_TRIES_WINDOW = timedelta(minutes=10)


def _own_person(hass: HomeAssistant, user_id: str) -> str | None:
    return next(
        (s.entity_id for s in hass.states.async_all("person") if s.attributes.get("user_id") == user_id), None
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/pairing",
        vol.Optional("pairing_id"): cv.string,
        vol.Required("answer"): vol.In(("approve", "deny")),
        vol.Optional("person"): vol.Any(None, _PERSON),
        # The code the device shows: what someone who isn't an administrator gives
        vol.Optional("code"): vol.All(cv.string, vol.Match(r"^\d{6}$")),
        # A Glint Panel's room (optional)
        vol.Optional("area_id"): vol.Any(None, cv.string),
    }
)
@websocket_api.async_response
async def ws_pairing(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Approves or denies a device waiting to pair. An administrator, from Hearth's page (they checked the code
    there): by its pairing_id, as the person they chose. An adult on Hearth's page who isn't an administrator: only a
    phone, only as themselves, and only with the code it shows (pairing_id optional), which pairs it at once; a wrong
    code counts, and too many wait. Anyone else (a kid, a user who isn't a Hearth adult) is refused: the
    administrators got a notice with Approve and Deny when the phone asked."""
    hub = _hub(hass)
    user = connection.user
    if user.is_admin:
        if not msg.get("pairing_id"):
            connection.send_error(msg["id"], "invalid_format", "Which device: give its pairing_id")
            return
        if not await async_answer_pairing(
            hass, hub, msg["pairing_id"], msg["answer"], msg.get("person"), msg.get("area_id")
        ):
            connection.send_error(msg["id"], "expired", "That request has expired")
            return
        connection.send_result(msg["id"])
        return
    person = _own_person(hass, user.id)
    if hub is None or person is None or hub.entry.options.get(CONF_ROLES, {}).get(person) != "adult":
        connection.send_error(
            msg["id"], "unauthorized",
            "Only an adult in Hearth confirms their own phone: an administrator approves the others",
        )
        return
    now = dt_util.utcnow()
    tries = hass.data.setdefault(f"{DOMAIN}_pair_tries", {})
    mine = [t for t in tries.get(user.id, []) if now - t < PAIR_TRIES_WINDOW]
    tries[user.id] = mine
    if len(mine) >= MAX_PAIR_TRIES:
        connection.send_error(msg["id"], "too_many_tries", "Too many wrong codes: try again in a few minutes")
        return
    code = msg.get("code") or ""
    waiting = [
        p for p in hub.pending_pairings()
        if p.kind == KIND_MOBILE and (not msg.get("pairing_id") or p.pairing_id == msg["pairing_id"])
    ]
    pairing = next((p for p in waiting if code and hmac.compare_digest(p.code, code)), None)
    if pairing is None:
        mine.append(now)
        connection.send_error(msg["id"], "wrong_code", "No phone waiting to pair shows that code")
        return
    # Their own phone only: one paired for someone else is an administrator's to pair again
    paired_for = (hub.devices.get(pairing.device_id) or {}).get(CONF_PERSON)
    if paired_for not in (None, person):
        connection.send_error(msg["id"], "unauthorized", "That phone is paired for someone else: an administrator can pair it")
        return
    if not await async_answer_pairing(hass, hub, pairing.pairing_id, msg["answer"], person):
        connection.send_error(msg["id"], "expired", "That request has expired")
        return
    connection.send_result(msg["id"], {"answer": msg["answer"], "person": person, "device_id": pairing.device_id})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/panel_hello",
        vol.Required("device_id"): cv.string,
        vol.Required("answer"): vol.In(("approve", "deny")),
        # The room (required to approve), and the panel that isn't connected whose place it takes (none: a new panel)
        vol.Optional("area_id"): vol.Any(None, cv.string),
        vol.Optional("replaces"): vol.Any(None, cv.string),
    }
)
@callback
def ws_panel_hello(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """An administrator approves (with a room) or refuses a Glint Panel waiting after its hello, from Hearth's page."""
    hub = _hub(hass)
    panels = getattr(hub, "glint_panel", None) if hub is not None else None
    if panels is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    if msg["answer"] == "deny":
        done = panels.deny_hello(msg["device_id"])
    elif not msg.get("area_id"):
        connection.send_error(msg["id"], "invalid_format", "Pick the panel's room")
        return
    else:
        done = panels.approve_hello(msg["device_id"], msg["area_id"], msg.get("replaces") or None)
    if not done:
        connection.send_error(msg["id"], "expired", "That panel isn't waiting, or that room or panel is gone")
        return
    connection.send_result(msg["id"])


def async_register_pairing_service(hass: HomeAssistant) -> None:
    """hearth.pairing_answer {pairing_id, answer: approve | deny, person?}: an administrator's Approve or Deny, from
    the notification on their phone (attention.py runs it as them). Administrators only: an automation, or anyone
    else, is refused."""

    async def pairing_answer(call: ServiceCall) -> ServiceResponse:
        user = await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)
        if not await async_answer_pairing(
            hass, _hub(hass), call.data["pairing_id"], call.data["answer"], call.data.get("person"),
            call.data.get("area_id"),
        ):
            raise ServiceValidationError("That request has expired or was answered")
        return {"answer": call.data["answer"]}

    hass.services.async_register(
        DOMAIN,
        "pairing_answer",
        pairing_answer,
        schema=vol.Schema(
            {
                vol.Required("pairing_id"): cv.string,
                vol.Required("answer"): vol.In(("approve", "deny")),
                vol.Optional("person"): vol.Any(None, _PERSON),
                vol.Optional("area_id"): vol.Any(None, cv.string),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


def async_register_play_area_service(hass: HomeAssistant) -> None:
    """hearth.set_play_area: a Switch's dock signal ({switch, dock, above?, area_id?}), a live source's console
    ({source, console}) or an Xbox's TV signal ({xbox, tv, above?}: never a Google TV puck), replacing that Switch's,
    source's or Xbox's; with remove, taken out (play_area.py). Administrators only."""

    async def set_play_area(call: ServiceCall) -> ServiceResponse:
        user = await hass.auth.async_get_user(call.context.user_id) if call.context.user_id else None
        if user is None or not user.is_admin:
            raise Unauthorized(context=call.context)
        hub = _hub(hass)
        if hub is None:
            raise ServiceValidationError("Hearth isn't set up")
        data = call.data
        given = [name for name in PLAY_AREA_KEYS if name in data]
        if len(given) != 1:
            raise ServiceValidationError("A switch, a source or an xbox")
        key = given[0]
        kept = [e for e in play_areas(hub.entry.options) if e.get(key) != data[key]]
        if not data.get("remove"):
            if key == "switch":
                fields = ("switch", "dock", "above", "area_id")
            elif key == "xbox":
                fields = ("xbox", "tv", "above")
                # A puck reads off while the set shows the Xbox's input: it would turn the console off mid-game
                if data.get("tv") and is_puck(hass, dict(hub.entry.options), data["tv"]):
                    raise ServiceValidationError(
                        "That is a Google TV device on one of the TV's inputs: it reads off while the TV shows the "
                        "Xbox. Use the TV set's own entity, or a power sensor of its plug"
                    )
            else:
                fields = ("source", "console")
            entry = {name: data[name] for name in fields if data.get(name) is not None}
            try:
                kept = PLAY_AREAS_SCHEMA([*kept, entry])
            except vol.Invalid as err:
                raise ServiceValidationError(str(err)) from err
        hass.config_entries.async_update_entry(hub.entry, options={**hub.entry.options, CONF_PLAY_AREAS: kept})
        return {"play_areas": kept}

    hass.services.async_register(
        DOMAIN,
        "set_play_area",
        set_play_area,
        schema=vol.Schema(
            {
                vol.Optional("switch"): cv.entity_id,
                vol.Optional("dock"): cv.entity_id,
                vol.Optional("above"): vol.Coerce(float),
                vol.Optional("area_id"): cv.string,
                vol.Optional("source"): cv.string,
                vol.Optional("console"): cv.entity_domain("media_player"),
                vol.Optional("xbox"): cv.entity_domain("media_player"),
                vol.Optional("tv"): cv.entity_id,
                vol.Optional("remove", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/parent_pin",
        vol.Required("person"): _PERSON,
        vol.Optional("pin"): vol.Any(None, cv.string),
    }
)
@websocket_api.async_response
async def ws_parent_pin(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Sets an adult's parent PIN (4 digits), or removes it (no pin). Kept as a hash only. An administrator sets
    anyone's; another adult only their own."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    if not connection.user.is_admin and _own_person(hass, connection.user.id) != msg["person"]:
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "An administrator sets someone else's PIN")
        return
    pins = parent_pin.stored_pins(hub.entry.options)
    pin = msg.get("pin")
    if pin is not None and hub.entry.options.get(CONF_ROLES, {}).get(msg["person"]) != "adult":
        connection.send_error(msg["id"], "not_adult", "Mark them as an adult first")
        return
    if pin is None:
        pins.pop(msg["person"], None)
    elif not parent_pin.PIN.match(pin):
        connection.send_error(msg["id"], "bad_pin", "Give 4 digits")
        return
    else:
        pins[msg["person"]] = await hass.async_add_executor_job(parent_pin.make, pin)
    hass.config_entries.async_update_entry(
        hub.entry, options={**hub.entry.options, parent_pin.CONF_PARENT_PINS: pins}
    )
    connection.send_result(msg["id"])


def _switch_or_error(hass: HomeAssistant, connection, msg: dict[str, Any], service: str) -> dict[str, Any] | None:
    """The kid's Switch the message names, when the Nintendo integration has [service]; else an error is sent."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return None
    if not hass.services.has_service(NINTENDO_DOMAIN, service):
        connection.send_error(msg["id"], "not_supported", "The installed Nintendo integration can't do that")
        return None
    switch = nintendo.switch_of(hub.household, msg["person"], msg["device_id"])
    if switch is None:
        connection.send_error(msg["id"], "not_found", "That isn't one of their Switches")
        return None
    return switch


async def _call_nintendo(
    hass: HomeAssistant, service: str, data: dict[str, Any], context: Any = None
) -> dict[str, Any] | None:
    responds = hass.services.supports_response(NINTENDO_DOMAIN, service) != SupportsResponse.NONE
    return await call_service(
        hass, NINTENDO_DOMAIN, service, data, blocking=True, context=context, return_response=responds
    )


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/nintendo/bonus",
        vol.Required("person"): _PERSON,
        vol.Required("device_id"): cv.string,
        vol.Required("minutes"): vol.All(
            int, vol.Any(nintendo.UNLIMITED, vol.All(int, vol.Range(min=nintendo.BONUS_MIN, max=1440)))
        ),
    }
)
@websocket_api.async_response
async def ws_nintendo_bonus(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Nintendo's own extra playing time on a kid's Switch (add_bonus_time), past the Switch's own limit. Not while
    Hearth holds the Switch: Hearth's extra time on it (hearth.add_bonus with its device) lets the hold go instead, and
    Nintendo's extra on a held Switch would read as a parent's change in the Nintendo app."""
    switch = _switch_or_error(hass, connection, msg, nintendo.ADD_BONUS)
    if switch is None:
        return
    if switch["held_by_hearth"]:
        connection.send_error(msg["id"], "held", "Hearth holds this Switch: give Hearth's extra time on it instead")
        return
    if switch.get("held_for_another"):
        connection.send_error(
            msg["id"], "held", "Hearth holds this Switch for another kid now: give extra time when it's let go"
        )
        return
    data = {"device_id": msg["device_id"], "bonus_time": msg["minutes"]}
    if not nintendo.accepts(hass, nintendo.ADD_BONUS, data):
        connection.send_error(
            msg["id"], "not_supported", "The installed Nintendo integration doesn't take that many minutes"
        )
        return
    try:
        response = await _call_nintendo(hass, nintendo.ADD_BONUS, data)
    except (HomeAssistantError, vol.Invalid) as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], response or {})


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/nintendo/bonus_cancel",
        vol.Required("person"): _PERSON,
        vol.Required("device_id"): cv.string,
    }
)
@websocket_api.async_response
async def ws_nintendo_bonus_cancel(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Cancels today's extra playing time on a kid's Switch (cancel_bonus_time, a patched Nintendo integration's)."""
    if _switch_or_error(hass, connection, msg, nintendo.CANCEL_BONUS) is None:
        return
    try:
        response = await _call_nintendo(hass, nintendo.CANCEL_BONUS, {"device_id": msg["device_id"]})
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], response or {})


@ws_adults_only
@websocket_api.websocket_command(
    {vol.Required("type"): "hearth/nintendo/apps", vol.Required("person"): _PERSON, vol.Required("device_id"): cv.string}
)
@websocket_api.async_response
async def ws_nintendo_apps(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The games on a kid's Switch and whether each is on its allow list (list_applications), by name."""
    if _switch_or_error(hass, connection, msg, nintendo.LIST_APPS) is None:
        return
    try:
        response = await _call_nintendo(hass, nintendo.LIST_APPS, {"device_id": msg["device_id"]})
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    apps = [
        {"application_id": a.get("application_id"), "name": a.get("name"), "allowed": bool(a.get("allowed"))}
        for a in (response or {}).get("applications") or []
        if isinstance(a, dict) and a.get("application_id")
    ]
    apps.sort(key=lambda a: str(a["name"] or a["application_id"]).casefold())
    connection.send_result(msg["id"], {"applications": apps})


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/nintendo/app_allowed",
        vol.Required("person"): _PERSON,
        vol.Required("device_id"): cv.string,
        vol.Required("application_id"): cv.string,
        vol.Required("allowed"): bool,
    }
)
@websocket_api.async_response
async def ws_nintendo_app_allowed(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Puts a game on a kid's Switch's allow list, or takes it off (set_app_allowed): an allowed game starts past the
    Switch's age rating restriction."""
    if _switch_or_error(hass, connection, msg, nintendo.SET_APP_ALLOWED) is None:
        return
    try:
        response = await set_switch_app_allowed(hass, msg["device_id"], msg["application_id"], msg["allowed"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], response or {})


async def set_switch_app_allowed(
    hass: HomeAssistant, device_id: str, application_id: str, allowed: bool, context: Any = None
) -> dict[str, Any] | None:
    """The one call behind the page's allow list and hearth.switch_allow_game: Nintendo's set_app_allowed for a
    Switch the caller already checked is the kid's (_switch_or_error, switch_of). Recorded in the action log, so
    outside_apps.py knows the change as Hearth's own."""
    data = {"device_id": device_id, "application_id": application_id, "allowed": allowed}
    return await _call_nintendo(hass, nintendo.SET_APP_ALLOWED, data, context)


@callback
def async_register_switch_allow_service(hass: HomeAssistant) -> None:
    """hearth.switch_allow_game (adults only): a game on a kid's Switch's allow list, or off it, so adults and agents
    never call nintendo_parental_controls directly. The Switch's own age-rating exception, unique to Nintendo: it
    starts the game whatever its rating, and gives no time."""
    from .auth import register_service

    async def switch_allow_game(call: ServiceCall) -> dict[str, Any]:
        hub = _hub(hass)
        if hub is None:
            raise ServiceValidationError("Hearth isn't set up")
        household = hub.household
        person = call.data["person"]
        if person not in household.blocks.kids():
            raise ServiceValidationError(f"Not one of the household's kids: {person}")
        if not hass.services.has_service(NINTENDO_DOMAIN, nintendo.SET_APP_ALLOWED):
            raise ServiceValidationError("The installed Nintendo integration can't change a Switch's allow list")
        switches = nintendo.switches(household, person)
        given = (call.data.get("device") or "").strip()
        if given:
            switch = nintendo.switch_of(household, person, given)
            if switch is None:
                raise ServiceValidationError("That isn't one of their Switches")
        elif len(switches) == 1:
            switch = switches[0]
        else:
            raise ServiceValidationError(
                "Give the Switch (its device id)" if switches else f"No Switch of {household.person_name(person)}'s"
            )
        game, name = await _switch_game(hass, switch["device_id"], call.data["game"].strip())
        allowed = call.data["allowed"]
        try:
            await set_switch_app_allowed(hass, switch["device_id"], game, allowed, call.context)
        except HomeAssistantError as err:
            raise ServiceValidationError(f"Nintendo didn't take it: {err}") from err
        return {
            "person": person, "device": switch["device_id"], "switch": switch["name"], "game": game, "name": name,
            "allowed": allowed,
        }

    register_service(
        hass, DOMAIN, "switch_allow_game", switch_allow_game,
        schema=vol.Schema(
            {
                vol.Required("person"): cv.entity_id,
                vol.Optional("device"): cv.string,
                vol.Required("game"): vol.All(cv.string, vol.Length(min=1, max=128)),
                vol.Optional("allowed", default=True): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


_SWITCH_GAME_ID = re.compile(r"^01[0-9A-Fa-f]{14}$")


async def _switch_game(hass: HomeAssistant, device_id: str, game: str) -> tuple[str, str | None]:
    """A game on the Switch, by its application id or its name (as the Switch's own list names it, the catalog's
    normalizer on both): (application id, name). A name that isn't one game of the list is refused."""
    from .categories import normalize_name

    listed: list[dict[str, Any]] = []
    if hass.services.has_service(NINTENDO_DOMAIN, nintendo.LIST_APPS):
        try:
            response = await _call_nintendo(hass, nintendo.LIST_APPS, {"device_id": device_id})
        except HomeAssistantError:
            response = None
        listed = [a for a in (response or {}).get("applications") or [] if isinstance(a, dict) and a.get("application_id")]
    by_id = next((a for a in listed if str(a["application_id"]).upper() == game.upper()), None)
    if by_id is not None:
        return str(by_id["application_id"]), by_id.get("name")
    if _SWITCH_GAME_ID.match(game):
        return game, None
    wanted = normalize_name(game)
    found = [a for a in listed if normalize_name(str(a.get("name") or "")) == wanted]
    if len(found) != 1:
        raise ServiceValidationError(
            f"No one game called {game} on that Switch" + ("" if listed else " (its games can't be read: give the id)")
        )
    return str(found[0]["application_id"]), found[0].get("name")


@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/nintendo/let_play",
        vol.Required("person"): _PERSON,
        vol.Required("device_id"): cv.string,
        vol.Optional("minutes", default=60): vol.All(int, vol.Range(min=0, max=240)),
        vol.Optional("for_person"): _PERSON,
    }
)
@callback
def ws_nintendo_let_play(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Let someone else play: Hearth's hold on a kid's shared Switch (caught playing out of time) lifted for some
    minutes (0: held again now), as hearth.let_someone_play."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    switch = nintendo.switch_of(hub.household, msg["person"], msg["device_id"])
    if switch is None or not switch["target"]:
        connection.send_error(msg["id"], "not_found", "Hearth doesn't hold that Switch for them")
        return
    try:
        result = hub.household.let_someone_play(
            switch["target"], msg["minutes"], msg.get("for_person"), connection.user.id if connection.user else None
        )
    except ValueError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], result)


@callback
def new_group_id(name: str, taken: set[str]) -> str:
    base = slug(name) or "group"
    group_id, n = base, 2
    while group_id in taken:
        group_id, n = f"{base}_{n}", n + 1
    return group_id


@callback
@ws_adults_only
@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/outside/answer",
        vol.Required("key"): cv.string,
        vol.Required("answer"): vol.In((outside_apps.UNDO, outside_apps.LEAVE)),
    }
)
@websocket_api.async_response
async def ws_outside_answer(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """An adult's answer to a change a parent made outside Hearth (Today's For you): undo it (the notice's button) or
    leave it. Answered once, from here or a phone."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    try:
        result = await hub.household.outside_apps.async_answer(
            msg["key"], msg["answer"], context=connection.context(msg)
        )
    except (ValueError, HomeAssistantError) as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], result)


def async_register_commands(hass: HomeAssistant) -> None:
    for command in (
        ws_config,
        ws_outside_answer,
        ws_config_set,
        ws_app_category,
        ws_budget,
        ws_pairing,
        ws_panel_hello,
        ws_parent_pin,
        ws_nintendo_bonus,
        ws_nintendo_bonus_cancel,
        ws_nintendo_apps,
        ws_nintendo_app_allowed,
        ws_nintendo_let_play,
    ):
        websocket_api.async_register_command(hass, command)
