"""Per-app limits across providers (docs/home-assistant-integration.md, App limits).

hearth.clear_app_limit takes a provider's own per-app limit off an app, so a kid's app limits go through Hearth like
every other kid control:

- Family Link: familylink.set_app_daily_limit with minutes -1 (no limit of its own: the device's limits apply);
- Family Safety: microsoft_family_safety.remove_app_time_limit, with the app's name and platform from the kid's
  Applications sensor.

Family Link keeps one setting per child and app, and it already has other writers: Hearth's pauses (pause_app keeps
the setting under a 1-minute limit and resume_app puts it back), always_allowed.py (-2), stray_pauses.py and a parent
in the Family Link app. So a limit is cleared only when nothing else stands on that setting (the guards, read from
whole lists only):

- a blocked app is refused: writing a limit to it can lift the block (Family Link's own resume_app skips one too);
- an app Hearth keeps Always allowed for the kid is refused: that -2 is Hearth's own (hearth.always_allow remove);
- an app Hearth holds now, or may hold (a pause call that failed part-way: enforce.py's maybe_paused), or that Family
  Link has a pause record of, waits: its setting is then the pause's 1 minute, -1 would lift the pause and the resume
  would later keep the -1. Not within JUST_RESUMED of Hearth letting go of a Family Link hold of the kid's either;
- an app with no limit of its own is left alone (nothing is written).

Family Safety the same way: a blocked app (a parent's block, Hearth's own, or Family Safety's pause, which is a block)
is refused, an app Hearth holds or may hold through Family Safety waits, and a list missing or cut short changes
nothing.

Each write goes through call_service, so outside_apps.py knows it as Hearth's own (Family Link's set_app_daily_limit
and Family Safety's remove_app_time_limit are in its own-call sets). It is a one-shot: nothing is kept or put back
later, and a parent who sets a limit again afterwards has made the latest change. dry_run says what would change.

Also for hearth.explain: Family Safety's own app limits that an app has used up today (fs_limits_reached).

hearth.set_app_limit is Hearth's own app limit (AppLimits): minutes a day for one app, on school days, other days or
both, per kid. It counts Hearth's way:

- Shared minutes: the app's minutes today on every device and from every source, summed (each device counted once,
  as Hearth counts everything), not Family Link's per-device count.
- A ceiling inside the app's category: the app still counts toward its category and daily time; its limit only stops
  it sooner. It never gives time. 0 keeps it closed all day.
- Enforced through the holds Hearth has: once its minutes reach the limit, the app is held as an adult's pause of it is
  (enforce.py's app_limit reason: Family Link's pause_app, Family Safety's pause_app, and on Hearth's own TVs and
  phones a group with 0 minutes in the state document). It's let go by a higher limit, the rule taken off, or
  midnight; nothing else (an allow, a bonus of its category). Since it is one more reason in the enforcer's union, an
  app is resumed only when no reason (School time, a pause, the schedule, a budget) is left.
- No native write: Family Link's per-app setting stays whatever a parent set (pause_app saves and restores it), and
  Hearth never writes a Family Link or Family Safety app limit as a backstop for its own. replace_native: true clears a
  parent's own limit with the clear_app_limit write, so Hearth's limit alone applies; the answer always names a native
  limit it found.
- not_covered: what can't hold the app, said in the answer and in hearth.explain. Hearth never suspends a whole
  Switch for one capped game, and never pauses an app a parent made Always allowed in Family Link.
- Unlimited (unlimited.py) holds nothing while it runs. Right after a start a limit reached today stays held while the
  sources settle (the reached apps are kept with the rules).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import family_link as fl
from .activity import HOLD_END, call_service

if TYPE_CHECKING:
    from .household import Household

_LOGGER = logging.getLogger(__name__)

FL_DOMAIN = "familylink"
FS_DOMAIN = "microsoft_family_safety"
FL_SERVICE = "set_app_daily_limit"
FS_SERVICE = "remove_app_time_limit"
# Family Link's "no limit of its own" (the device's limits apply)
NO_LIMIT = -1
# How long after Hearth let go of a hold the provider's list may still show its pauses
JUST_RESUMED = timedelta(minutes=3)
FAMILY_LINK = "family_link"
FAMILY_SAFETY = "family_safety"

# A row's result
CLEARED = "cleared"
WOULD_CLEAR = "would_clear"
NO_APP_LIMIT = "no_limit"
REFUSED = "refused"
FAILED = "failed"


JUST_LET_GO = (
    "Hearth let go of a {} hold a moment ago and the list may not show it yet: try again in a few minutes"
)


class Refused(Exception):
    """A guard said no: the reason is said in the answer."""


# Family Link


def _limits_sensor(household: Household, child: str) -> Any:
    for state in household.hass.states.async_all("sensor"):
        if state.entity_id.endswith(fl.LIMITS_LIST) and str(state.attributes.get("child_id")) == child:
            return state
    return None


def _just_let_go(household: Household, person: str, by: str) -> bool:
    since = dt_util.utcnow() - JUST_RESUMED
    return any(r.get("by") == by for r in household.activity.query(person, HOLD_END, since=since, limit=5000))


def family_link_limit(household: Household, person: str, package: str) -> int | None:
    """The minutes of the kid's own Family Link limit of [package] (None: none of its own), when a write may clear it;
    raises Refused when a guard says no (see the module)."""
    child = household.family_link_child(person)
    if child is None:
        raise Refused("no Family Link set up for them")
    if not household.hass.services.has_service(FL_DOMAIN, FL_SERVICE):
        raise Refused("Family Link can't set app limits (its integration isn't loaded)")
    state = _limits_sensor(household, child)
    if state is None or not isinstance(state.attributes.get("apps"), list):
        raise Refused("Family Link's apps with time limits aren't known yet")
    if state.attributes.get("truncated"):
        raise Refused("Family Link's list of apps with time limits is cut short: try again later")
    blocked = fl.app_lists(household.hass, child)[1]
    if blocked is None:
        raise Refused("Family Link's list of blocked apps isn't known or is cut short: try again later")
    if package in blocked:
        raise Refused("it's blocked in Family Link, and writing a limit to it would unblock it")
    if package in household.always.apps_for(person):
        raise Refused("Hearth keeps it Always allowed (hearth.always_allow remove takes it off)")
    recorded = {p.get("package") for p in state.attributes.get("paused_apps") or [] if isinstance(p, dict)}
    if package in recorded or package in household.enforcement.family_link_holding(person):
        raise Refused("Hearth holds it now (a pause): try again once it's let go")
    if _just_let_go(household, person, FAMILY_LINK):
        raise Refused(JUST_LET_GO.format("Family Link"))
    for app in state.attributes["apps"]:
        if not isinstance(app, dict) or app.get("package") != package or not app.get("enabled", True):
            continue
        minutes = app.get("limit_minutes")
        if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
            return int(minutes)
    return None


async def _clear_family_link(household: Household, person: str, package: str) -> None:
    await call_service(
        household.hass,
        FL_DOMAIN,
        FL_SERVICE,
        {"child_id": household.family_link_child(person), "package_name": package, "minutes": NO_LIMIT},
        blocking=True,
        person=person,
        why="clear_app_limit",
    )


# Family Safety


def _fs_states(household: Household, person: str) -> tuple[str, list[Any]]:
    from .enforce import fs_applications

    entity_id = household.blocks.fs_target_of(person)
    if entity_id is None:
        raise Refused("no Family Safety set up for them")
    states = fs_applications(household.hass, entity_id)
    if not states:
        raise Refused("Family Safety's Applications list isn't known yet")
    for state in states:
        if state.attributes.get("truncated") or not isinstance(state.attributes.get("applications"), list):
            raise Refused("Family Safety's Applications list is cut short: try again later")
    return entity_id, states


def fs_row(household: Household, person: str, app_id: str) -> dict[str, Any] | None:
    """The app's row in the kid's Family Safety Applications lists (whole lists only: raises Refused otherwise)."""
    _entity, states = _fs_states(household, person)
    for state in states:
        for row in state.attributes["applications"]:
            if isinstance(row, dict) and row.get("app_id") == app_id:
                return row
    return None


def _fs_limit(row: dict[str, Any] | None) -> int | None:
    if row is None or row.get("limit_enabled") is False:
        return None
    minutes = row.get("limit_minutes")
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes >= 0:
        return int(minutes)
    return None


def family_safety_limit(household: Household, person: str, app_id: str) -> tuple[int | None, dict[str, Any] | None]:
    """(minutes of Family Safety's own limit of [app_id] or None, its Applications row) when a write may clear it;
    raises Refused when a guard says no (see the module)."""
    from .enforce import FAMILY_SAFETY as FS_KIND, Held, _holding

    if not household.hass.services.has_service(FS_DOMAIN, FS_SERVICE):
        raise Refused("This Family Safety can't remove an app limit (update it)")
    row = fs_row(household, person, app_id)
    minutes = _fs_limit(row)
    if minutes is None:
        return None, row
    held = _holding(household.enforcement.held.get(f"{FS_KIND}|{person}") or Held())
    if app_id in held:
        raise Refused("Hearth holds it now (a pause): try again once it's let go")
    if app_id in household.blocks.fs_applied.get(person, {}) or row.get("blocked"):
        raise Refused("it's blocked in Family Safety (or paused, which is a block there): unblock it first")
    if _just_let_go(household, person, FAMILY_SAFETY):
        raise Refused(JUST_LET_GO.format("Family Safety"))
    return minutes, row


def fs_platform(app_id: str) -> str:
    """Family Safety's platform name for an app id, as its services take it (windows, xbox)."""
    from .enforce import fs_app_platform

    return (fs_app_platform(app_id) or "Windows").lower()


async def _clear_family_safety(household: Household, person: str, app_id: str, row: dict[str, Any]) -> None:
    entity_id = household.blocks.fs_target_of(person)
    target = {"entity_id": entity_id} if "." in entity_id else {"account_id": entity_id}
    await call_service(
        household.hass,
        FS_DOMAIN,
        FS_SERVICE,
        {**target, "app_id": app_id, "app_name": str(row.get("app_name") or app_id), "platform": fs_platform(app_id)},
        blocking=True,
        person=person,
        why="clear_app_limit",
    )


def fs_limits_reached(household: Household, person: str, apps: set[str], midnight: str) -> list[dict[str, Any]]:
    """For hearth.explain: Family Safety's own app limits (a parent's) that an app of these has used up today. Hearth's
    allows and bonuses don't raise them. Nothing from a list missing or cut short."""
    from .enforce import fs_app

    wanted = {a for a in apps if fs_app(a)}
    if not wanted or household.blocks.fs_target_of(person) is None:
        return []
    try:
        entity_id, states = _fs_states(household, person)
    except Refused:
        return []
    found: list[dict[str, Any]] = []
    for state in states:
        for row in state.attributes["applications"]:
            if not isinstance(row, dict) or row.get("app_id") not in wanted:
                continue
            minutes = _fs_limit(row)
            used = row.get("usage_minutes")
            if minutes is None or not isinstance(used, (int, float)) or used < minutes:
                continue
            found.append(
                {
                    "kind": "app_limit",
                    "by": state.entity_id,
                    "provider": "Family Safety",
                    "app": row["app_id"],
                    "limit_minutes": minutes,
                    "used_minutes": round(float(used), 1),
                    "until": midnight,
                    "fix": "hearth.clear_app_limit",
                }
            )
    return found


# Hearth's own app limits


EVENT_REACHED = "hearth_app_limit_reached"
# Activity hold reason, and enforce.py's why
APP_LIMIT = "app_limit"
# The state document's groups for an app limit used up
DOCUMENT_PREFIX = "app_limit:"
SCHOOL_DAYS = "weekday"
OTHER_DAYS = "weekend"
DAY_KINDS = (SCHOOL_DAYS, OTHER_DAYS)
MAX_RULES = 100


def _minutes(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, min(1440, int(value)))


class AppLimits:
    """Each kid's app limits (app -> minutes on school days and other days), the apps whose limit was used up today,
    and the minutes each counted at the last recompute."""

    def __init__(self, hass, household: Household, entry_id: str) -> None:
        self.hass = hass
        self.household = household
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"hearth.app_limits.{entry_id}")
        # person -> app -> {weekday, weekend}: minutes, None for no limit that kind of day
        self.limits: dict[str, dict[str, dict[str, int | None]]] = {}
        # The apps whose limit was used up today, by person (kept over a restart: held while the sources settle)
        self.reached: dict[str, set[str]] = {}
        self.reached_day: str | None = None
        # As of the last recompute: each rule's minutes used today, and the apps held (person -> app)
        self.used: dict[str, dict[str, float]] = {}
        self.held: dict[str, set[str]] = {}

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        limits = stored.get("limits")
        for person, rules in (limits.items() if isinstance(limits, dict) else ()):
            if not isinstance(rules, dict):
                continue
            for app, days in rules.items():
                if isinstance(app, str) and app and isinstance(days, dict):
                    kept = {kind: _minutes(days.get(kind)) for kind in DAY_KINDS}
                    if any(v is not None for v in kept.values()):
                        self.limits.setdefault(str(person), {})[app] = kept
        reached = stored.get("reached")
        if isinstance(reached, dict) and isinstance(stored.get("reached_day"), str):
            self.reached_day = stored["reached_day"]
            self.reached = {
                str(p): {a for a in apps if isinstance(a, str)} for p, apps in reached.items() if isinstance(apps, list)
            }

    def _data(self) -> dict[str, Any]:
        return {
            "limits": self.limits,
            "reached_day": self.reached_day,
            "reached": {p: sorted(a) for p, a in self.reached.items() if a},
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 5)

    async def async_flush(self) -> None:
        await self._store.async_save(self._data())

    # Rules

    def rules(self, person: str) -> dict[str, dict[str, int | None]]:
        return {app: dict(days) for app, days in self.limits.get(person, {}).items()}

    def set(self, person: str, app: str, kinds: tuple[str, ...], minutes: int | None) -> dict[str, int | None] | None:
        """Sets [minutes] (None: no limit) on the [kinds] of day; the rule goes once it has none. Gives the rule."""
        rules = self.limits.setdefault(person, {})
        rule = dict(rules.get(app) or dict.fromkeys(DAY_KINDS))
        for kind in kinds:
            rule[kind] = _minutes(minutes) if minutes is not None else None
        if any(v is not None for v in rule.values()):
            rules[app] = rule
        else:
            rules.pop(app, None)
            self.reached.get(person, set()).discard(app)
        if not rules:
            self.limits.pop(person, None)
        self._save()
        return rules.get(app)

    def kind_today(self, person: str, now: datetime | None = None) -> str:
        """Today's kind of day for the person, as their budgets are picked (household.recompute): a day kept home is
        an other day."""
        household = self.household
        today = dt_util.as_local(now or dt_util.now()).date()
        school = household.school
        is_school = school.school if school.day == today else school.budget_is_school(school.decide_type(today))
        household_type = household.day_type_on(today)
        if household.home_type(person, today, household_type) != household_type:
            return OTHER_DAYS
        return SCHOOL_DAYS if is_school else OTHER_DAYS

    def limit_today(self, person: str, app: str, now: datetime | None = None) -> int | None:
        rule = self.limits.get(person, {}).get(app)
        return rule.get(self.kind_today(person, now)) if rule else None

    def keys_of(self, app: str) -> set[str]:
        """The keys a rule's app counts and holds by: the app itself (a linked app's every key: phase 3)."""
        expand = getattr(self.household, "app_links", None)
        return set(expand.keys_of(app)) if expand is not None else {app}

    def minutes_used(self, day: Any, app: str) -> float:
        """The app's minutes today, every device and source summed (each device's own count already takes each
        app's most seconds of its sources once)."""
        from .sources import title_key

        keys = self.keys_of(app)
        targets = keys | {title_key(self.household.titles, k) for k in keys}
        matches = getattr(getattr(self.household, "app_links", None), "matches", None)
        seconds = 0.0
        for usage in (day.devices.values() if day is not None else ()):
            for item, value in usage.items.items():
                if item in targets or (matches is not None and matches(app, item)):
                    seconds += float(value)
        return seconds / 60

    # Each recompute

    def update(self, days: dict[str, Any], now: datetime, settling: bool) -> None:
        """Which apps' limits are used up now (before the enforcer runs). Midnight starts every count again; while the
        sources settle after a start, an app reached today stays reached."""
        today = dt_util.as_local(now).date().isoformat()
        if self.reached_day != today:
            self.reached_day, self.reached = today, {}
            self._save()
        used: dict[str, dict[str, float]] = {}
        held: dict[str, set[str]] = {}
        for person, rules in self.limits.items():
            if person not in self.household.blocks.kids():
                continue
            unlimited = self.household.unlimited.active(person, now) is not None
            mine = self.reached.setdefault(person, set())
            for app in rules:
                minutes = self.minutes_used(days.get(person), app)
                used.setdefault(person, {})[app] = round(minutes, 1)
                limit = self.limit_today(person, app, now)
                if limit is not None and (minutes >= limit or (settling and app in mine)):
                    if app not in mine:
                        mine.add(app)
                        self._save()
                        self.hass.bus.async_fire(
                            EVENT_REACHED, {"person": person, "app": app, "limit_minutes": limit}
                        )
                        self.household.activity.hold(True, person, app, APP_LIMIT, "hearth")
                    if not unlimited:
                        held.setdefault(person, set()).add(app)
                elif app in mine:
                    mine.discard(app)
                    self._save()
                    self.household.activity.hold(False, person, app, "limit_raised", "hearth")
            for app in list(mine):
                if app not in rules:
                    mine.discard(app)
                    self._save()
        self.used, self.held = used, held

    def held_apps(self, person: str) -> set[str]:
        """The keys Hearth holds now for the person's app limits used up (for enforce.py: Family Link's packages,
        Family Safety's app ids; never an accessibility app or a system part)."""
        found: set[str] = set()
        for app in self.held.get(person, ()):
            found |= self.household_keys(person, app)
        return found - self.household.never_held(self.household.membership())

    def household_keys(self, person: str, app: str) -> set[str]:
        """The app's keys a parental control or a device of the person's holds it by (a linked app's Family Safety
        ids are the person's own: phase 3)."""
        links = getattr(self.household, "app_links", None)
        return set(links.held_keys(person, app)) if links is not None else {app}

    # What the devices, explain and the page are told

    def name_of(self, app: str, person: str | None = None) -> str:
        links = getattr(self.household, "app_links", None)
        if links is not None and (name := links.name_of(app)):
            return name
        known = self.household.apps.apps.get(app)
        if known is not None and known.name:
            return known.name
        return self.household.blocks.name_of(app, person)

    def document_groups(self, person: str, membership) -> list[dict[str, Any]]:
        """The person's app limits used up, as groups with no time left that every Hearth TV and phone already holds
        (as an app pause is): {id "app_limit:<app>", name, minutes_left 0, apps, paused}. Android packages only."""
        from .app_blocks import android_package

        never = self.household.never_held(membership)
        until = dt_util.as_local(_end_of_day(dt_util.now())).isoformat()
        out = []
        for app in sorted(self.held.get(person, ())):
            apps = sorted(k for k in self.household_keys(person, app) if android_package(k) and k not in never)
            if not apps:
                continue
            name = self.name_of(app, person)
            out.append(
                {
                    "id": f"{DOCUMENT_PREFIX}{app}",
                    "name": f"{name} (daily limit reached)",
                    "minutes_left": 0,
                    "apps": apps,
                    "paused": {"until": until, "reason": "Daily limit reached", "name": name},
                }
            )
        return out

    def rule_of(self, person: str, app: str) -> str | None:
        """The person's rule that counts [app]: the rule's own app, or a linked app it is a key of."""
        rules = self.limits.get(person, {})
        if app in rules:
            return app
        return next((r for r in rules if app in self.household_keys(person, r) or app in self.keys_of(r)), None)

    def explain(self, person: str, app: str | None, group_apps: set[str], midnight: str) -> list[dict[str, Any]]:
        """hearth.explain's blocked_by for Hearth's own app limit used up: the app asked about, or (for a group) any of
        its apps. Raised with hearth.set_app_limit; an allow doesn't lift it."""
        asked = {app} if app is not None else set(group_apps)
        found = []
        for rule in sorted(self.held.get(person, ())):
            keys = self.household_keys(person, rule) | self.keys_of(rule) | {rule}
            if not keys & asked:
                continue
            found.append(
                {
                    "kind": "app_limit",
                    "by": "hearth.set_app_limit",
                    "provider": "Hearth",
                    "app": rule,
                    "limit_minutes": self.limit_today(person, rule),
                    "used_minutes": self.used.get(person, {}).get(rule),
                    "until": midnight,
                    "fix": "hearth.set_app_limit",
                }
            )
        return found

    def not_covered(self, person: str, app: str) -> list[dict[str, str]]:
        """What can't hold the app for the person (said, never worked around): a Switch can't limit one game; an
        Xbox or Windows app on a platform Hearth doesn't hold for them, or with a Family Safety that can't pause apps;
        an app a parent made Always allowed in Family Link (Hearth never pauses it); an Android app with no Family
        Link set up for them (only Hearth's own TVs and phones hold it)."""
        from .app_blocks import android_package
        from .enforce import FAMILY_LINK as FL_KIND, FAMILY_SAFETY as FS_KIND, NINTENDO, fs_app, fs_app_platform

        household = self.household
        keys = self.household_keys(person, app) | self.keys_of(app)
        enforcers = [e for e in household.enforcement.enforcers if e.person == person]
        found: list[dict[str, str]] = []
        if any(e.kind == NINTENDO for e in enforcers) and any(k.startswith("switch:") for k in keys):
            found.append({"provider": "Nintendo", "why": "A Switch can't limit one game: Hearth doesn't hold it there"})
        fs_keys = {k for k in keys if fs_app(k)}
        fs = next((e for e in enforcers if e.kind == FS_KIND), None)
        if fs_keys and fs is not None:
            if not self.hass.services.has_service(FS_DOMAIN, "pause_app"):
                found.append({"provider": "Family Safety", "why": "This Family Safety can't pause apps (update it)"})
            else:
                off = sorted({p for k in fs_keys if (p := fs_app_platform(k)) and p not in fs.platforms})
                for platform in off:
                    found.append(
                        {"provider": "Family Safety",
                         "why": f"Hearth doesn't hold {platform} apps for them (Configure > Enforce)"}
                    )
        android = {k for k in keys if android_package(k)}
        if android:
            child = household.family_link_child(person) if any(e.kind == FL_KIND for e in enforcers) else None
            if child is None:
                found.append(
                    {"provider": "Family Link",
                     "why": "No Family Link set up for them: only Hearth's own TVs and phones hold it"}
                )
            else:
                always = {
                    a.get("package") for a in _list_of(household, child, "_always_allowed_apps") if isinstance(a, dict)
                }
                if android & always - household.always.apps_for(person):
                    found.append(
                        {"provider": "Family Link",
                         "why": "Always allowed in Family Link by a parent: Hearth doesn't pause it"}
                    )
        return found

    def native(self, person: str, app: str) -> list[dict[str, Any]]:
        """A provider's own limit of the app (a parent's), read only: [{provider, app, limit_minutes}]."""
        found = []
        for key in sorted(self.household_keys(person, app) | {app}):
            for provider in providers_of(key):
                if not has_provider(self.household, person, provider):
                    continue
                minutes = _native_minutes(self.household, person, key, provider)
                if minutes is not None:
                    found.append({"provider": provider, "app": key, "limit_minutes": minutes})
        return found

    def view(self, person: str) -> list[dict[str, Any]]:
        """The person's app limits for Hearth's page and the answers: {app, name, weekday, weekend, today, used,
        reached, held}."""
        out = []
        for app, days in sorted(self.limits.get(person, {}).items()):
            out.append(
                {
                    "app": app,
                    "name": self.name_of(app, person),
                    "weekday": days.get(SCHOOL_DAYS),
                    "weekend": days.get(OTHER_DAYS),
                    "today": self.limit_today(person, app),
                    "used": self.used.get(person, {}).get(app),
                    "reached": app in self.reached.get(person, set()),
                    "held": app in self.held.get(person, set()),
                }
            )
        return out

    def page(self) -> dict[str, Any]:
        return {"kids": [{"person": p, "limits": self.view(p)} for p in self.household.blocks.kids()]}


def _end_of_day(now: datetime) -> datetime:
    from .exceptions import end_of_day

    return end_of_day(now)


def _list_of(household: Household, child: str, suffix: str) -> list[Any]:
    for found, state in fl._child_lists(household.hass, child):
        if found == suffix:
            return fl._apps_of(state) or []
    return []


def _native_minutes(household: Household, person: str, app: str, provider: str) -> int | None:
    """A provider's own limit of the app, read as it is (no guard: nothing is written)."""
    if provider == FAMILY_LINK:
        child = household.family_link_child(person)
        state = _limits_sensor(household, child) if child else None
        if state is None:
            return None
        paused = {p.get("package") for p in state.attributes.get("paused_apps") or [] if isinstance(p, dict)}
        for row in state.attributes.get("apps") or [] if app not in paused else []:
            if isinstance(row, dict) and row.get("package") == app and row.get("enabled", True):
                minutes = row.get("limit_minutes")
                if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
                    return int(minutes)
        return None
    try:
        return _fs_limit(fs_row(household, person, app))
    except Refused:
        return None


# The service


def providers_of(app: str) -> list[str]:
    """Which provider holds an app's own limit: Family Link for an Android package, Family Safety for an Xbox or
    Windows app id."""
    from .app_blocks import android_package, fs_app_id

    if android_package(app):
        return [FAMILY_LINK]
    if fs_app_id(app):
        return [FAMILY_SAFETY]
    return []


def has_provider(household: Household, person: str, provider: str) -> bool:
    if provider == FAMILY_LINK:
        return household.blocks.target_of(person) is not None
    return household.blocks.fs_target_of(person) is not None


async def clear(household: Household, people: list[str], apps: list[str], dry_run: bool) -> list[dict[str, Any]]:
    """hearth.clear_app_limit's rows, one per kid, app and provider: {person, app, provider, result, limit_minutes,
    why}. A guard's no is that row's (refused), and the others still go on; a call that fails is failed."""
    rows: list[dict[str, Any]] = []
    refresh: set[str] = set()
    for person in people:
        for app in apps:
            for provider in providers_of(app):
                if not has_provider(household, person, provider):
                    continue
                row: dict[str, Any] = {"person": person, "app": app, "provider": provider}
                rows.append(row)
                try:
                    if provider == FAMILY_LINK:
                        minutes, fs = family_link_limit(household, person, app), None
                    else:
                        minutes, fs = family_safety_limit(household, person, app)
                except Refused as err:
                    row.update(result=REFUSED, why=str(err))
                    continue
                if minutes is None:
                    row["result"] = NO_APP_LIMIT
                    continue
                row["limit_minutes"] = minutes
                if dry_run:
                    row["result"] = WOULD_CLEAR
                    continue
                try:
                    if provider == FAMILY_LINK:
                        await _clear_family_link(household, person, app)
                        target = household.blocks.target_of(person)
                    else:
                        await _clear_family_safety(household, person, app, fs or {})
                        target = (household.blocks.fs_target_of(person), None)
                    if target and target[0]:
                        refresh.add(target[0])
                except Exception as err:  # noqa: BLE001 - Family Link's errors are plain Exceptions: said in the row
                    row.update(result=FAILED, why=(str(err) or type(err).__name__)[:200])
                    continue
                row["result"] = CLEARED
                _LOGGER.info("%s: %s's own app limit of %s (%s minutes) cleared", person, provider, app, minutes)
    for entity_id in refresh:
        try:
            household.enforcement.refresh_soon(entity_id)
        except Exception:  # noqa: BLE001 - the work is done: a refresh that can't be asked for mustn't lose the answer
            _LOGGER.warning("Hearth couldn't ask for fresh app lists after clearing app limits")
    return rows


def kids_named(household: Household, given: list[str] | None) -> list[str]:
    """The kids a call names (every kid when none), checked."""
    from homeassistant.exceptions import ServiceValidationError

    kids = household.blocks.kids()
    not_kids = [p for p in given or [] if p not in kids]
    if not_kids:
        raise ServiceValidationError(f"Not one of the household's kids: {', '.join(not_kids)}")
    return list(dict.fromkeys(given)) if given else kids


def check_app(household: Household, app: str, people: list[str]) -> None:
    """What an app limit may name: an Android package or an Xbox or Windows app (a linked app's slug: phase 3), never
    an app Hearth never holds (its own, the system's, an accessibility app) or one it keeps Always allowed."""
    from homeassistant.exceptions import ServiceValidationError

    from .app_blocks import never_blocked

    links = getattr(household, "app_links", None)
    keys = set(links.keys_of(app)) if links is not None else {app}
    if not any(providers_of(k) for k in keys):
        raise ServiceValidationError(
            "Give an Android app (its package name, like com.example.app) or an Xbox or Windows app (Family Safety's "
            f"app id, like x:9NBLGGH4R315): {app}"
        )
    never = household.never_held(household.membership())
    if kept := sorted(k for k in keys if never_blocked(k) or k in never):
        raise ServiceValidationError(f"Hearth never holds these, so it can't limit them: {', '.join(kept)}")
    if always := sorted({k for p in people for k in keys if k in household.always.apps_for(p)}):
        raise ServiceValidationError(
            f"Hearth keeps these always allowed (take them off first, hearth.always_allow remove): {', '.join(always)}"
        )


def async_register_services(hass, loaded_household) -> None:
    """hearth.clear_app_limit and hearth.set_app_limit (adults only, like Hearth's other services)."""
    import voluptuous as vol

    from homeassistant.core import ServiceCall, SupportsResponse
    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.helpers import config_validation as cv

    from .auth import register_service
    from .const import DOMAIN

    async def clear_app_limit(call: ServiceCall) -> dict[str, Any]:
        household = loaded_household()
        app = call.data["app"].strip()
        if not providers_of(app):
            raise ServiceValidationError(
                "Give an Android app (its package name, like com.example.app) or an Xbox or Windows app (Family "
                f"Safety's app id, like x:9NBLGGH4R315): {app}"
            )
        people = kids_named(household, call.data.get("people"))
        with_provider = [p for p in people if any(has_provider(household, p, k) for k in providers_of(app))]
        if not with_provider:
            raise ServiceValidationError("No kid named has Family Link or Family Safety set up in Hearth for this app")
        dry_run = call.data["dry_run"]
        return {"app": app, "dry_run": dry_run, "results": await clear(household, with_provider, [app], dry_run)}

    register_service(
        hass, DOMAIN, "clear_app_limit", clear_app_limit,
        schema=vol.Schema(
            {
                vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
                vol.Required("app"): cv.string,
                vol.Optional("dry_run", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def set_app_limit(call: ServiceCall) -> dict[str, Any]:
        """Hearth's own limit of one app (shared minutes, a ceiling inside its category), per kid and kind of day;
        minutes null takes it off. replace_native also clears a parent's own limit of the app."""
        household = loaded_household()
        app = call.data["app"].strip()
        people = kids_named(household, call.data.get("people"))
        minutes = call.data.get("minutes")
        # Taking a limit off always works (whatever it names now)
        if minutes is not None:
            check_app(household, app, people)
        limits = household.app_limits
        kinds = {"school_days": (SCHOOL_DAYS,), "other_days": (OTHER_DAYS,)}.get(call.data["days"], DAY_KINDS)
        if minutes is not None and (too := [p for p in people if app not in limits.limits.get(p, {})
                                            and len(limits.limits.get(p, {})) >= MAX_RULES]):
            raise ServiceValidationError(f"Hearth keeps at most {MAX_RULES} app limits a kid: {', '.join(too)}")
        for person in people:
            limits.set(person, app, kinds, minutes)
        answer: dict[str, Any] = {"app": app, "people": {}}
        if minutes is not None and call.data["replace_native"]:
            keys = sorted({k for p in people for k in limits.household_keys(p, app) | {app} if providers_of(k)})
            answer["replaced"] = await clear(household, people, keys, False)
        household.recompute()
        for person in people:
            rule = limits.limits.get(person, {}).get(app)
            answer["people"][person] = {
                "weekday": rule.get(SCHOOL_DAYS) if rule else None,
                "weekend": rule.get(OTHER_DAYS) if rule else None,
                "today": limits.limit_today(person, app),
                "used": limits.used.get(person, {}).get(app),
                "held": app in limits.held.get(person, set()),
                # A parent's own limit of the app: it stays theirs (replace_native clears it)
                "native": limits.native(person, app) if rule else [],
                "not_covered": limits.not_covered(person, app) if rule else [],
            }
        return answer

    register_service(
        hass, DOMAIN, "set_app_limit", set_app_limit,
        schema=vol.Schema(
            {
                vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_id]),
                vol.Required("app"): cv.string,
                vol.Required("minutes"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=0, max=1440))),
                vol.Optional("days", default="both"): vol.In(("school_days", "other_days", "both")),
                vol.Optional("replace_native", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
