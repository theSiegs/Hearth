"""Hearth: the household's Hearth devices (TVs, phones and tablets) in Home Assistant.

See docs/home-assistant-integration.md.
"""

from __future__ import annotations

import logging
from typing import Any

from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_STATE_CHANGED, Platform
from homeassistant.core import CoreState, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .entry_tasks import async_wait_for_entry_tasks
from .entry_tasks import entry_task
from .api import async_register_views, clear_removed, mark_removed
from .auth import from_here, is_adult_user, register_service
from .service_words import answered, words
from .websocket import async_register_commands
from .pause import async_load_pauses, end_app_pause, pausable, set_app_pause, set_pause
from .places import ARRIVE, LEAVE
from .bt_proxy import SIGNAL_BT_CAPABLE
from . import app_limits
from . import adult_offer, bt_proxy, client_settings_ws, glint_api, llm_api, notify_service, panel, suggest_push, todo_ws, weekly_ws
from . import act_as, glint_ask, kid_controls, mantel, tv_duck, voice_may
from .todos import migrated_options
from .categories import async_migrate_catalog
from .apps import ACTION_PREFIX
from .asks import ACTION_PREFIX as ASK_ACTION_PREFIX
from .commands import is_profile_id, what_to_play
from .const import (
    CAP_BT_PROXY,
    CAP_PLAY,
    CAP_PUSH,
    CONF_DEVICES,
    CONF_PROFILES,
    CONF_PUSH_TOPIC,
    CONF_ROLES,
    CONF_SHARE_APP_DATA,
    CONF_SHARE_APP_DATA_OLD,
    DOMAIN,
    KIND_TV,
)
from .profiles import ISSUE_PROFILE_KEYS, legacy_keys
from .push import new_topic
from .hub import HearthHub
from .entity import async_prune_group_entities
from .attention import ACT_PREFIX, ANSWER_PREFIX
from .bedtime_lift import EVENT_BACK as EVENT_BEDTIME_BACK
from .limits import DAY_TYPES, count_messaging, retire_video
from .budgets import budget_values
from .asks import EVENT_MORE_TIME_ANSWERED, EVENT_MORE_TIME_REQUESTED, AskError
from .const import EVENT_BUDGET_REACHED
from .counting import ALL
from .exceptions import END_OF_DAY, SCHOOL_TIME_END, at_time, end_of_day
from .time_model import say_clock
from . import family_link as fl
from .enforce import FAMILY_SAFETY, enforcers_from_options, fs_account_of
from .sites import BLOCKED, BOTH, FROM_CHOICES, LIST_CHOICES, CopySites
from .watch import CHANNELS, MAX_BLOCKS, MAX_LOG, VIDEOS, WORDS, channel_id_of, clean_word, video_id_of

PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SENSOR, Platform.TODO]
# Only a household with a TV that can share its Bluetooth has switches (bt_proxy.py): loaded with the first. (Glint
# Panels, which had selects and switches too, are Mantel's: mantel.py)
PANEL_PLATFORMS = [Platform.SWITCH]
_PANEL_PLATFORMS_LOADED = f"{DOMAIN}_panel_platforms"

type HearthConfigEntry = ConfigEntry[HearthHub]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_VIEWS_REGISTERED = f"{DOMAIN}_views"

# Microsoft Family Safety: a child asked for more time on an Xbox or a PC
EVENT_FS_REQUEST = "microsoft_family_safety_request"
EVENT_FS_RESOLVED = "microsoft_family_safety_request_resolved"
SERVICE_ADD_BONUS = "add_bonus"
SERVICE_REMOVE_BONUS = "remove_bonus"
SERVICE_SET_BUDGET = "set_budget"

ADD_BONUS_SCHEMA = vol.Schema(
    {
        vol.Required("person"): cv.entity_id,
        vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=-1440, max=1440)),
        vol.Optional("group", default="all"): cv.string,
        # Only on this device of theirs (a target id: hearth:<id>, fl:<id>, fs:xbox, nintendo:<entity>)
        vol.Optional("device"): cv.string,
    }
)
REMOVE_BONUS_SCHEMA = vol.Schema(
    {
        vol.Required("person"): cv.entity_id,
        vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
        vol.Optional("group", default="all"): cv.string,
    }
)
def _budget_minutes(value: Any) -> int | None:
    """A budget's minutes, 0 to 1440; "no limit" is null, "no_limit" or -1 (as the number entities say it)."""
    if value is None or (isinstance(value, str) and value.strip().casefold() in ("no_limit", "none")):
        return None
    minutes = vol.Coerce(int)(value)
    if minutes == -1:
        return None
    return vol.Range(min=0, max=1440)(minutes)


SET_BUDGET_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("person"): cv.entity_id,
            vol.Required("group"): cv.string,
            # null, "no_limit" or -1: no limit
            vol.Optional("minutes"): _budget_minutes,
            # true: no limit (minutes left out)
            vol.Optional("no_limit"): cv.boolean,
            # School days and other days (weekday and weekend are their older names)
            vol.Optional("days", default="both"): vol.In(["school_days", "other_days", "weekday", "weekend", "both"]),
        }
    ),
    lambda data: _minutes_or_no_limit(data),
)


def _minutes_or_no_limit(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("no_limit"):
        if data.get("minutes") is not None:
            raise vol.Invalid("no_limit: true takes no minutes")
        return {**data, "minutes": None}
    if "minutes" not in data:
        raise vol.Invalid("Give minutes (null, \"no_limit\" or -1 for no limit) or no_limit: true")
    return data
# Ends sooner when the person's place says so: arriving at a place, or leaving one (places.py)
ENDS_ON_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Exclusive(ARRIVE, "ends_on"): vol.All(cv.string, vol.Length(min=1, max=40)),
            vol.Exclusive(LEAVE, "ends_on"): vol.All(cv.string, vol.Length(min=1, max=40)),
        }
    ),
    cv.has_at_least_one_key(ARRIVE, LEAVE),
)
PAUSE_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Exclusive("minutes", "how_long"): vol.All(vol.Coerce(int), vol.Range(min=1, max=720)),
            vol.Exclusive("until", "how_long"): vol.Any(cv.datetime, cv.time),
            vol.Optional("reason"): cv.string,
            vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
            # With no minutes or until, the end of the day is its cap
            vol.Optional("ends_on"): ENDS_ON_SCHEMA,
            # Only this app or group (the family pause holds everything)
            vol.Exclusive("app", "what"): cv.string,
            vol.Exclusive("group", "what"): cv.string,
        }
    ),
    cv.has_at_least_one_key("minutes", "until", "ends_on"),
)
GET_ACTIVITY_SCHEMA = vol.Schema(
    {
        vol.Optional("person"): cv.entity_id,
        vol.Optional("kind"): vol.In(("call", "hold_start", "hold_end", "tv_command", "glint_inbox", "rule")),
        vol.Optional("since"): cv.datetime,
        vol.Optional("until"): cv.datetime,
        vol.Optional("limit", default=200): vol.All(vol.Coerce(int), vol.Range(min=1, max=2000)),
    }
)
LET_SOMEONE_PLAY_SCHEMA = vol.Schema(
    {
        # The Switch: nintendo:<entity> (a target id), or its device id
        vol.Required("device"): cv.string,
        vol.Optional("minutes", default=60): vol.All(vol.Coerce(int), vol.Range(min=0, max=240)),
        vol.Optional("for_person"): cv.entity_id,
    }
)
PAUSE_END_SCHEMA = vol.Schema(
    {
        vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Exclusive("app", "what"): cv.string,
        vol.Exclusive("group", "what"): cv.string,
    }
)

_LOGGER = logging.getLogger(__name__)


def _paused_what(household, data, group_id) -> tuple[str | None, str | None]:
    """A pause's app or group, (None, None) for the family pause; All screen time is the family pause too."""
    if data.get("group") is not None:
        given = data["group"].strip()
        if given.casefold() == ALL:
            return None, None
        found = group_id(household, given)
        if household.group(found) is None:
            raise ServiceValidationError(f"No group {given}")
        return (None, None) if found == ALL else (None, found)
    if data.get("app") is not None:
        app = data["app"].strip()
        if not app:
            raise ServiceValidationError("Give an app (its package name) or a group")
        return app, None
    return None, None
GET_WATCH_LOG_SCHEMA = vol.Schema(
    {
        vol.Required("person"): cv.entity_id,
        vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=366)),
        vol.Optional("limit", default=200): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_LOG)),
    }
)
WATCH_DIGEST_SCHEMA = vol.Schema(
    {
        vol.Optional("person"): cv.entity_id,
        vol.Optional("days", default=7): vol.All(vol.Coerce(int), vol.Range(min=1, max=31)),
    }
)


def _origin_ids_now(household, people: list[str]) -> dict[str, set[str]]:
    """Each person's origin ids so far today (before a grant service runs)."""
    return {p: {o.get("id") for o in household.limits.data.origins.get(p, [])} for p in people}


def _new_origins(household, before: dict[str, set[str]]) -> dict[str, Any]:
    """The origin each person's call just recorded: {"origin_ids": {person: id or None}, "origin_id": the id when
    there's one person}. None: the call recorded none (nothing was given)."""
    ids = {}
    for person, seen in before.items():
        new = [o.get("id") for o in household.limits.data.origins.get(person, []) if o.get("id") not in seen]
        ids[person] = new[-1] if new else None
    out: dict[str, Any] = {"origin_ids": ids}
    if len(ids) == 1:
        out["origin_id"] = next(iter(ids.values()))
    return out


def _place_ends_on(household, people: list[str], given: dict | None) -> dict[str, str] | None:
    """A service's ends_on, checked against each person's places."""
    if not given:
        return None
    try:
        return household.places.check(people, given)
    except ValueError as err:
        raise ServiceValidationError(str(err)) from err


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    def household(call: ServiceCall):
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        household = entries[0].runtime_data.household
        if call.data["person"] not in household.people():
            raise ServiceValidationError(f"{call.data['person']} isn't one of the household's people")
        if household.group(group_id(household, call.data["group"])) is None:
            raise ServiceValidationError(f"No group {call.data['group']}")
        return household

    def group_id(household, given: str) -> str:
        """A group's id, also from its name (an older app gives the name)."""
        if household.group(given) is not None:
            return given
        by_name = next((g.id for g in household.groups if g.name.casefold() == given.strip().casefold()), None)
        return by_name or given

    @callback
    def add_bonus(call: ServiceCall) -> ServiceResponse:
        """Minutes added to (or, negative, taken from) a person's group today: the one way to extend. With a device,
        minutes on that device only (device_extra.py)."""
        target = household(call)
        group = group_id(target, call.data["group"])
        if call.data.get("device"):
            if call.data["minutes"] <= 0:
                raise ServiceValidationError("Extra time on one device is a number of minutes more than 0")
            if group != ALL and target.group(group) is None:
                raise ServiceValidationError(f"No group {call.data['group']}")
            extra = target.add_device_extra(
                call.data["person"], call.data["device"].strip(), "bonus", group, call.data["minutes"]
            )
            # Its id, so an undo ends just this one (hearth.allow_end {id})
            return {"id": extra.id, "until": dt_util.as_local(extra.bedtime_until or extra.until).isoformat()}
        before = _origin_ids_now(target, [call.data["person"]])
        target.add_bonus(call.data["person"], group, call.data["minutes"], by=target.name_of_user(call.context.user_id))
        return _new_origins(target, before)

    @callback
    def remove_bonus(call: ServiceCall) -> ServiceResponse:
        """Takes back extra time given today (the page's Undo): never more than was given, logged in the history,
        and what Family Link and Family Safety got for it goes too."""
        target = household(call)
        group = group_id(target, call.data["group"])
        return {"removed": target.remove_bonus(call.data["person"], group, call.data["minutes"])}

    @callback
    def set_budget(call: ServiceCall) -> ServiceResponse:
        """A person's budget for a group, on school days, other days or both (minutes null: no limit). Answers the
        values before and after ({person, group, before, after}: budgets.budget_values), for an undo."""
        target = household(call)
        names = {"school_days": "weekday", "other_days": "weekend", "weekday": "weekday", "weekend": "weekend"}
        days = DAY_TYPES if call.data["days"] == "both" else (names[call.data["days"]],)
        person, group = call.data["person"], group_id(target, call.data["group"])
        before = budget_values(target, person, group)
        for kind in days:
            target.set_budget(person, group, kind, call.data["minutes"])
        return {"person": person, "group": group, "before": before, "after": budget_values(target, person, group)}

    register_service(
        hass, DOMAIN, SERVICE_ADD_BONUS, answered(SERVICE_ADD_BONUS, add_bonus),
        schema=vol.All(words(person="person", what="group"), ADD_BONUS_SCHEMA), supports_response=SupportsResponse.OPTIONAL
    )
    register_service(
        hass, DOMAIN, SERVICE_REMOVE_BONUS, answered(SERVICE_REMOVE_BONUS, remove_bonus),
        schema=vol.All(words(person="person", what="group"), REMOVE_BONUS_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass, DOMAIN, SERVICE_SET_BUDGET, set_budget, schema=vol.All(words(person="person", what="group"), SET_BUDGET_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL
    )

    def loaded_household():
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        return entries[0].runtime_data.household

    @callback
    def pause(call: ServiceCall) -> ServiceResponse:
        """Holds the people (every kid by default; adults are never paused) for some minutes or until a time (today's,
        or tomorrow's if it's passed): their Hearth devices stop and say why. Answers who was paused ({paused,
        not_paused: the adults named}); Pause screens (the family pause) its origins too ({origin_id(s)})."""
        household = loaded_household()
        now = dt_util.now()
        if "minutes" in call.data:
            until = now + timedelta(minutes=call.data["minutes"])
        elif "until" not in call.data:
            until = end_of_day(now)
        elif isinstance(call.data["until"], datetime):
            until = dt_util.as_local(call.data["until"]) if call.data["until"].tzinfo else call.data["until"].replace(
                tzinfo=dt_util.get_default_time_zone()
            )
        else:
            until = now.replace(
                hour=call.data["until"].hour, minute=call.data["until"].minute, second=0, microsecond=0
            )
            if until <= now:
                until += timedelta(days=1)
        if until <= now:
            raise ServiceValidationError("That time has passed")
        named = call.data.get("people") or []
        unknown = [p for p in named if p not in household.people()]
        if unknown:
            raise ServiceValidationError(f"Not the household's: {', '.join(unknown)}")
        # Only kids are paused: adults have no limits in Hearth, so everyone is every kid, and an adult named is left
        # out (the answer says so)
        people, skipped = pausable(household, named)
        if not people:
            raise ServiceValidationError("Adults aren't paused: name a kid" if skipped else "There's no kid to pause")
        who: dict[str, Any] = {"paused": people, **({"not_paused": skipped} if skipped else {})}
        app, group = _paused_what(household, call.data, group_id)
        if app is not None or group is not None:
            if call.data.get("ends_on"):
                raise ServiceValidationError("A pause of one app or group ends at a time, not at a place")
            if app is not None and household.app_links.is_slug(app):
                # A linked app: a pause of each of its keys the kid has (app_limits.py). Worked out for everyone before
                # anyone is paused: with every kid (none named) a kid who doesn't have the app is left out; named, they
                # are refused
                keys = {person: app_limits.expand_app(household, app, [person]) for person in people}
                without = [person for person in people if not keys[person]]
                if without and (named or len(without) == len(people)):
                    raise ServiceValidationError(
                        f"Hearth knows no Android, Xbox or Windows app of {household.app_links.name_of(app) or app} "
                        f"for {', '.join(household.person_name(p) for p in without)} yet (link one: Same app?)"
                    )
                if without:
                    people = [person for person in people if keys[person]]
                    who = {**who, "paused": people, "without_app": without}
                for person in people:
                    for key in keys[person]:
                        set_app_pause(hass, [person], until, call.data.get("reason"), key, None)
            else:
                set_app_pause(hass, people, until, call.data.get("reason"), app, group)
            for person in people:
                household.activity.hold(True, person, app or group, "pause", household.person_of_user(call.context.user_id))
            household.recompute()
            return who
        ends_on = _place_ends_on(household, people, call.data.get("ends_on"))
        before = _origin_ids_now(household, people)
        set_pause(hass, people, until, call.data.get("reason"), ends_on)
        # Where it came from, for the "?" on the status line
        by = household.name_of_user(call.context.user_id)
        for person in people:
            local = dt_util.as_local(until)
            detail = f"Pause screens until {say_clock(local.hour, local.minute)}" + (
                f" · {call.data['reason']}" if call.data.get("reason") else ""
            )
            household.note_origin(person, "pause", detail, "hearth", by, until=local.isoformat())
            household.activity.hold(True, person, "all", "pause", household.person_of_user(call.context.user_id))
        household.recompute()
        return {**_new_origins(household, before), **who}

    @callback
    def pause_end(call: ServiceCall) -> None:
        household = loaded_household()
        app, group = _paused_what(household, call.data, group_id)
        if app is None and group is None:
            # The family pause only: an adult's pause of one app or group ("youtube for homework") stays
            household.end_pause_now(call.data.get("people"), household.name_of_user(call.context.user_id))
        elif app is not None and household.app_links.is_slug(app):
            # A linked app: each of its keys' pauses (app_limits.py)
            for key in app_limits.expand_app(household, app, call.data.get("people") or household.people()):
                end_app_pause(hass, call.data.get("people"), key, None)
        else:
            end_app_pause(hass, call.data.get("people"), app, group)
        for person in call.data.get("people") or household.people():
            household.activity.hold(False, person, app or group or "all", "pause", household.person_of_user(call.context.user_id))
        household.recompute()

    @callback
    def get_activity(call: ServiceCall) -> ServiceResponse:
        """The action log (activity.py), newest first: Hearth's calls to other integrations, holds, TV commands and
        Glint inbox writes."""
        household = loaded_household()
        since, until = call.data.get("since"), call.data.get("until")
        records = household.activity.query(
            call.data.get("person"), call.data.get("kind"),
            dt_util.as_local(since) if since else None, dt_util.as_local(until) if until else None, call.data["limit"],
        )
        return {"records": records}

    register_service(
        hass, DOMAIN, "get_activity", get_activity, schema=GET_ACTIVITY_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    register_service(
        hass, DOMAIN, "pause", pause, schema=vol.All(words(person="people", what="group"), PAUSE_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(hass, DOMAIN, "pause_end", pause_end, schema=PAUSE_END_SCHEMA)

    @callback
    def let_someone_play(call: ServiceCall) -> ServiceResponse:
        """A shared Switch Hearth holds for a kid caught playing out of time: lifted for some minutes so someone else
        can play (0: held again now). The held kid playing meanwhile holds it again."""
        household = loaded_household()
        try:
            return household.let_someone_play(
                call.data["device"], call.data["minutes"], call.data.get("for_person"), call.context.user_id
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    register_service(
        hass, DOMAIN, "let_someone_play", let_someone_play, schema=LET_SOMEONE_PLAY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    _register_app_blocks(hass, loaded_household)
    # A provider's own per-app limits, through Hearth (app_limits.py)
    app_limits.async_register_services(hass, loaded_household)
    _register_answer_request(hass)
    _register_dismiss_suggestion(hass)
    _register_exception_services(hass, loaded_household, group_id)
    _register_watch_services(hass)
    _register_play_on_tv(hass)
    _register_copy_sites(hass, loaded_household)
    _register_site_blocks(hass, loaded_household)
    # An administrator's Approve or Deny on a pairing's phone notification
    panel.async_register_pairing_service(hass)
    # Where play is: a Switch's dock, a live source's console (play_area.py)
    panel.async_register_play_area_service(hass)
    # hearth.kids_time, for Mantel's kid cards (mantel.py)
    mantel.async_register_services(hass)
    # hearth.voice_may: whether a voice action may run, for Mantel to log (voice_may.py)
    voice_may.async_register_service(hass)
    # hearth.kid_may_control: the kids' controls rule, one for every screen (kid_controls.py)
    kid_controls.async_register_service(hass)
    # hearth.may_act_as: whether someone may act as a person (play their audiobooks), for Mantel (act_as.py)
    act_as.async_register_service(hass)
    # hearth.assurance_table: the levels and what each action needs, for Mantel and Access Tiers (may.py)
    from . import may

    may.async_register_service(hass)
    # hearth.glint_ask: an administrator reads a Glint phone through its agent mailbox (glint_ask.py)
    glint_ask.async_register_service(hass)
    # hearth.tv_duck / tv_duck_end: pause or mute a TV for a few seconds while a voice assistant listens, for Mantel
    tv_duck.async_register_services(hass)
    # A game on a kid's Switch's allow list, through Hearth (the page's allow list makes the same call)
    panel.async_register_switch_allow_service(hass)
    # An administrator's Make adult or Not now on the offer for a person who signed in from a phone (adult_offer.py)
    adult_offer.async_register_service(hass)
    # Each TV's Bluetooth proxy with its key, for an administrator entering it in ESPHome (bt_proxy.py)
    bt_proxy.async_register_service(hass)
    # A message on Hearth's devices, a person's or the household's (notify_service.py)
    notify_service.async_register_service(hass)
    # Hearth for assistants: Home Assistant's MCP Server and Assist (llm_api.py)
    llm_api.async_register(hass)
    # Glint agents through Hearth: the "glint" LLM API beside it (glint_api.py)
    glint_api.async_register(hass)
    return True


BLOCK_APP_SCHEMA = vol.All(
    vol.Schema(
        {
            # The kids (all of them by default)
            vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
            vol.Exclusive("app", "what"): cv.string,
            vol.Exclusive("apps", "what"): vol.All(cv.ensure_list, [cv.string], vol.Length(min=1, max=50)),
        }
    ),
    cv.has_at_least_one_key("app", "apps"),
)


def _register_app_blocks(hass: HomeAssistant, loaded_household) -> None:
    """hearth.block_app and hearth.unblock_app: an adult's block of Android apps through Family Link, and of Xbox and
    Windows apps (Family Safety's app ids) through Family Safety, kept by Hearth (app_blocks.py). Only apps Hearth
    blocked are ever unblocked."""
    from .app_blocks import MAX_APPS, android_package, fs_app_id, never_blocked

    def checked(call: ServiceCall, block: bool) -> tuple:
        household = loaded_household()
        blocks = household.blocks
        apps = [a.strip() for a in ([call.data["app"]] if "app" in call.data else call.data["apps"]) if a.strip()]
        # A linked app (its slug: "roblox") is every key of it the kids have (app_limits.py)
        apps = app_limits.expand_apps(household, apps, call.data.get("people") or blocks.kids())
        if not apps or len(apps) > MAX_APPS:
            raise ServiceValidationError(f"Give one to {MAX_APPS} apps")
        wrong = [a for a in apps if not android_package(a) and not fs_app_id(a)]
        if wrong:
            raise ServiceValidationError(
                "Only Android apps (package names, like com.example.app) and Xbox and Windows apps (Family Safety's "
                f"app ids, like x:9NBLGGH4R315 or win32:game.exe) can be blocked: {', '.join(wrong)}"
            )
        if block and (kept := [a for a in apps if never_blocked(a)]):
            raise ServiceValidationError(f"Hearth never blocks these (they hold the rest): {', '.join(kept)}")
        kids = blocks.kids()
        people = call.data.get("people") or kids
        not_kids = [p for p in people if p not in kids]
        if not_kids:
            raise ServiceValidationError(f"Not one of the household's kids: {', '.join(not_kids)}")
        # An app Hearth keeps Always allowed for a kid (always_allowed.py): taken off that list first
        if block and (always := sorted({a for p in people for a in apps if a in household.always.apps_for(p)})):
            raise ServiceValidationError(
                f"Hearth keeps these always allowed (take them off first, hearth.always_allow remove): {', '.join(always)}"
            )

        def has(person: str, app: str) -> bool:
            """Whether the person has what blocks [app]: Family Link for an Android app, Family Safety for the rest."""
            return (blocks.target_of(person) if android_package(app) else blocks.fs_target_of(person)) is not None

        if block:
            for provider, kind in (("Family Link child", android_package), ("Family Safety", fs_app_id)):
                without = [
                    household.person_name(p) for p in people if any(kind(a) and not has(p, a) for a in apps)
                ]
                if without and call.data.get("people"):
                    raise ServiceValidationError(
                        f"No {provider} set up for {', '.join(without)} (Configure > Enforce)"
                    )
            # All kids: the ones with Family Link (Android apps) or Family Safety (Xbox and Windows apps)
            people = [p for p in people if any(has(p, a) for a in apps)]
            if not people:
                raise ServiceValidationError(
                    "No kid has Family Link or Family Safety set up in Hearth for these apps (Configure > Enforce)"
                )
        return household, people, sorted(set(apps)), has

    @callback
    def block_app(call: ServiceCall) -> ServiceResponse:
        household, people, apps, has = checked(call, True)
        done: dict[str, list[str]] = {}
        for person in people:
            done.update(household.blocks.block([person], [a for a in apps if has(person, a)]))
        household.recompute()
        return {"blocked": done}

    @callback
    def unblock_app(call: ServiceCall) -> ServiceResponse:
        household, people, apps, _has = checked(call, False)
        done = household.blocks.unblock(people, apps)
        household.recompute()
        return {"unblocked": done}

    register_service(
        hass, DOMAIN, "block_app", block_app, schema=vol.All(words(person="people"), BLOCK_APP_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass, DOMAIN, "unblock_app", unblock_app, schema=vol.All(words(person="people"), BLOCK_APP_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def block_outside_app(call: ServiceCall) -> ServiceResponse:
        """The button on a notice of an app loosened outside Hearth (outside_apps.py): blocks it again in the
        provider it changed in."""
        try:
            return await loaded_household().outside_apps.async_block(
                call.data["source"], call.data["app"], context=call.context
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    register_service(
        hass, DOMAIN, "block_outside_app", block_outside_app,
        schema=vol.Schema({vol.Required("source"): cv.string, vol.Required("app"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )

    @callback
    def always_allow(call: ServiceCall) -> ServiceResponse:
        """The apps Hearth keeps Always allowed in Family Link for the kids (always_allowed.py): added, taken off
        (remove), or asked again after a parent's change; and whether the kids' "Allow apps with unlimited time during
        downtime" is kept on (bedtime)."""
        from .always_allowed import (
            CONF_ALWAYS_ALLOWED,
            CONF_ALWAYS_ALLOWED_BEDTIME,
            MAX_APPS as ALWAYS_MAX,
            changed_option,
        )

        household = loaded_household()
        blocks = household.blocks
        kids = blocks.kids()
        given = call.data.get("people")
        not_kids = [p for p in given or [] if p not in kids]
        if not_kids:
            raise ServiceValidationError(f"Not one of the household's kids: {', '.join(not_kids)}")
        people = list(given) if given else kids
        remove = call.data["remove"]
        apps = sorted({a.strip() for a in call.data.get("apps") or [] if a.strip()})
        wrong = [a for a in apps if not android_package(a)]
        if wrong:
            raise ServiceValidationError(f"Only Android apps (package names, like com.example.app): {', '.join(wrong)}")
        if apps and not remove:
            if given and (without := [household.person_name(p) for p in given if blocks.target_of(p) is None]):
                raise ServiceValidationError(f"No Family Link child set up for {', '.join(without)} (Configure > Enforce)")
            held = sorted({a for p in people for a in apps if a in blocks.adult.get(p, {})})
            if held:
                raise ServiceValidationError(f"Hearth blocks these (hearth.block_app): unblock them first: {', '.join(held)}")
            # The reverse of hearth.set_app_limit refusing an app Hearth keeps Always allowed
            from .app_limits import limited_for_always_allow

            if limited := limited_for_always_allow(household, apps, people):
                raise ServiceValidationError(limited)
        options = dict(household.options)
        current = household.always.configured()
        if apps:
            wanted = changed_option(current, apps, list(given) if given else None, kids, remove)
            if len(wanted) > ALWAYS_MAX:
                raise ServiceValidationError(f"Hearth keeps at most {ALWAYS_MAX} apps always allowed")
            if wanted != current:
                options[CONF_ALWAYS_ALLOWED] = wanted
        bedtime = call.data.get("bedtime")
        if bedtime is not None and bool(options.get(CONF_ALWAYS_ALLOWED_BEDTIME)) != bedtime:
            options[CONF_ALWAYS_ALLOWED_BEDTIME] = bedtime
        # An adult asked again: a parent's change in Family Link isn't kept any more
        rearmed = [] if remove else household.always.rearm(people, apps, bedtime=bool(bedtime))
        answer = {
            "always_allowed": options.get(CONF_ALWAYS_ALLOWED, current),
            "bedtime": bool(options.get(CONF_ALWAYS_ALLOWED_BEDTIME)),
            "asked_again": rearmed,
        }
        entry = household.hub.entry
        if options != dict(entry.options):
            # The entry reloads with it, as after the Configure menu
            hass.config_entries.async_update_entry(entry, options=options)
        else:
            household.recompute()
        return answer

    register_service(
        hass, DOMAIN, "always_allow", always_allow,
        schema=vol.All(
            vol.Schema(
                {
                    # The kids (all of them by default)
                    vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
                    vol.Optional("apps"): vol.All(cv.ensure_list, [cv.string], vol.Length(min=1, max=20)),
                    vol.Optional("remove", default=False): cv.boolean,
                    vol.Optional("bedtime"): cv.boolean,
                }
            ),
            cv.has_at_least_one_key("apps", "bedtime"),
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def release_stray_pauses(call: ServiceCall) -> ServiceResponse:
        """Apps left at Hearth's 1-minute Family Link pause with no record of it go back, and Family Safety pauses of
        Hearth's left behind are resumed (stray_pauses.py)."""
        from . import stray_pauses

        household = loaded_household()
        person = call.data["person"]
        if person not in household.people():
            raise ServiceValidationError(f"{person} isn't in Hearth's household")
        dry_run = call.data["dry_run"]
        family_safety = household.blocks.fs_target_of(person) is not None
        if family_safety and household.family_link_child(person) is None:
            answer: dict[str, Any] = {"person": person, "dry_run": dry_run, "apps": {}}
        else:
            answer = await stray_pauses.release(household, person, call.data.get("limits") or {}, dry_run)
        if family_safety:
            answer["family_safety"] = await stray_pauses.release_fs(household, person, dry_run)
        return answer

    register_service(
        hass, DOMAIN, "release_stray_pauses", release_stray_pauses,
        schema=vol.Schema(
            {
                vol.Required("person"): cv.entity_id,
                vol.Optional("limits"): {cv.string: vol.All(vol.Coerce(int), vol.Range(min=-2, max=1440))},
                vol.Optional("dry_run", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


ANSWER_REQUEST_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("request_id"): cv.string,
            vol.Exclusive("minutes", "answer"): vol.All(vol.Coerce(int), vol.Range(min=1, max=600)),
            vol.Exclusive("deny", "answer"): vol.All(cv.boolean, True),
        }
    ),
    cv.has_at_least_one_key("minutes", "deny"),
)


def _register_answer_request(hass: HomeAssistant) -> None:
    """hearth.answer_request: an adult answers a request for more time, as hearth/approvals/answer does on the
    WebSocket. The first answer wins; a later one is refused."""

    @callback
    def answer_request(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        hub: HearthHub = entries[0].runtime_data
        minutes = None if call.data.get("deny") else call.data["minutes"]
        try:
            ask = hub.asks.answer(call.data["request_id"], minutes, call.context.user_id)
        except AskError as err:
            raise ServiceValidationError("That request isn't open any more (answered or expired)") from err
        return ask.device_view()

    register_service(
        hass,
        DOMAIN,
        "answer_request",
        answer_request,
        schema=ANSWER_REQUEST_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


DISMISS_SUGGESTION_SCHEMA = vol.Schema(
    {
        vol.Required("person"): cv.entity_id,
        vol.Required("key"): vol.All(cv.string, vol.Length(min=1, max=200)),
    }
)


def _register_dismiss_suggestion(hass: HomeAssistant) -> None:
    """hearth.dismiss_suggestion: an adult puts a suggestion off for the rest of the day ("not today")."""

    @callback
    def dismiss_suggestion(call: ServiceCall) -> None:
        from .history import DISMISS

        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        household = entries[0].runtime_data.household
        if call.data["person"] not in household.people():
            raise ServiceValidationError(f"{call.data['person']} isn't one of the household's people")
        household.history.log(DISMISS, call.data["person"], key=call.data["key"].strip())
        household.recompute()

    register_service(hass, DOMAIN, "dismiss_suggestion", dismiss_suggestion, schema=DISMISS_SUGGESTION_SCHEMA)


ALLOW_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("people"): vol.All(cv.ensure_list, [cv.entity_id], vol.Length(min=1)),
            vol.Exclusive("app", "what"): cv.string,
            vol.Exclusive("group", "what"): cv.string,
            vol.Optional("until", default=END_OF_DAY): vol.Any(vol.In((END_OF_DAY, SCHOOL_TIME_END)), cv.time, cv.datetime),
            vol.Optional("reason"): cv.string,
            vol.Optional("ends_on"): ENDS_ON_SCHEMA,
            # Only on this device of theirs (a target id): a group, open there until the time
            vol.Optional("device"): cv.string,
            # With a device: bedtime is lifted there until the time, nowhere else
            vol.Optional("bedtime", default=False): cv.boolean,
        }
    ),
    cv.has_at_least_one_key("app", "group", "bedtime"),
)
ALLOW_END_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("id"): cv.string,
            vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
            vol.Exclusive("app", "what"): cv.string,
            vol.Exclusive("group", "what"): cv.string,
            # Extra time on this device ends (a bonus or an allow there)
            vol.Optional("device"): cv.string,
        }
    ),
    cv.has_at_least_one_key("id", "people"),
)
EXPLAIN_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Required("person"): cv.entity_id,
            vol.Exclusive("app", "what"): cv.string,
            vol.Exclusive("group", "what"): cv.string,
        }
    ),
    cv.has_at_least_one_key("app", "group"),
)
_WHO = {
    vol.Exclusive("person", "who"): cv.entity_id,
    vol.Exclusive("people", "who"): vol.All(cv.ensure_list, [cv.entity_id], vol.Length(min=1)),
}
_UNTIL = vol.Any(vol.In((END_OF_DAY, SCHOOL_TIME_END)), cv.time, cv.datetime)
ADD_TIME_SCHEMA = vol.All(
    vol.Schema(
        {
            **_WHO,
            vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
            vol.Optional("reason"): vol.All(cv.string, vol.Length(max=120)),
            # A bonus for this category only ("+15 min Messaging bonus"); none: the general bonus
            vol.Optional("category"): cv.string,
            # Only on this device of theirs (a target id: hearth:<id>, fl:<id>, fs:xbox, nintendo:<entity>), as
            # add_bonus's device: its id (ids) undoes just it with hearth.allow_end
            vol.Optional("device"): vol.All(cv.string, vol.Length(min=1, max=200)),
        }
    ),
    cv.has_at_least_one_key("person", "people"),
)
REMOVE_TIME_SCHEMA = vol.All(
    vol.Schema(
        {
            **_WHO,
            vol.Required("minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
            vol.Optional("category"): cv.string,
        }
    ),
    cv.has_at_least_one_key("person", "people"),
)
RAISE_CAP_SCHEMA = vol.All(
    vol.Schema(
        {
            **_WHO,
            vol.Exclusive("category", "category"): cv.string,
            vol.Exclusive("group", "category"): cv.string,
            vol.Exclusive("minutes", "how"): vol.All(vol.Coerce(int), vol.Range(min=-1440, max=1440)),
            vol.Exclusive("to", "how"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
            vol.Exclusive("no_cap", "how"): vol.All(cv.boolean, True),
            vol.Optional("until", default=END_OF_DAY): _UNTIL,
        }
    ),
    cv.has_at_least_one_key("person", "people"),
    cv.has_at_least_one_key("category", "group"),
    cv.has_at_least_one_key("minutes", "to", "no_cap"),
)
RAISE_CAP_END_SCHEMA = vol.All(
    vol.Schema(
        {
            **_WHO,
            vol.Exclusive("category", "category"): cv.string,
            vol.Exclusive("group", "category"): cv.string,
        }
    ),
    cv.has_at_least_one_key("person", "people"),
)
# hearth.unlimited's "until I turn it off" (midnight at the latest)
TURNED_OFF = "turned_off"
UNLIMITED_SCHEMA = vol.All(
    vol.Schema(
        {
            **_WHO,
            vol.Optional("until", default=END_OF_DAY): vol.Any(vol.In((TURNED_OFF,)), _UNTIL),
            vol.Optional("include_bedtime", default=False): cv.boolean,
            vol.Optional("reason"): vol.All(cv.string, vol.Length(max=120)),
        }
    ),
    cv.has_at_least_one_key("person", "people"),
)
UNLIMITED_END_SCHEMA = vol.Schema(_WHO)
BEDTIME_LIFT_END_SCHEMA = vol.Schema(_WHO)
END_GRANT_SCHEMA = vol.Schema({vol.Required("origin_id"): vol.All(cv.string, vol.Length(min=1, max=64))})
SCHOOL_TIME_OFF_SCHEMA = vol.Schema(
    {
        vol.Required("people"): vol.All(cv.ensure_list, [cv.entity_id], vol.Length(min=1)),
        vol.Optional("date"): cv.date,
        vol.Optional("from"): cv.time,
        vol.Optional("reason"): cv.string,
        vol.Optional("ends_on"): ENDS_ON_SCHEMA,
    }
)
_SCHOOL_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_SCHOOL_DAY_SETS = {"school_days": _SCHOOL_DAY_KEYS[:5], "every_day": _SCHOOL_DAY_KEYS}
SET_SCHOOL_TIME_SCHEMA = vol.Schema(
    {
        vol.Required("people"): vol.All(cv.ensure_list, [cv.entity_id], vol.Length(min=1)),
        vol.Optional("days", default=["school_days"]): vol.All(
            cv.ensure_list, [vol.In(_SCHOOL_DAY_KEYS + tuple(_SCHOOL_DAY_SETS))], vol.Length(min=1)
        ),
        vol.Inclusive("start", "hours"): cv.time,
        vol.Inclusive("end", "hours"): cv.time,
        vol.Optional("like"): cv.entity_id,
        vol.Optional("switch_on", default=False): cv.boolean,
    }
)
HOME_TODAY_SCHEMA = vol.Schema(
    {
        vol.Required("people"): vol.All(cv.ensure_list, [cv.entity_id], vol.Length(min=1)),
        vol.Optional("date"): cv.date,
        vol.Optional("reason"): cv.string,
    }
)
HOME_TODAY_CANCEL_SCHEMA = vol.Schema(
    {
        vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Optional("date"): cv.date,
    }
)
SCHOOL_TIME_OFF_CANCEL_SCHEMA = vol.Schema(
    {
        vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Optional("date"): cv.date,
    }
)


def _register_exception_services(hass: HomeAssistant, loaded_household, group_id) -> None:
    """hearth.allow / allow_end / explain, and hearth.school_time_off / school_time_off_cancel."""

    def people_of(household, given: list[str]) -> list[str]:
        unknown = [p for p in given if p not in household.people()]
        if unknown:
            raise ServiceValidationError(f"Not the household's: {', '.join(unknown)}")
        return list(dict.fromkeys(given))

    def what(household, data) -> tuple[str | None, str | None]:
        if data.get("group") is not None:
            given = data["group"].strip()
            if given.casefold() == ALL:
                return None, ALL
            found = group_id(household, given)
            if household.group(found) is None:
                raise ServiceValidationError(f"No group {given}")
            return None, found
        app = (data.get("app") or "").strip()
        if not app:
            raise ServiceValidationError("Give an app (its package name) or a group")
        return app, None

    def until_for(household, person: str, until, now: datetime) -> datetime:
        if until == END_OF_DAY:
            return end_of_day(now)
        if until == SCHOOL_TIME_END:
            child = household.family_link_child(person)
            end = fl.school_time_end(hass, child) if child else None
            if end is None or end <= now:
                raise ServiceValidationError(f"{household.person_name(person)} has no School time left today")
            return end
        if isinstance(until, datetime):
            at = until if until.tzinfo else until.replace(tzinfo=dt_util.get_default_time_zone())
            if at <= now:
                raise ServiceValidationError("That time has passed")
            return at
        return at_time(now, until)

    @callback
    def allow(call: ServiceCall) -> ServiceResponse:
        """People may use an app or a group until a time: nothing Hearth holds holds it for them meanwhile."""
        household = loaded_household()
        people = people_of(household, call.data["people"])
        now = dt_util.now()
        until = {p: until_for(household, p, call.data["until"], now) for p in people}
        if call.data.get("bedtime"):
            # Bedtime lifted on one device (a TV or phone, a Family Link device, the Xbox or Windows, a Switch): the
            # rest of their devices still stop at bedtime
            if not call.data.get("device"):
                raise ServiceValidationError("Bedtime is lifted on one device: give the device")
            if call.data.get("app") or call.data.get("group") or call.data.get("ends_on"):
                raise ServiceValidationError("A bedtime lift takes a device and a time, not an app, group or place")
            extras = [
                household.add_device_extra(p, call.data["device"].strip(), "bedtime", ALL, until=until[p],
                                           reason=call.data.get("reason"))
                for p in people
            ]
            ends = {p: household.lift_end(e, now) for p, e in zip(people, extras)}
            answer = {
                "id": extras[0].id if len(extras) == 1 else [e.id for e in extras],
                "until": {p: dt_util.as_local(end).isoformat() for p, end in ends.items()},
            }
            # Daily time runs out before the time asked for: said, with that time
            if short := {p: e for p, e in zip(people, extras) if ends[p] < e.until}:
                answer["limited_by"] = {p: "daily_time" for p in short}
                answer["asked_until"] = {p: dt_util.as_local(e.until).isoformat() for p, e in short.items()}
            return answer
        app, group = what(household, call.data)
        if call.data.get("device"):
            if app is not None:
                raise ServiceValidationError("On one device, allow a group (an app goes with every device)")
            if call.data.get("ends_on"):
                raise ServiceValidationError("An allow on one device ends at a time, not at a place")
            extras = [
                household.add_device_extra(p, call.data["device"].strip(), "allow", group, until=until[p],
                                           reason=call.data.get("reason"))
                for p in people
            ]
            return {
                "id": extras[0].id if len(extras) == 1 else [e.id for e in extras],
                "until": {p: dt_util.as_local(u).isoformat() for p, u in until.items()},
            }
        ends_on = _place_ends_on(household, people, call.data.get("ends_on"))
        if app is not None and household.app_links.is_slug(app):
            # A linked app: an allow of each of its keys the people have (app_limits.py), one id each
            keys = app_limits.expand_apps(household, [app], people)
            ids = [household.allows.add(until, key, None, call.data.get("reason"), ends_on).id for key in keys]
            household.recompute()
            answer = {"id": ids, "until": {p: dt_util.as_local(u).isoformat() for p, u in until.items()}}
            return {**answer, "ends_on": ends_on} if ends_on else answer
        allowed = household.allows.add(until, app, group, call.data.get("reason"), ends_on)
        household.recompute()
        answer = {"id": allowed.id, "until": {p: dt_util.as_local(u).isoformat() for p, u in until.items()}}
        if ends_on:
            answer["ends_on"] = ends_on
        # An Xbox or Windows app on a platform Hearth keeps locked whole (Windows always, the Xbox when its swap to
        # app pauses can't be made): the allow can't open it there; extra time or an allow on that device can
        not_on = [
            {
                "person": p,
                "platform": row["platform"],
                "why": row["why"],
                "text": f"Hearth keeps {row['platform']} locked whole, so this allow doesn't open it there: give "
                f"extra time or allow it on that device (device {row['lift_with'][0]['device']})",
            }
            for p in people
            for row in household.platform_locks(p, app, group)
        ]
        if not_on:
            answer["not_on"] = not_on
        return answer

    @callback
    def allow_end(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        app = group = None
        if call.data.get("app") is not None or call.data.get("group") is not None:
            app, group = what(household, call.data)
        # A parent's grant (grants.py) ends by its id too
        grant = household.end_grant(call.data["id"]) if call.data.get("id") else None
        ended = [grant.id] if grant is not None else []
        # Extra time on one device: by its id, or the people's on that device
        if call.data.get("device") or (call.data.get("id") or "").startswith("dx_"):
            ended += household.end_device_extras(
                call.data.get("id"), call.data.get("people"), (call.data.get("device") or "").strip() or None
            )
            if call.data.get("device"):
                return {"ended": ended}
        behind = household.unlimited_allows()
        if app is not None and household.app_links.is_slug(app):
            # A linked app: the allows of each of its keys (app_limits.py)
            for key in app_limits.expand_app(household, app, call.data.get("people") or household.people()):
                ended += household.allows.end(call.data.get("id"), call.data.get("people"), key, None)
        else:
            ended += household.allows.end(call.data.get("id"), call.data.get("people"), app, group)
        # The allow behind Unlimited ends Unlimited with it
        household.end_unlimited_behind(behind)
        household.recompute()
        # Extra time Hearth gave in Family Link or Family Safety for an allow that ended goes too
        household.sync.allow_ended()
        return {"ended": ended}

    @callback
    def explain(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        person = people_of(household, [call.data["person"]])[0]
        app, group = what(household, call.data)
        if app is not None and household.app_links.is_slug(app):
            # A linked app: each of its keys the person has, together (app_limits.py)
            return app_limits.explain_linked(household, person, app)
        return household.explain(person, app, group)

    async def school_time_off(call: ServiceCall) -> ServiceResponse:
        """School time off for the people on a date (today by default), from a time if given; Hearth puts it back
        on their next school day, inside each one's window."""
        household = loaded_household()
        people = people_of(household, call.data["people"])
        missing = [household.person_name(p) for p in people if household.family_link_child(p) is None]
        if missing:
            raise ServiceValidationError(f"No Family Link for {', '.join(missing)} (Configure > Enforce)")
        today = dt_util.now().date()
        day = call.data.get("date") or today
        if day < today:
            raise ServiceValidationError("That day has passed")
        ends_on = _place_ends_on(household, people, call.data.get("ends_on"))
        if ends_on and day != today:
            raise ServiceValidationError("ends_on works for today's School time off only")
        ids = household.scheduler.take_off(people, day, call.data.get("from"), call.data.get("reason"), ends_on)
        entry_task(hass, household.hub.entry.entry_id, household.scheduler.async_tick(), "hearth school time off")
        return {"ids": ids}

    async def set_school_time(call: ServiceCall) -> ServiceResponse:
        """The people's weekly Family Link School time: hours for some weekdays (given, or like another kid's), and/or
        School time switched on (from its next school day's window, as a School time off is put back)."""
        from . import family_link as fl
        from .schedule import WEEKDAY_KEYS

        household = loaded_household()
        people = people_of(household, call.data["people"])
        missing = [household.person_name(p) for p in people if household.family_link_child(p) is None]
        if missing:
            raise ServiceValidationError(f"No Family Link for {', '.join(missing)} (Configure > Enforce)")
        like = call.data.get("like")
        given = call.data.get("start") is not None
        if like and given:
            raise ServiceValidationError("Give hours (start and end) or like, not both")
        if not like and not given and not call.data["switch_on"]:
            raise ServiceValidationError("Give hours (start and end), like, or switch_on")
        days: list[str] = []
        for day in call.data["days"]:
            days += _SCHOOL_DAY_SETS.get(day, (day,))
        days = list(dict.fromkeys(days))
        today = dt_util.now().date()
        hours: dict[int, tuple] = {}
        skipped: dict[str, str] = {}
        if given:
            if call.data["start"] >= call.data["end"]:
                raise ServiceValidationError("School time ends after it starts, on the same day")
            hours = {WEEKDAY_KEYS.index(d) + 1: (call.data["start"], call.data["end"]) for d in days}
        elif like:
            source = people_of(household, [like])[0]
            child = household.family_link_child(source)
            if child is None:
                raise ServiceValidationError(f"No Family Link for {household.person_name(source)}")
            for d in days:
                iso = WEEKDAY_KEYS.index(d) + 1
                window = fl.weekly_window(hass, child, today + timedelta(days=(iso - today.isoweekday()) % 7))
                if window is None:
                    skipped[d] = f"{household.person_name(source)} has no School time that day"
                else:
                    hours[iso] = window
        result: dict[str, Any] = {}
        for person in people:
            if like and person == like:
                continue
            answer: dict[str, Any] = (
                await household.scheduler.set_school_hours(person, hours) if hours else {"set": {}, "same": [], "failed": {}}
            )
            if skipped:
                answer["skipped"] = skipped
            if call.data["switch_on"]:
                answer["switch_on"] = household.scheduler.switch_on_from(person, today)
            result[person] = answer
        if call.data["switch_on"]:
            entry_task(hass, household.hub.entry.entry_id, household.scheduler.async_tick(), "hearth school time on")
        return {"people": result}

    async def school_time_off_cancel(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        people = people_of(household, call.data["people"]) if call.data.get("people") else None
        changed = household.scheduler.cancel(people, call.data.get("date"))
        entry_task(hass, household.hub.entry.entry_id, household.scheduler.async_tick(), "hearth school time back")
        return {"ids": changed}

    async def home_today(call: ServiceCall) -> ServiceResponse:
        """The people are kept home on a school day (today by default): a day off for them alone, and School time
        off for the day for those with Family Link."""
        household = loaded_household()
        people = people_of(household, call.data["people"])
        today = dt_util.now().date()
        day = call.data.get("date") or today
        if day < today:
            raise ServiceValidationError("That day has passed")
        from .schooldays import HALF_DAY, SCHOOL

        day_type = household.day_type_on(day)
        if day_type not in (SCHOOL, HALF_DAY):
            raise ServiceValidationError(f"{day.isoformat()} isn't a school day ({day_type})")
        ids = household.scheduler.keep_home(people, day, call.data.get("reason"))
        household.recompute()
        entry_task(hass, household.hub.entry.entry_id, household.scheduler.async_tick(), "hearth home today")
        return {"people": people, "date": day.isoformat(), "school_time_off": ids}

    async def home_today_cancel(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        people = people_of(household, call.data["people"]) if call.data.get("people") else None
        changed = household.scheduler.cancel_home(people, call.data.get("date"))
        household.recompute()
        entry_task(hass, household.hub.entry.entry_id, household.scheduler.async_tick(), "hearth home today ended")
        return {"people": changed}

    # Today's time (time_model.py): bonus time, a raised limit, limits paused

    def who(household, data) -> list[str]:
        given = data.get("people") or ([data["person"]] if data.get("person") else [])
        if not given:
            raise ServiceValidationError("Give a person or people")
        return people_of(household, given)

    def category_of(household, data) -> str:
        given = (data.get("category") or data.get("group") or "").strip()
        found = group_id(household, given)
        if not given or found == ALL or household.group(found) is None:
            raise ServiceValidationError(f"No category {given} (daily time is raised with bonus time)")
        return found

    @callback
    def add_time(call: ServiceCall) -> ServiceResponse:
        """Bonus time today: with no category, spent anywhere (minutes past a category's limit come out of it too);
        with a category, usable only there, past daily time and its limit."""
        household = loaded_household()
        people = who(household, call.data)
        category = category_of(household, call.data) if call.data.get("category") else None
        if call.data.get("device"):
            # On one device only (device_extra.py), as add_bonus's device
            extras = [
                household.add_device_extra(person, call.data["device"].strip(), "bonus", category or ALL,
                                           call.data["minutes"])
                for person in people
            ]
            return {
                "id": extras[0].id if len(extras) == 1 else [e.id for e in extras],
                "until": {
                    p: dt_util.as_local(e.bedtime_until or e.until).isoformat() for p, e in zip(people, extras)
                },
            }
        before = _origin_ids_now(household, people)
        for person in people:
            household.add_time(
                person, call.data["minutes"], call.data.get("reason"), by=household.name_of_user(call.context.user_id),
                category=category,
            )
        # Each person's time view (as before), with the grant's origin id
        origins = _new_origins(household, before)
        return {p: {**household.time_view(p), "origin_id": origins["origin_ids"][p]} for p in people} | origins

    @callback
    def remove_time(call: ServiceCall) -> ServiceResponse:
        """Takes back bonus time an adult gave today (never more than was given)."""
        household = loaded_household()
        category = category_of(household, call.data) if call.data.get("category") else None
        return {
            "removed": {p: household.remove_time(p, call.data["minutes"], category) for p in who(household, call.data)}
        }

    @callback
    def raise_cap(call: ServiceCall) -> ServiceResponse:
        """A category's limit raised today (by minutes, to minutes, or no limit) until a time. Daily time is
        unchanged."""
        household = loaded_household()
        people = who(household, call.data)
        category = category_of(household, call.data)
        now = dt_util.now()
        given = call.data.get("until", END_OF_DAY)
        out: dict[str, Any] = {}
        before = _origin_ids_now(household, people)
        for person in people:
            until = None if given == END_OF_DAY else until_for(household, person, given, now)
            held = household.raise_cap(
                person, category, call.data.get("minutes"), call.data.get("to"), bool(call.data.get("no_cap")), until,
                by=household.name_of_user(call.context.user_id),
            )
            out[person] = {"category": category, **held.view()}
        origins = _new_origins(household, before)
        for person in people:
            out[person]["origin_id"] = origins["origin_ids"][person]
        return out | origins

    @callback
    def raise_cap_end(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        category = category_of(household, call.data) if (call.data.get("category") or call.data.get("group")) else None
        return {p: household.raise_cap_end(p, category) for p in who(household, call.data)}

    @callback
    def unlimited(call: ServiceCall) -> ServiceResponse:
        """Unlimited until a time ("turned_off": until an adult ends it; the end of the day by default; midnight at
        the latest): no daily time or category limit holds the people, and the time they use isn't counted. Bedtime,
        School time and Pause screens still apply, bedtime not with include_bedtime."""
        household = loaded_household()
        people = who(household, call.data)
        now = dt_util.now()
        given = call.data["until"]
        open_ended = given == TURNED_OFF
        until = {
            p: min(end_of_day(now), until_for(household, p, END_OF_DAY if open_ended else given, now)) for p in people
        }
        before = _origin_ids_now(household, people)
        allowed = household.start_unlimited(
            people, until, call.data["include_bedtime"], open_ended, call.data.get("reason"),
            by=household.name_of_user(call.context.user_id),
        )
        return {
            **_new_origins(household, before),
            "id": allowed.id,
            "until": {p: dt_util.as_local(u).isoformat() for p, u in until.items()},
            "text": {p: household.time_view(p)["text"] for p in people},
        }

    @callback
    def unlimited_end(call: ServiceCall) -> ServiceResponse:
        """Unlimited ends now: limits are back on where they were when it started."""
        household = loaded_household()
        people = who(household, call.data) if (call.data.get("people") or call.data.get("person")) else None
        ended = household.end_unlimited(people, household.name_of_user(call.context.user_id))
        return {"ended": ended, "text": {p: household.unlimited.back_on_text(p) for p in ended}}

    @callback
    def bedtime_lift_end(call: ServiceCall) -> ServiceResponse:
        """A bedtime lift ends now: bedtime holds again, and Family Link's own bedtime and bonus are put back."""
        household = loaded_household()
        people = who(household, call.data) if (call.data.get("people") or call.data.get("person")) else None
        return {"ended": household.end_bedtime_lift(people)}

    @callback
    def end_grant(call: ServiceCall) -> ServiceResponse:
        """Ends exactly the change one origin made (its id from time.origins): a bonus's unused part, one raise, one
        Unlimited grant (the others stay in effect), a chore's reward, Pause screens."""
        household = loaded_household()
        origin_id = call.data["origin_id"]
        person = household.person_of_origin(origin_id)
        if person is None:
            raise ServiceValidationError("No such grant today")
        done = household.end_time_grant(person, origin_id, household.name_of_user(call.context.user_id))
        if done is None:
            raise ServiceValidationError("Nothing of it is left to end")
        return {"person": person, **done}

    for name, handler, schema in (
        ("end_grant", end_grant, END_GRANT_SCHEMA),
        ("add_time", answered("add_time", add_time), vol.All(words(what="category"), ADD_TIME_SCHEMA)),
        ("remove_time", remove_time, vol.All(words(what="category"), REMOVE_TIME_SCHEMA)),
        ("raise_cap", raise_cap, RAISE_CAP_SCHEMA),
        ("raise_cap_end", raise_cap_end, RAISE_CAP_END_SCHEMA),
        ("unlimited", unlimited, UNLIMITED_SCHEMA),
        ("unlimited_end", unlimited_end, UNLIMITED_END_SCHEMA),
        ("bedtime_lift_end", bedtime_lift_end, BEDTIME_LIFT_END_SCHEMA),
    ):
        register_service(hass, DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL)

    register_service(
        hass, DOMAIN, "allow", answered("allow", allow), schema=vol.All(words(person="people", what="group"), ALLOW_SCHEMA),
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass, DOMAIN, "allow_end", allow_end, schema=ALLOW_END_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    register_service(
        hass, DOMAIN, "explain", explain, schema=vol.All(words(person="person", what="group"), EXPLAIN_SCHEMA),
        supports_response=SupportsResponse.ONLY,
    )
    register_service(
        hass,
        DOMAIN,
        "school_time_off",
        school_time_off,
        schema=SCHOOL_TIME_OFF_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass,
        DOMAIN,
        "school_time_off_cancel",
        school_time_off_cancel,
        schema=SCHOOL_TIME_OFF_CANCEL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass,
        DOMAIN,
        "set_school_time",
        set_school_time,
        schema=SET_SCHOOL_TIME_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    register_service(
        hass, DOMAIN, "home_today", home_today, schema=HOME_TODAY_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    register_service(
        hass,
        DOMAIN,
        "home_today_cancel",
        home_today_cancel,
        schema=HOME_TODAY_CANCEL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


COPY_SITES_SCHEMA = vol.Schema(
    {
        vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Optional("from", default=BOTH): vol.In(FROM_CHOICES),
        vol.Optional("lists", default=BLOCKED): vol.In(LIST_CHOICES),
        vol.Optional("dry_run", default=False): cv.boolean,
    }
)


def _register_copy_sites(hass: HomeAssistant, loaded_household) -> None:
    """hearth.copy_sites: websites copied between Family Link and Family Safety, only ever added (sites.py)."""

    async def copy_sites(call: ServiceCall) -> ServiceResponse:
        household = loaded_household()
        copier = CopySites(hass, household.options)
        given = call.data.get("people")
        if given:
            unknown = [p for p in given if p not in household.people() and p not in copier.targets]
            if unknown:
                raise ServiceValidationError(f"Not the household's: {', '.join(unknown)}")
            people = list(dict.fromkeys(given))
        else:
            people = copier.people_with_both()
        return {
            person: await copier.person(person, call.data["from"], call.data["lists"], call.data["dry_run"])
            for person in people
        }

    register_service(
        hass, DOMAIN, "copy_sites", copy_sites, schema=COPY_SITES_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )


SITE_BLOCK_SCHEMA = vol.Schema(
    {
        # The kids (everyone with Family Link or Family Safety by default)
        vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
        vol.Required("sites"): vol.All(cv.ensure_list, [cv.string], vol.Length(min=1)),
    }
)


def _register_site_blocks(hass: HomeAssistant, loaded_household) -> None:
    """hearth.block_site and hearth.unblock_site: websites an adult blocks by hand, in Family Link and Family Safety;
    only what Hearth's block added is ever unblocked (site_blocks.py)."""
    from .site_blocks import MAX_SITES, normalize

    def checked(call: ServiceCall) -> tuple:
        household = loaded_household()
        scheduler = household.scheduler
        domains: list[str] = []
        wrong: list[str] = []
        for site in call.data["sites"]:
            try:
                domain = normalize(site)
            except ValueError as err:
                wrong.append(str(err))
                continue
            if domain not in domains:
                domains.append(domain)
        if wrong:
            raise ServiceValidationError("; ".join(wrong))
        if len(domains) > MAX_SITES:
            raise ServiceValidationError(f"Give one to {MAX_SITES} websites")
        with_sites = scheduler.site_list_people()
        given = call.data.get("people")
        if given:
            without = [household.person_name(p) for p in given if p not in with_sites]
            if without:
                raise ServiceValidationError(
                    f"No Family Link or Family Safety child set up for {', '.join(without)} (Configure > Enforce)"
                )
            people = list(dict.fromkeys(given))
        else:
            people = with_sites
        if not people:
            raise ServiceValidationError("No kid has Family Link or Family Safety set up in Hearth (Configure > Enforce)")
        return household, people, domains

    async def block_site(call: ServiceCall) -> ServiceResponse:
        household, people, domains = checked(call)
        result = await household.scheduler.site_blocks.block(people, domains)
        household.recompute()
        return result

    async def unblock_site(call: ServiceCall) -> ServiceResponse:
        household, people, domains = checked(call)
        result = await household.scheduler.site_blocks.unblock(people, domains)
        household.recompute()
        return result

    register_service(
        hass, DOMAIN, "block_site", block_site, schema=SITE_BLOCK_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    register_service(
        hass, DOMAIN, "unblock_site", unblock_site, schema=SITE_BLOCK_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )


PLAY_ON_TV_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): vol.Any(cv.string, vol.All(cv.ensure_list, vol.Length(min=1, max=1), [cv.string])),
        vol.Required("what"): cv.string,
        vol.Optional("profile"): vol.Any(None, cv.string),
    }
)


def _register_play_on_tv(hass: HomeAssistant) -> None:
    """hearth.play_on_tv: a URL, a video or an app on a paired Hearth TV, handed over with its next status answer."""

    def tv_of(hub: HearthHub, given: str) -> str:
        """The TV's Hearth device id, also from its Home Assistant device id (a device selector gives that)."""
        if given in hub.devices:
            device_id = given
        else:
            device = dr.async_get(hass).async_get(given)
            device_id = next(
                (
                    ident
                    for domain, ident in (device.identifiers if device else ())
                    if domain == DOMAIN and ident in hub.devices
                ),
                None,
            )
        if device_id is None:
            raise ServiceValidationError(f"{given} isn't one of the household's Hearth devices")
        if not hub.has_cap(device_id, CAP_PLAY):
            name = hub.devices[device_id].get("name") or device_id
            # A TV whose Hearth doesn't take plays yet says so in its caps: refused now, not left to expire unanswered
            if hub.kind(device_id) == KIND_TV:
                raise ServiceValidationError(f"{name} can't be sent something to play: its Hearth doesn't take plays")
            raise ServiceValidationError(f"{name} isn't a TV")
        return device_id

    def profile_of(hub: HearthHub, device_id: str, given: str | None) -> str | None:
        """A TV profile id as Hearth reports it (user:10), also from a person mapped to one."""
        if not given:
            return None
        given = given.strip()
        if is_profile_id(given):
            return given
        household = hub.household
        if given not in household.people():
            raise ServiceValidationError(f"{given} is neither a TV profile id (user:10) nor one of the household's people")
        # This TV's own keys: the same person is user 10 on one TV and user 12 on another
        theirs = sorted(p for p, who in household.device_profile_people(device_id).items() if who == given)
        if len(theirs) > 1:
            reported = household.tv_profiles(device_id)
            theirs = [p for p in theirs if p in reported] or theirs
        if len(theirs) != 1:
            raise ServiceValidationError(
                f"{given} has {'no' if not theirs else 'more than one'} TV profile here: give the profile id"
            )
        return theirs[0]

    @callback
    def play_on_tv(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        hub: HearthHub = entries[0].runtime_data
        given = call.data["device_id"]
        device_id = tv_of(hub, given[0] if isinstance(given, list) else given)
        target = what_to_play(call.data["what"])
        if target is None:
            raise ServiceValidationError("Give a link, a YouTube video (an id or a link) or an app's package name")
        profile_id = profile_of(hub, device_id, call.data.get("profile"))
        if not hub.connected(device_id):
            raise ServiceValidationError(f"{hub.devices[device_id].get('name') or device_id} isn't connected")
        # In the TV's state document from now on: its next status answer carries it
        command = hub.commands.play(device_id, target, profile_id)
        return {"id": command.id, "device_id": device_id, "expires": command.expires.isoformat()}

    register_service(
        hass, DOMAIN, "play_on_tv", play_on_tv, schema=PLAY_ON_TV_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )


def _register_watch_services(hass: HomeAssistant) -> None:
    """A kids profile's YouTube: its started videos, the weekly digest, and the parent's blocks (watch.py)."""

    def household_of(person: str | None):
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Hearth isn't set up")
        household = entries[0].runtime_data.household
        if person is not None and person not in household.youtube_people():
            raise ServiceValidationError(f"{person} has no TV profile in Hearth")
        return household

    @callback
    def get_watch_log(call: ServiceCall) -> ServiceResponse:
        person = call.data["person"]
        household = household_of(person)
        days = call.data.get("days")
        since = dt_util.now() - timedelta(days=days) if days else None
        return {
            "person": person,
            "entries": household.watch.recent(person, call.data["limit"], since),
            "blocked": household.watch.blocked(person),
        }

    @callback
    def watch_digest(call: ServiceCall) -> ServiceResponse:
        person = call.data.get("person")
        household = household_of(person)
        people = [person] if person else household.youtube_people()
        digests = [household.watch.digest(p, household.person_name(p), call.data["days"]) for p in people]
        return {
            "days": call.data["days"],
            "people": digests,
            "summary": "\n\n".join(d["summary"] for d in digests) or "No one has a TV profile in Hearth.",
        }

    def blocking(kind: str, field: str, parse, add: bool):
        @callback
        def handle(call: ServiceCall) -> None:
            household = household_of(call.data["person"])
            item = parse(call.data[field])
            if item is None:
                raise ServiceValidationError(f"Not a YouTube {field.replace('_', ' ')}: {call.data[field]}")
            if add:
                if not household.watch.block(call.data["person"], kind, item, call.data.get("label")):
                    if len(household.watch.blocked(call.data["person"])[kind]) >= MAX_BLOCKS:
                        raise ServiceValidationError(f"The list is full ({MAX_BLOCKS})")
            else:
                household.watch.unblock(call.data["person"], kind, item)

        return handle

    register_service(
        hass, DOMAIN, "get_watch_log", get_watch_log, schema=GET_WATCH_LOG_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    register_service(
        hass, DOMAIN, "watch_digest", watch_digest, schema=WATCH_DIGEST_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    for kind, field, parse in (
        (VIDEOS, "video", video_id_of),
        (CHANNELS, "channel", channel_id_of),
        (WORDS, "word", clean_word),
    ):
        name = kind.rstrip("s")
        schema = vol.Schema(
            {
                vol.Required("person"): cv.entity_id,
                vol.Required(field): cv.string,
                **({vol.Optional("label"): cv.string} if kind != WORDS else {}),
            }
        )
        unschema = vol.Schema({vol.Required("person"): cv.entity_id, vol.Required(field): cv.string})
        register_service(hass, DOMAIN, f"block_{name}", blocking(kind, field, parse, True), schema=schema)
        register_service(hass, DOMAIN, f"unblock_{name}", blocking(kind, field, parse, False), schema=unschema)
    # The adults' Undo on a chore's notice (todos.py)
    todo_ws.async_register_services(hass)
    # The weekly schedule (weekly.py)
    weekly_ws.async_register_services(hass)


async def async_setup_entry(hass: HomeAssistant, entry: HearthConfigEntry) -> bool:
    # A household again: the device views no longer say the last one was removed (api.py)
    clear_removed(hass)
    _check_profile_keys(hass, entry)
    _migrate_offer_more(hass, entry)
    _retire_share_app_data(hass, entry)
    old_chores = _migrate_chores(hass, entry)
    # The retired shared app catalog's options and copy go once; corrections an adult queued become overrides
    await async_migrate_catalog(hass, entry)
    hub = HearthHub(hass, entry)
    await hub.async_load()
    if old_chores:
        hub.household.todos.queue_imports(old_chores)
    _give_push_topics(hass, entry, hub)
    _retire_video(hass, entry, hub)
    # Messaging counts toward daily time (the time model), once
    if (counted := count_messaging(dict(entry.options))) is not None:
        hass.config_entries.async_update_entry(entry, options=counted)
    entry.runtime_data = hub
    # A pause running when Home Assistant stopped goes on (pause.py)
    await async_load_pauses(hass)
    # A Parent PIN lockout running when Home Assistant stopped goes on (hub.py)
    from .hub import async_load_pin_lockouts

    await async_load_pin_lockouts(hass)
    await hub.household.school.async_refresh()
    hub.household.recompute()
    # Glint Panels are Mantel's (mantel.py): Hearth serves none, whatever an old entry's options say. Its old panel
    # store and panel devices go once Mantel has taken every panel
    await mantel.async_retire_panels(hass, entry)
    # An offer to make someone an adult still open: its buttons work again (or it goes, settled meanwhile)
    await hub.adult_offers.async_restore()
    # The views stay registered for Home Assistant's lifetime (aiohttp can't take one away); with no entry
    # loaded they answer that Hearth isn't set up
    if not hass.data.get(_VIEWS_REGISTERED):
        async_register_views(hass)
        async_register_commands(hass)
        panel.async_register_commands(hass)
        todo_ws.async_register_commands(hass)
        weekly_ws.async_register_commands(hass)
        client_settings_ws.async_register_commands(hass)
        glint_api.async_register_commands(hass)
        hass.data[_VIEWS_REGISTERED] = True
    # Hearth's page in the sidebar, while the household is set up
    await panel.async_register_panel(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await _panel_platforms(hass, entry)
    # Each person's device gets its owner label once, now or when it's made (owner_labels.py)
    from .owner_labels import OwnerLabels

    owner_labels = OwnerLabels(hass, entry.entry_id, hub.household.person_name)
    await owner_labels.async_load()
    entry.async_on_unload(owner_labels.async_start())
    # A pool that's gone (the retired Video pool) leaves its entities behind, unavailable for good: remove them
    if gone := async_prune_group_entities(hass, hub):
        _LOGGER.info("Hearth: removed %d entities of pools that are gone: %s", len(gone), ", ".join(gone))

    @callback
    def recompute(_now) -> None:
        hub.household.recompute()

    async def school_then_recompute(_now=None) -> None:
        """Today's school-day answer again (the calendar is asked once a day), then everyone's limits."""
        await hub.household.school.async_refresh()
        hub.household.recompute()

    # A new day starts at midnight; budgets, bonuses and quiet devices are looked at again every minute
    entry.async_on_unload(async_track_time_change(hass, school_then_recompute, hour=0, minute=0, second=1))
    entry.async_on_unload(async_track_time_interval(hass, school_then_recompute, timedelta(hours=1)))
    if school := hub.household.school.watched_entities():
        entry.async_on_unload(async_track_state_change_event(hass, school, school_then_recompute))
    entry.async_on_unload(async_track_time_interval(hass, recompute, timedelta(minutes=1)))

    # Where the kids are (places.py): whenever a tracker, a person or a place's zone changes, and every minute (a
    # reading goes stale without a change). Then who they're with and the standing rules (presence.py): the adults'
    # person entities are watched too
    @callback
    def places_update(_event_or_now=None) -> None:
        hub.household.places.update()
        hub.household.presence.update()

    entry.async_on_unload(async_track_time_interval(hass, places_update, timedelta(minutes=1)))
    watched = sorted(set(hub.household.places.watched_entities()) | set(hub.household.presence.watched_entities()))
    if watched:
        entry.async_on_unload(async_track_state_change_event(hass, watched, places_update))
    places_update()

    # The schedule (day types, School time off and back, the website list): every minute, and once now
    async def schedule_tick(_now=None) -> None:
        await hub.household.scheduler.async_tick()

    entry.async_on_unload(async_track_time_interval(hass, schedule_tick, timedelta(minutes=1)))
    entry.async_create_background_task(hass, schedule_tick(), "hearth schedule")

    # Family Safety allowed hours Hearth moved on a weekday's setting (upstream's has no today-only change) are
    # watched, and put back after midnight or after a start that missed it; Family Safety extra time whose write
    # failed is looked for, and adopted if Microsoft applied it anyway (native_sync.py); Hearth's locks by whole hours
    # (upstream's lock_platform takes no end) are ended at midnight (enforce.py): every minute
    async def fs_windows_tick(_now=None) -> None:
        # Each part on its own: one failing (Microsoft down, a plain client error) never skips the others that minute
        for name, part in (
            ("allowed hours", hub.household.sync.async_windows_tick),
            ("extra time looked for", hub.household.sync.async_pending_tick),
            ("lock ends", hub.household.enforcement.async_lock_ends_tick),
        ):
            try:
                await part()
            except Exception as err:  # noqa: BLE001 - tried again next minute
                _LOGGER.warning("Hearth's Family Safety minute (%s) failed, tried again next minute: %s", name, err)

    entry.async_on_unload(async_track_time_interval(hass, fs_windows_tick, timedelta(minutes=1)))

    # TV off means Xbox off (xbox_off.py): a console on with its TV set off for 5 minutes is turned off; looked
    # at every minute
    async def xbox_off_tick(now) -> None:
        await hub.household.xbox_off.async_tick(dt_util.as_utc(now))

    entry.async_on_unload(async_track_time_interval(hass, xbox_off_tick, timedelta(minutes=1)))

    # Bedtime kept in step in Family Link and Family Safety (bedtime_sync.py): each minute (confirm what was written,
    # retry, see a parent's change), just after midnight (the new day's tonight), at 03:10 (the daily check), and when
    # extra time at bedtime ends (tonight's Family Link entry may be written again then)
    @callback
    def bedtime_sync(_event_or_now=None) -> None:
        hub.household.bedtime_sync.reconcile()

    entry.async_on_unload(async_track_time_interval(hass, bedtime_sync, timedelta(minutes=1)))
    entry.async_on_unload(async_track_time_change(hass, bedtime_sync, hour=0, minute=1, second=0))
    entry.async_on_unload(async_track_time_change(hass, bedtime_sync, hour=3, minute=10, second=0))
    entry.async_on_unload(hass.bus.async_listen(EVENT_BEDTIME_BACK, bedtime_sync))

    # The parents' own daily limits next to Hearth's budgets (native_limits.py, read only): every 10 minutes; the
    # adults are told what was seen on two looks in a row
    @callback
    def native_limits_check(_now=None) -> None:
        hub.household.native_limits.check()

    entry.async_on_unload(async_track_time_interval(hass, native_limits_check, timedelta(minutes=10)))
    # The kids' to-do lists (todos.py): today's grants' notices back after a restart; the old Chores earn time lists
    # brought in once Home Assistant has started (their entities are there then); and each midnight, old marks go
    todos = hub.household.todos
    todos.start()
    if todos.imports:

        async def import_old_chores(_hass: HomeAssistant) -> None:
            await todos.async_import()

        entry.async_on_unload(async_at_started(hass, import_old_chores))

        # A list that couldn't be read then (its integration not loaded yet, unavailable) is tried again every 10
        # minutes until every row is brought in or found gone
        async def import_old_chores_again(_now=None) -> None:
            if todos.imports and hass.state is CoreState.running:
                await todos.async_import()

        entry.async_on_unload(async_track_time_interval(hass, import_old_chores_again, timedelta(minutes=10)))

    @callback
    def todos_new_day(_now) -> None:
        todos.new_day()

    entry.async_on_unload(async_track_time_change(hass, todos_new_day, hour=0, minute=0, second=5))

    # App categories (categories.py): apps a kid uses that Hearth doesn't know yet are looked up one at a time (a
    # store's genre, then maybe the owner's AI Task); a new answer places apps again
    book = hub.household.categories_book
    book.on_change = hub.household.recompute
    book.start(lambda job: entry_task(hass, entry.entry_id, job, "hearth app categories"))
    entry.async_on_unload(book.stop)

    # A group running out no longer makes an offered request: where the household chose it, its suggestion goes to
    # the adults' phones instead (suggest_push.py), so one run-out is one notification
    hub.suggest_push.start()
    entry.async_on_unload(hub.suggest_push.stop)
    # The history log (history.py): what ran out, what was asked and offered, and the answers
    history = hub.household.history
    entry.async_on_unload(hass.bus.async_listen(EVENT_BUDGET_REACHED, from_here(history.on_budget_reached)))
    entry.async_on_unload(hass.bus.async_listen(EVENT_MORE_TIME_REQUESTED, from_here(history.on_requested)))
    entry.async_on_unload(hass.bus.async_listen(EVENT_MORE_TIME_ANSWERED, from_here(history.on_answered)))

    @callback
    def family_safety_request(event) -> None:
        """A request made on an Xbox or a PC: an ask for the person whose Family Safety account it is."""
        account = event.data.get("account_id")
        if event.data.get("request_id"):
            # Known: the Pending Requests sensor's diff won't announce it again (fs_requests.py)
            hub.fs_requests.event_seen(None if account in (None, "") else str(account), str(event.data["request_id"]))
        if account in (None, ""):
            return
        for enforcer in enforcers_from_options(hub.entry.options):
            if enforcer.kind == FAMILY_SAFETY and fs_account_of(hass, enforcer.entity_id) == str(account):
                hub.asks.from_family_safety(enforcer.person, dict(event.data))
                return

    entry.async_on_unload(hass.bus.async_listen(EVENT_FS_REQUEST, from_here(family_safety_request)))

    @callback
    def family_safety_resolved(event) -> None:
        """A Family Safety request answered: in the Family Safety app (via app), its ask closes as answered there;
        answered by Hearth itself (via service), nothing more to do."""
        if not event.data.get("request_id"):
            return
        hub.fs_requests.resolved_seen(str(event.data["request_id"]))
        if event.data.get("via") == "service":
            return
        hub.asks.resolved_elsewhere(str(event.data["request_id"]), event.data.get("outcome"), event.data.get("minutes"))

    entry.async_on_unload(hass.bus.async_listen(EVENT_FS_RESOLVED, from_here(family_safety_resolved)))

    # The released Family Safety fires no request events: its Pending Requests sensors are read instead, on each
    # change and every minute (a request gone a while is resolved), once now (fs_requests.py)
    @callback
    def pending_requests_filter(event_data) -> bool:
        return event_data.get("entity_id") in hub.fs_requests.watched

    @callback
    def pending_requests_changed(_event=None) -> None:
        hub.fs_requests.check()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_STATE_CHANGED, pending_requests_changed, event_filter=pending_requests_filter)
    )
    entry.async_on_unload(async_track_time_interval(hass, pending_requests_changed, timedelta(minutes=1)))
    pending_requests_changed()

    @callback
    def parent_change_filter(event_data) -> bool:
        return event_data.get("entity_id") in hub.household.sync.watched

    @callback
    def parent_change(event) -> None:
        """An entity of a held app, device, Switch or platform changed: maybe a parent's change in their own app."""
        hub.household.recompute()

    entry.async_on_unload(
        hass.bus.async_listen(EVENT_STATE_CHANGED, parent_change, event_filter=parent_change_filter)
    )
    # And whenever a screen time source changes
    if entities := hub.household.source_entities():
        entry.async_on_unload(async_track_state_change_event(hass, entities, recompute))
    async def phone_answer(event) -> None:
        """A button on a phone notification: an attention item's (HEARTH_ACT|<key>|<n>), a request's
        (HEARTH_MORE|<id>|<minutes>) or a new app's Sort (HEARTH_APP|<group>|<package>)."""
        action = str(event.data.get("action") or "")
        if action.startswith(ANSWER_PREFIX):
            # An answer button (hearth.notify v2): anyone the notice reached, a kid too; nothing runs
            user = await hass.auth.async_get_user(event.context.user_id) if event.context.user_id else None
            hub.attention.answer(action, user)
            return
        if not action.startswith((ASK_ACTION_PREFIX, ACTION_PREFIX, ACT_PREFIX)):
            return
        # Only an adult's (or an administrator's) phone answers or sorts: a kid with Home Assistant on their own phone
        # can fire the same action, for their own ask
        user = await hass.auth.async_get_user(event.context.user_id) if event.context.user_id else None
        if not is_adult_user(hass, hub, user):
            _LOGGER.warning("A Hearth notification action from someone who isn't an adult was ignored")
            return
        # An item's action, run as that adult when the item reached them
        if await hub.attention.act(action, user):
            return
        # A request for more time: the first adult's answer decides
        if hub.asks.phone_answer(action, event.context.user_id):
            return
        if not action.startswith(ACTION_PREFIX):
            return
        parts = action.split("|", 2)
        if len(parts) == 3:
            hub.household.sort_app(parts[2], parts[1])

    entry.async_on_unload(hass.bus.async_listen("mobile_app_notification_action", phone_answer))
    # "Something changed" pings to the phones, when a push server is set
    hub.push.start()
    entry.async_on_unload(hub.push.stop)
    hub.waits.start()
    entry.async_on_unload(hub.waits.stop)
    # A paired TV's phone approvals: the phones' answers (any Home Assistant user's) end them
    hub.switch_approvals.start()
    entry.async_on_unload(hub.switch_approvals.stop)
    hub.parent_approvals.start()
    entry.async_on_unload(hub.parent_approvals.stop)
    # Glint phones' agent results: the waiting tool calls hear them, the inbox is pruned (glint_agent.py)
    hub.glint_agent.start()
    entry.async_on_unload(hub.glint_agent.stop)
    # Each person entity labelled adult or kid from the household's roles, for other integrations (roles_mirror.py)
    from . import roles_mirror

    entry.async_on_unload(roles_mirror.start(hass, lambda: entry.options.get(CONF_ROLES, {})))
    # Mantel's Parent PIN check (an in-process signal) and its kids' time event (mantel.py)
    entry.async_on_unload(mantel.start_pin_check(hass, hub))
    entry.async_on_unload(mantel.start_kids_time_event(hass, hub))
    # People and groups come from the entry: when it changes (options, a phone paired), its entities are made again;
    # a change of only the settings each look reads applies live (LIVE_OPTIONS)
    hub.applied = (dict(entry.data), dict(entry.options))
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


def _give_push_topics(hass: HomeAssistant, entry: HearthConfigEntry, hub: HearthHub) -> None:
    """Devices that get pings but have no topic (phones paired before push existed) get one now: after the hub
    loaded what each device last said (its caps), before the update listener, so it doesn't reload."""
    devices = entry.data.get(CONF_DEVICES, {})
    missing = {d for d, device in devices.items() if not device.get(CONF_PUSH_TOPIC) and hub.has_cap(d, CAP_PUSH)}
    if not missing:
        return
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_DEVICES: {
                device_id: ({**d, CONF_PUSH_TOPIC: new_topic()} if device_id in missing else d)
                for device_id, d in devices.items()
            },
        },
    )


def _migrate_offer_more(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """Configure > Offer more time's pairs (offer_more) become pushed suggestions with their amounts (suggest_push):
    before the update listener, so it doesn't reload."""
    if (options := suggest_push.migrated(entry.options)) is not None:
        hass.config_entries.async_update_entry(entry, options=options)


def share_app_data_retired(options: dict) -> dict | None:
    """The options without who shares app data (share_app_data, and tile_exchange_share before it: no client shares
    any more); None when neither is there."""
    if CONF_SHARE_APP_DATA not in options and CONF_SHARE_APP_DATA_OLD not in options:
        return None
    return {k: v for k, v in options.items() if k not in (CONF_SHARE_APP_DATA, CONF_SHARE_APP_DATA_OLD)}


def _retire_share_app_data(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """Who shares app data goes, once: before the update listener, so it doesn't reload."""
    if (options := share_app_data_retired(dict(entry.options))) is not None:
        hass.config_entries.async_update_entry(entry, options=options)


def _retire_video(hass: HomeAssistant, entry: HearthConfigEntry, hub: HearthHub) -> None:
    """The built-in Video pool goes and each app is in one pool (limits.retire_video), once: after the budgets are
    loaded (a Video budget keeps a pool of that name), before the update listener, so it doesn't reload."""
    if (options := retire_video(dict(entry.options), hub.household.limits.data.budgets)) is not None:
        hass.config_entries.async_update_entry(entry, options=options)


def _migrate_chores(hass: HomeAssistant, entry: HearthConfigEntry) -> list[dict]:
    """Configure > Chores earn time (the old chores option) goes: its rows are brought into the kids' to-do lists
    (todos.py). Before the update listener, so it doesn't reload."""
    if (moved := migrated_options(dict(entry.options))) is None:
        return []
    options, rows = moved
    hass.config_entries.async_update_entry(entry, options=options)
    return rows


def _check_profile_keys(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """TV profiles mapped by a bare key ("user:10", before 2026.11.07) match nothing: the serial is each TV's own, so
    the same key was a different kid on each TV. A repair issue asks an adult to pick them again (by name) until the
    options hold none."""
    old = legacy_keys(entry.options.get(CONF_PROFILES, {}))
    if not old:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_PROFILE_KEYS)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_PROFILE_KEYS,
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_PROFILE_KEYS,
        translation_placeholders={"keys": ", ".join(old)},
    )


async def _panel_platforms(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """Each TV's Share Bluetooth switch: once there's a TV that can, else when a TV first says it can share its
    Bluetooth, so a household without one loads no switch platform."""

    async def load() -> None:
        if hass.data.get(_PANEL_PLATFORMS_LOADED) or entry.state is not ConfigEntryState.LOADED:
            return
        hass.data[_PANEL_PLATFORMS_LOADED] = True
        await hass.config_entries.async_forward_entry_setups(entry, PANEL_PLATFORMS)

    # A TV's Share Bluetooth switch, for a TV that can (its cap bluetooth_proxy): once the household is loaded (not
    # during its setup, which stays as quick as without one), or when a TV first says it can
    hub = entry.runtime_data
    if any(hub.kind(device_id) == KIND_TV and hub.has_cap(device_id, CAP_BT_PROXY) for device_id in hub.devices):

        @callback
        def state_changed() -> None:
            if entry.state is ConfigEntryState.LOADED:
                entry.async_create_task(hass, load())

        entry.async_on_unload(entry.async_on_state_change(state_changed))

    @callback
    def capable() -> None:
        entry.async_create_task(hass, load())

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_BT_CAPABLE, capable))


def live_options() -> frozenset[str]:
    """The settings that only change what the next look reads (nothing made at setup reads them, no entity or
    listener comes or goes with them): a change of only these applies at once, with a look (recompute), not a reload.
    The look's SIGNAL_PEOPLE moves each device's state document on, so a TV's wait hears it too."""
    from .always_allowed import CONF_ALWAYS_ALLOWED, CONF_ALWAYS_ALLOWED_BEDTIME
    from .apps import CONF_ASK_NOTIFY
    from .backstop import CONF_FL_BACKSTOP_MARGIN
    from .const import CONF_YOUTUBE_BAND
    from .late_devices import CONF_LATE_DEVICES
    from .limits import CONF_APP_GROUPS
    from .presence_rules import CONF_AWAY_MESSAGES, CONF_AWAY_MESSAGES_APPS
    from .suggest_push import CONF_SUGGEST_PUSH
    from .voice_may import CONF_VOICE

    return frozenset({
        CONF_ALWAYS_ALLOWED, CONF_ALWAYS_ALLOWED_BEDTIME, CONF_ASK_NOTIFY, CONF_FL_BACKSTOP_MARGIN,
        CONF_APP_GROUPS, CONF_YOUTUBE_BAND, CONF_LATE_DEVICES, CONF_AWAY_MESSAGES, CONF_AWAY_MESSAGES_APPS,
        CONF_SUGGEST_PUSH, CONF_VOICE,
    })


async def _async_entry_updated(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """The entry changed: a change of only live settings (live_options) is a look; anything else (the entry's data,
    another setting) reloads the household."""
    hub = entry.runtime_data
    before = getattr(hub, "applied", None)
    data, options = dict(entry.data), dict(entry.options)
    if before is not None and before[0] == data:
        changed = {k for k in set(before[1]) | set(options) if before[1].get(k) != options.get(k)}
        if changed <= live_options():
            hub.applied = (data, options)
            if changed:
                hub.household.recompute()
            return
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HearthConfigEntry) -> bool:
    # Work under way (a Family Link write, a store write) finishes first, so the flush saves what it did
    await async_wait_for_entry_tasks(hass, entry.entry_id)
    # TVs Hearth paused or muted for a voice assistant play again or get their sound back (tv_duck.py)
    tv_duck.end_all(hass)
    await entry.runtime_data.async_flush()
    platforms = [*PLATFORMS, *PANEL_PLATFORMS] if hass.data.pop(_PANEL_PLATFORMS_LOADED, False) else PLATFORMS
    return await hass.config_entries.async_unload_platforms(entry, platforms)


async def async_remove_entry(hass: HomeAssistant, entry: HearthConfigEntry) -> None:
    """The household is deleted: Hearth's page goes from the sidebar. (A reload keeps it, so changing a setting there
    doesn't send you away.) The adult and kid labels come off the person entities (roles_mirror.py). The Glint Panels
    are Mantel's: an old panel store left for it to adopt stays."""
    if entry.source != SOURCE_IGNORE:
        mark_removed(hass)
    panel.async_remove_panel(hass)
    from . import roles_mirror

    roles_mirror.remove(hass)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HearthConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Deleting a Hearth device removes it from the household: its secret stops working at once. A person's device
    goes with their mapping, so it can only be removed there. A Glint Panel's device left from before Mantel took the
    panels may go: Hearth serves no panel, and an old panel store left for Mantel is never touched."""
    for domain, device_id in device.identifiers:
        if domain == DOMAIN:
            if device_id.startswith("person:"):
                return False
            if device_id.startswith(mantel.PANEL_IDENTIFIER_PREFIX):
                continue
            await entry.runtime_data.async_remove_device(device_id)
    return True
