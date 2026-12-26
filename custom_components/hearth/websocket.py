"""The household at a glance, for an adult's app on Home Assistant's WebSocket (docs/home-assistant-integration.md,
Household summary): people with their screen time and locks, the Hearth devices with what's on, and the devices waiting
to pair. `hearth/household` answers once; `hearth/household/subscribe` answers the same and sends it again whenever it
changes (at most every SEND_EVERY). Administrators and adults on Hearth's page (auth.py). Contract 2 adds each person's
headline, lines and actions and the household's (glance.py). Nothing here is needed for the entities and services, which
stay as they are.

A person's own Home Assistant user (a kid's, say) gets only their own: `hearth/me` (and `hearth/me/subscribe`) answers
the document a paired phone of theirs gets, and `hearth/ask` asks for more time for them, as their device would. Nothing
else here is open to them.
"""

from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import CONF_KIND, CONF_MEDIA_PLAYERS, CONF_PERSON, CONF_ROLES, CONTRACT, DOMAIN, SIGNAL_DEVICE_ADDED, KIND_TV, SIGNAL_PAIRINGS, SIGNAL_PEOPLE, SIGNAL_STATUS, SIGNAL_WATCH
from .counting import ALL
from .asks import AMOUNTS, VIA_HOME_ASSISTANT, AskError
from .budgets import budget_rows, half_day_budget
from .limits import GAMES, OTHER
from .media import media_rooms
from .adult_offer import note_refused
from .auth import is_adult_user
from .glance import app_name_guess, duration, household_glance, person_glance
from .grants import APP
from .places import SIGNAL_PLACES
from .targets import kind_of_target, target_of_counted, targets_of, with_time_left

SEND_EVERY = timedelta(seconds=2)


def _minutes(seconds: float) -> int:
    return int(round(seconds / 60))


def summary(hub) -> dict[str, Any]:
    """The whole household, as one JSON object."""
    household = hub.household
    roles: dict[str, str] = dict(hub.entry.options.get(CONF_ROLES, {}))
    adults = {p for p, r in roles.items() if r == "adult"}
    profiles = household.profile_people()  # option key (a household ref, or one TV's key) -> person
    now = dt_util.now()
    today = now.date().isoformat()
    asks = [ask.approval_view(household.person_name) for ask in hub.asks.pending()]
    people = []
    groups_of_item = household.membership()
    for person in sorted(set(household.people()) | adults | set(roles)):
        day = household.days.get(person)
        groups = []
        for group in household.groups:
            state = day.limits.get(group.id) if day else None
            used = day.groups.get(group.id, 0.0) if day else 0.0
            # Every second used, Unlimited's too (used is the counted part)
            total = (day.raw_groups or day.groups).get(group.id, 0.0) if day else 0.0
            if (state is None or state.budget_min is None) and not used and not total:
                continue
            groups.append(
                {
                    "id": group.id,
                    "name": group.name,
                    # Counted against the day's time (Unlimited's minutes left out)
                    "used_minutes": _minutes(used),
                    # Every minute used today, Unlimited's too; and the part of it used while Unlimited (not counted)
                    "total_minutes": max(_minutes(total), _minutes(used)),
                    "unlimited_minutes": max(0, _minutes(total) - _minutes(used)),
                    # What can actually be used (time_model.py: a category's is never more than daily time left)
                    "minutes_left": state.shown_left if state else None,
                    # What holds it (0: held): a category's may be more than daily time left
                    "held_left": state.minutes_left if state else None,
                    # Daily time: today's base time and bonus time. A category: its limit as set and what a raised
                    # limit adds today (null budget: no limit)
                    "budget": state.budget_min if state else None,
                    "bonus": state.bonus_min if state else 0,
                    # Of the bonus, what chores earned today (todos.py)
                    "bonus_chores": state.bonus_chores if state else 0,
                    "bonus_left": state.bonus_left if state else 0,
                    "raised": state.raised.view() if state and state.raised is not None else None,
                }
            )
        limited = any(g["minutes_left"] is not None for g in groups)
        people.append(
            {
                "id": person,
                "name": household.person_name(person),
                # As set on Hearth's page (kind_set); else a kid when they have limits, anyone else a person
                "kind": roles.get(person) or ("kid" if limited else "person"),
                "kind_set": person in roles,
                "tv_profiles": sorted(p for p, who in profiles.items() if who == person),
                # Daily time: the one total across every device and source
                "all": next((g for g in groups if g["id"] == ALL), None),
                "groups": groups,
                # Today's time as people are shown it: daily time left, bonus time, category limits, Unlimited
                # (docs/contracts/time-model.md)
                "time": household.time_view(person),
                "locked": bool(day and day.locked),
                "locked_by": list(day.locked_by) if day else [],
                # TVs where Google TV's own Kids daily limit holds them (Hearth can't lift it)
                "google_tv_limit": [
                    hub.devices[d].get("name") or d for d in household.google_tv_limits(person)
                ],
                # What other parental controls hold of theirs now (family_link, family_safety, nintendo)
                "held": bool(held := household.enforcement.held_for(person)),
                "held_by": sorted(k for k, v in held.items() if v.get("held")),
                # An adult's allows (hearth.allow), and a parent's changes in their own apps that lift one of
                # Hearth's holds (grants.py)
                "allows": household.allow_views(person),
                # An adult's pauses of one app or group (hearth.pause with app or group), apart from the family pause
                "pauses": household.app_pause_views(person),
                # Their devices by id, for extra time on one device; and that extra time now
                "targets": targets_of(household, person),
                "device_extras": household.device_extra_views(person),
                # An app's grant carries the app's name when Hearth knows it
                "grants": _grant_views(household, person),
                # Google's own daily limit per Family Link device, Microsoft's allowance per platform
                "first_party": household.sync.first_party(person),
                # Per parental control: what's held, the last error and what Hearth last did
                "sync": _sync_view(household, person),
                # Requests answered in a first-party app lately
                "answered_elsewhere": hub.asks.answered_elsewhere(person),
                # pause, lock {by, until}, next_lock {at, by, kind}: as in the person's state document
                **household._locks_document(person, day),
                "playing": [_playing_view(p, now, groups_of_item) for p in (day.playing if day else [])],
            }
        )
        # Every group's budget on school days and other days (null: no limit), with or without one, so an adult's app
        # can switch one on (budgets.py); and which of the two a half day uses
        people[-1]["budgets"] = budget_rows(household, person)
        people[-1]["budgets_per_weekday"] = any(row["per_weekday"] for row in people[-1]["budgets"])
        people[-1]["half_day_budget"] = half_day_budget(household, person)
        # A kid's to-do list today and their money balance (todos.py)
        # Bedtime kept in step in Family Link and Family Safety (bedtime_sync.py), for a kid it's for
        if person in household.bedtime_sync.kids():
            people[-1]["bedtime_sync"] = household.bedtime_sync.view(person)
        # The parents' own daily limits per weekday next to Hearth's budget, as of the last look (native_limits.py)
        if native := household.native_limits.view(person):
            people[-1]["native_limits"] = native
        if person in household.todos.kids():
            people[-1]["todo"] = household.todos.counts(person)
            people[-1]["balance_cents"] = household.todos.balance_cents(person)
            # Any change to the lists or the ledger (an edit elsewhere): read hearth/todo/list again
            people[-1]["todo_version"] = household.todos.version
        # Today's minutes per counted device and per app or title (each device's time once, as counted)
        if day is not None:
            people[-1]["devices_today"], people[-1]["apps_today"] = _today_by_device_and_app(household, person, day)
        # The last 7 local days, newest first: minutes per group (today's live; {} for a day not recorded), what ran
        # out, bonus minutes, asks and the day's budget per group (history.py)
        people[-1]["week"] = household.history.week(
            person, household.day_minutes(day) if day else {}, now, lambda d, p=person: household.budget_on(p, d),
            household.day_used_minutes(day) if day else {},
        )
        # Today's School time window, on a school or half day ({start, end}, local), for "no school time today"
        if (window := household.scheduler.window_today(person, now)) is not None:
            people[-1]["school_time"] = {"start": window[0].isoformat(), "end": window[1].isoformat()}
        # Today's bedtime from their lock entities ({start: tonight, end: this morning's wake}, local): the day strip
        # runs from wake to bed (6:00 to 22:00 without it)
        if (bedtime := household.bedtime_today(person, now)) is not None:
            people[-1]["bedtime"] = bedtime
        # The weekly schedule now (weekly.py): the mode, the next change, tonight's bedtime and the day used; only
        # while their schedule has changes
        if (scheduled := household.schedule_view(person)) is not None:
            people[-1]["schedule"] = scheduled
        # All screen time today as one part per pool plus "other" (apps in no pool): an app is in one pool, so the
        # parts add up to All's used minutes
        people[-1]["all_by_pool"] = _all_by_pool(household, people[-1])
        # Each device with the time actually left there: Hearth's or the device's own limit, whichever is less
        people[-1]["targets"] = with_time_left(household, person, people[-1])
        # Where a kid is, by name only (no coordinates): every reader of the summary is an adult (_may_read)
        if (place := household.places.summary(person)) is not None:
            people[-1]["place"] = place
        # Who a kid is with and whether they're out without an adult, by name only, and what a standing rule keeps
        # open for them (presence.py): adults only, as above
        if (presence := household.presence.page(person)) is not None:
            people[-1]["presence"] = presence
        if people[-1].get("pause") and (ends_on := household.pause_view(person)):
            people[-1]["pause"] = {**people[-1]["pause"], "ends_on": ends_on}
        # School time taken off for them today (hearth.school_time_off), for the page's "School time is back"
        offs_today = [o for o in household.off_views(person) if o["date"] == today]
        if offs_today:
            people[-1]["school_time_off"] = offs_today
        # Contract 2: what an adult's app shows of them, by Hearth's rules (glance.py)
        people[-1].update(
            person_glance(
                people[-1],
                [a for a in asks if a["person"] == person],
                people[-1]["allows"],
                offs_today,
                now,
                people[-1]["grants"],
                people[-1]["answered_elsewhere"],
                _suggest_hints(hub, person, people[-1], now),
            )
        )
    devices = []
    for device_id, device in sorted(hub.devices.items()):
        status = hub.state(device_id).status or {}
        tv = device.get(CONF_KIND) == KIND_TV
        devices.append(
            {
                "id": device_id,
                "name": device.get("name"),
                "kind": device.get(CONF_KIND),
                "connected": hub.connected(device_id),
                "screen": status.get("screen"),
                "app": status.get("app"),
                "media_title": status.get("media_title"),
                "media_app": status.get("media_app"),
                "profile": status.get("profile") if tv else None,
                "media_player": hub.entry.options.get(CONF_MEDIA_PLAYERS, {}).get(device_id),
                "kids_profile": status.get("kids_profile"),
                # Contract 3: the client it paired with ({"id", "companions"}, null before) and its checks, for display
                "client": device.get("client"),
                "checks": hub.checks(device_id),
                "person": household.profile_person(device_id, status["profile_id"])
                if tv and status.get("profile_id")
                else device.get(CONF_PERSON),
            }
        )
    approvals = asks + [
        {
            "type": "pairing",
            "device_name": p.name,
            "device_kind": p.kind,
            "code": p.code,
            "expires": p.expires.isoformat(),
            "client": (p.client or {}).get("id"),
            "companions": list((p.client or {}).get("companions") or []),
        }
        for p in hub.pending_pairings()
    ]
    body = {
        "contract": CONTRACT,
        "people": people,
        "devices": devices,
        "approvals": approvals,
        "not_screen_time": sorted(household.outside_all()),
        # Which budget a half day uses for the household (Configure > School days): school_days or other_days
        "half_day_budget": half_day_budget(household),
        # Every group, budget or not today, for an app that offers to pause or allow one
        "groups": [
            {"id": g.id, "name": g.name, "not_screen_time": g.id in household.outside_all()} for g in household.groups
        ],
        # The house's media players by room, twins put together (media.py)
        "media_rooms": media_rooms(household.hass),
        # Who's playing what now, everyone together, for a dashboard: oldest play first
        "playing": sorted(
            (
                {
                    "person": p["id"],
                    "name": p["name"],
                    "item": play["title"] or play["app"] or play["package"],
                    **{
                        k: play[k]
                        for k in ("kind", "app", "title", "series", "artist", "episode", "device", "target", "since",
                                  "minutes", "remaining", "progress", "text")
                    },
                }
                for p in people
                for play in p["playing"]
            ),
            key=lambda row: (row["since"] or "", row["person"]),
        ),
        # Contract 2: the household's headline and actions (glance.py)
        "household": household_glance(people, approvals),
        # Changes a parent made outside Hearth, told and not answered yet (outside_apps.py): Today's For you
        "outside_changes": household.outside_apps.open_list(),
    }
    body["version"] = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return body


def _playing_view(play, now, groups_of_item) -> dict[str, Any]:
    """A play now, with its time at this summary: `remaining` (whole minutes) and `progress` (0 to 1) when the player
    gives its length and position (the position runs on while it plays, stands while paused); `minutes` since it
    started for anything but music; and a short `text` ("bluey · s2e4 · 8 min left", "minecraft · 25 min", "artist ·
    track"). An app in the Games group is a game."""
    view = play.view()
    if view["kind"] == "app" and play.key and GAMES in groups_of_item(play.key):
        view["kind"] = "game"
    music = view["kind"] == "music"
    started = dt_util.parse_datetime(play.since or "")
    minutes = None if music or started is None else max(0, int((now - started).total_seconds() // 60))
    remaining = progress = None
    if not music and play.duration_s and play.position_s is not None and play.position_at is not None:
        position = play.position_s
        if not play.paused:
            position += max(0.0, (now - play.position_at).total_seconds())
        position = min(position, play.duration_s)
        remaining = int(round((play.duration_s - position) / 60))
        progress = round(position / play.duration_s, 3)
    if music:
        text = " · ".join(x for x in (play.artist, play.title) if x)
    elif play.series:
        text = " · ".join(x for x in (play.series, play.episode or play.title) if x)
    else:
        text = play.title or play.app or play.package or "something"
    text = text.lower()
    if remaining is not None:
        text = f"{text} · {duration(remaining)} left"
    elif minutes is not None:
        text = f"{text} · {duration(minutes)}"
    return {**view, "minutes": minutes, "remaining": remaining, "progress": progress, "text": text}


def _suggest_hints(hub, person: str, view: dict[str, Any], now) -> dict[str, Any]:
    """What sizes and silences a person's suggestions (glance.suggestions): what an adult put off today, the amounts
    the household chose for the ones pushed to phones (suggest_push.py), and what's usually given (history.py)."""
    from .suggest_push import chosen_minutes

    history = hub.household.history
    chosen = chosen_minutes(hub.entry.options, person)
    usual = {}
    for group in view.get("groups") or []:
        if group.get("minutes_left") is not None and group["minutes_left"] <= 0:
            if (minutes := history.usual_bonus(person, group["id"], now)) is not None:
                usual[group["id"]] = minutes
    return {"dismissed": history.dismissed(person, dt_util.as_local(now).date()), "minutes": chosen, "usual": usual}


def _all_by_pool(household, view: dict[str, Any]) -> list[dict[str, Any]]:
    """[{id, name, minutes}]: each pool counted in All screen time with minutes today, in the household's order, then
    {id: "other"} for the rest; together All's used minutes. Nothing when All has none. The same split as the
    state document's time.by_category (household.by_category)."""
    return household.by_category(view["id"])[0]


def _grant_views(household, person: str) -> list[dict[str, Any]]:
    """A person's parent grants; an app's carries its name (Hearth's, Family Link's, else a guess from the package:
    never the package itself)."""
    grants = household.grants.of(person)
    names = household.app_names({g.value for g in grants if g.kind == APP}, person)
    return [
        {**g.view(), **({"name": names.get(g.value) or app_name_guess(g.value)} if g.kind == APP else {})}
        for g in grants
    ]


def _sync_view(household, person: str) -> dict[str, Any]:
    """Per parental control (enforce.status_of), with `names`: how to show each app it holds or let go of (an app's
    name, never its package; a guess from the package when no name is known)."""
    status = household.enforcement.status_of(person)
    items: set[str] = set()
    for st in status.values():
        items |= set(st.get("held") or [])
        items |= set(((st.get("last") or {}).get("outcomes") or {}).keys())
    packages = {i for i in items if "." in i and ":" not in i}
    known = household.app_names(packages, person) if packages else {}
    names = {p: known.get(p) or app_name_guess(p) for p in packages}
    for st in status.values():
        mine = set(st.get("held") or []) | set(((st.get("last") or {}).get("outcomes") or {}).keys())
        st["names"] = {i: names[i] for i in mine if i in names}
    return status


def _today_by_device_and_app(household, person: str, day) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    devices: dict[str, dict[str, Any]] = {}
    apps: dict[str, float] = {}
    for key, usage in day.devices.items():
        target, name = target_of_counted(household, person, key)
        row = devices.setdefault(
            target, {"target": target, "name": name, "kind": kind_of_target(household, target), "seconds": 0.0}
        )
        row["seconds"] += usage.total_s
        for item, seconds in usage.items.items():
            apps[item] = apps.get(item, 0.0) + seconds
    by_device = [
        {"target": r["target"], "name": r["name"], "kind": r["kind"], "minutes": _minutes(r["seconds"])}
        for r in sorted(devices.values(), key=lambda r: -r["seconds"])
        if _minutes(r["seconds"]) > 0
    ]
    by_app = []
    # The groups each counts in (All screen time left out), in the household's order
    groups_of_item = household.membership()
    order = [g.id for g in household.groups if g.id != ALL]
    for item, seconds in sorted(apps.items(), key=lambda kv: -kv[1])[:50]:
        if _minutes(seconds) <= 0:
            continue
        known = household.apps.apps.get(item)
        name = household._label(item, known.name if known else None)
        found = groups_of_item(item)
        by_app.append(
            {"package": item, "name": name, "minutes": _minutes(seconds), "groups": [g for g in order if g in found]}
        )
    return by_device, by_app


def _hub(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


def _may_read(hass: HomeAssistant, hub, user, connection=None) -> bool:
    """An administrator, or a user whose person is an adult on Hearth's page (auth.py). Someone refused may be an
    adult nobody marked yet: the administrators are asked once (adult_offer.py)."""
    if is_adult_user(hass, hub, user):
        return True
    note_refused(hass, hub, user, connection)
    return False


def _for_reader(body: dict[str, Any], user) -> dict[str, Any]:
    """An adult who isn't an administrator doesn't see pairing codes (pairing is an administrator's)."""
    if user.is_admin:
        return body
    approvals = [a for a in body["approvals"] if a.get("type") != "pairing"]
    return {**body, "approvals": approvals, "household": household_glance(body["people"], approvals)}


@websocket_api.websocket_command({vol.Required("type"): "hearth/household"})
@callback
def ws_household(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    hub = _hub(hass)
    if hub is not None and not _may_read(hass, hub, connection.user, connection):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
        return
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    connection.send_result(msg["id"], _for_reader(summary(hub), connection.user))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/activity",
        vol.Optional("person"): str,
        vol.Optional("kind"): str,
        vol.Optional("since"): str,
        vol.Optional("until"): str,
        vol.Optional("limit", default=200): vol.All(int, vol.Range(min=1, max=2000)),
    }
)
@callback
def ws_activity(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The action log (activity.py), newest first: adults only, as the household summary."""
    hub = _hub(hass)
    if hub is not None and not _may_read(hass, hub, connection.user, connection):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
        return
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    since = dt_util.parse_datetime(msg["since"]) if msg.get("since") else None
    until = dt_util.parse_datetime(msg["until"]) if msg.get("until") else None
    records = hub.household.activity.query(msg.get("person"), msg.get("kind"), since, until, msg["limit"])
    connection.send_result(msg["id"], {"records": records})


@websocket_api.websocket_command({vol.Required("type"): "hearth/household/subscribe"})
@callback
def ws_household_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    hub = _hub(hass)
    if hub is not None and not _may_read(hass, hub, connection.user, connection):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
        return
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    sent = {"version": None}
    waiting: dict[str, Any] = {"cancel": None}

    @callback
    def send(_now=None) -> None:
        waiting["cancel"] = None
        current = _hub(hass)
        # Whoever reads is looked at again: someone who is no longer an adult (or whose user was switched off) hears no more
        if current is None or not is_adult_user(hass, current, connection.user):
            return
        body = _for_reader(summary(current), connection.user)
        if body["version"] != sent["version"]:
            sent["version"] = body["version"]
            connection.send_message(websocket_api.event_message(msg["id"], body))

    @callback
    def changed(*_args) -> None:
        # Many changes come together (a status post recomputes everyone): one message for them
        if waiting["cancel"] is None:
            waiting["cancel"] = async_call_later(hass, SEND_EVERY, send)

    @callback
    def device_added(device_id: str) -> None:
        unsubs.append(async_dispatcher_connect(hass, SIGNAL_STATUS.format(device_id), changed))
        changed()

    unsubs = [
        async_dispatcher_connect(hass, SIGNAL_PEOPLE, changed),
        async_dispatcher_connect(hass, SIGNAL_PLACES, changed),
        async_dispatcher_connect(hass, SIGNAL_PAIRINGS, changed),
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, device_added),
    ]
    unsubs += [async_dispatcher_connect(hass, SIGNAL_STATUS.format(d), changed) for d in hub.devices]

    @callback
    def unsubscribe() -> None:
        for unsub in unsubs:
            unsub()
        if waiting["cancel"] is not None:
            waiting["cancel"]()

    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    send()


@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/approvals/answer",
        # Not "id": that's the WebSocket message's own
        vol.Required("request_id"): str,
        vol.Optional("minutes"): vol.All(int, vol.Range(min=1, max=600)),
        vol.Optional("deny"): bool,
    }
)
@callback
def ws_answer(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """An adult answers a request for more time: minutes (any amount) or deny. The first answer wins. Administrators and
    the adults on Hearth's page may."""
    hub = _hub(hass)
    if hub is not None and not _may_read(hass, hub, connection.user, connection):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
        return
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return
    if msg.get("deny") == bool(msg.get("minutes")):
        connection.send_error(msg["id"], "invalid", "Give minutes or deny")
        return
    try:
        ask = hub.asks.answer(msg["request_id"], None if msg.get("deny") else msg["minutes"], connection.user.id)
    except AskError as err:
        connection.send_error(msg["id"], err.code, "That request isn't open any more")
        return
    connection.send_result(msg["id"], ask.device_view())


def own_person(hass: HomeAssistant, user) -> str | None:
    """The person whose Home Assistant user is [user]: hearth/me and hearth/ask are theirs only."""
    if user is None:
        return None
    return next((s.entity_id for s in hass.states.async_all("person") if s.attributes.get("user_id") == user.id), None)


def _me(hass: HomeAssistant, connection, msg) -> tuple[Any, str | None]:
    """The hub and the caller's person, or (None, None) after an error was sent."""
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_set_up", "Hearth isn't set up")
        return None, None
    person = own_person(hass, connection.user)
    if person is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "This user has no person in Home Assistant")
        return None, None
    return hub, person


@websocket_api.websocket_command({vol.Required("type"): "hearth/me"})
@callback
def ws_me(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """The caller's own person's document (household.own_document), whoever they are: a kid, an adult, anyone with a
    person. Nothing about anyone else."""
    hub, person = _me(hass, connection, msg)
    if hub is not None:
        connection.send_result(msg["id"], hub.household.own_document(person))


@websocket_api.websocket_command({vol.Required("type"): "hearth/me/subscribe"})
@callback
def ws_me_subscribe(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """hearth/me, and again whenever it changes (at most every SEND_EVERY)."""
    hub, person = _me(hass, connection, msg)
    if hub is None:
        return
    sent = {"version": None}
    waiting: dict[str, Any] = {"cancel": None}

    @callback
    def send(_now=None) -> None:
        waiting["cancel"] = None
        current = _hub(hass)
        # Their person is looked up again: a user moved to another person stops hearing the old one's
        if current is None or own_person(hass, connection.user) != person:
            return
        body = current.household.own_document(person)
        if body["version"] != sent["version"]:
            sent["version"] = body["version"]
            connection.send_message(websocket_api.event_message(msg["id"], body))

    @callback
    def changed(*_args) -> None:
        if waiting["cancel"] is None:
            waiting["cancel"] = async_call_later(hass, SEND_EVERY, send)

    unsubs = [
        async_dispatcher_connect(hass, signal, changed)
        for signal in (SIGNAL_PEOPLE, SIGNAL_PAIRINGS, SIGNAL_PLACES, SIGNAL_WATCH)
    ]

    @callback
    def unsubscribe() -> None:
        for unsub in unsubs:
            unsub()
        if waiting["cancel"] is not None:
            waiting["cancel"]()

    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    send()


@websocket_api.websocket_command(
    {
        vol.Required("type"): "hearth/ask",
        vol.Optional("minutes", default=15): int,
        vol.Optional("group"): vol.Any(None, str),
        vol.Optional("app"): vol.Any(None, str),
        vol.Optional("note"): vol.Any(None, str),
    }
)
@callback
def ws_ask(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """More time for the caller's own person, as their device asks (api.py AskView): the same checks, one open
    request, the cooldown after "not now", and the same rate limit, counted per user. The result is AskView's body:
    {"ok": true, "request"}, or {"ok": false, "error": "already_open", "request": the open one} or {"ok": false,
    "error": "cooldown", "retry_in": seconds}. Errors: not_found (no person), too_often, bad_request, not_set_up.
    """
    hub, person = _me(hass, connection, msg)
    if hub is None:
        return
    if hub.too_many_user_asks(connection.user.id):
        connection.send_error(msg["id"], "too_often", "Too many requests: try again in a minute")
        return
    app = (msg.get("app") or "").strip()[:200] or None
    group = (msg.get("group") or "").strip()[:64] or None
    if group is None and app is not None:
        # An app's own group, else All screen time
        found = hub.household.app_group(app)
        group = found if found != OTHER else None
    note = (msg.get("note") or "").strip()[:200] or None
    try:
        ask = hub.asks.ask(
            person,
            msg["minutes"],
            group or "all",
            note,
            "",
            via=VIA_HOME_ASSISTANT,
            user_id=connection.user.id,
            app=app,
        )
    except AskError as err:
        # As AskView answers them (409 and 429 there): the open request, or how long until they may ask again
        if err.code == "already_open":
            connection.send_result(msg["id"], {"ok": False, "error": "already_open", "request": err.detail.device_view()})
        elif err.code == "cooldown":
            connection.send_result(msg["id"], {"ok": False, "error": "cooldown", "retry_in": err.detail})
        else:
            connection.send_error(msg["id"], err.code, f"minutes is one of {list(AMOUNTS)}, group a known group")
        return
    connection.send_result(msg["id"], {"ok": True, "request": ask.device_view()})


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_household)
    websocket_api.async_register_command(hass, ws_activity)
    websocket_api.async_register_command(hass, ws_household_subscribe)
    websocket_api.async_register_command(hass, ws_answer)
    websocket_api.async_register_command(hass, ws_me)
    websocket_api.async_register_command(hass, ws_me_subscribe)
    websocket_api.async_register_command(hass, ws_ask)
