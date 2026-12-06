"""Groups and budgets (see docs/home-assistant-integration.md, Limits).

A budget is set on a group (a pool) of apps and titles. An app is in one pool at most besides All screen time, so the
pools' minutes and "other" (apps in no pool) add up to All's: where an adult moved it, else the pool whose list an adult
put it in, else a built-in starter list, else its Android category. Settings keep each app in one pool's list
(one_pool_per_app). Budgets (weekday and weekend) and today's bonus are kept with Home Assistant's storage helper; the
bonus and the "reached" marks start again each local day.

The built-in Video pool is retired (it held YouTube and the streaming apps alike, so their minutes counted twice):
retire_video moves an older household's options once, and logs what it did.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
import logging
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import CONF_GROUP_APPS, CONF_GROUPS
from .counting import ALL
from .time_model import Raise

_LOGGER = logging.getLogger(__name__)

# The retired built-in Video pool's id: an older household that budgeted it keeps a pool of its own by this id
VIDEO = "video"
GAMES = "games"
SOCIAL = "social"
MESSAGING = "messaging"
# Apps a kid may rely on (Voice Access, Lookout, Live Transcribe): never paused, whatever runs out or holds
ACCESSIBILITY = "accessibility"
# System screens: the home screen, the lock and permission screens, keyboards, setup. Never screen time, counted in no
# group, never paused: a phone that says its launcher was in front all night isn't a kid on their phone all night
INTERFACE = "interface"
# Built-in groups outside daily time unless an adult puts them in (options "inside_all"): an accessibility app. Messaging
# counts toward daily time (and is paused like any app) since the time model; an adult may still take it out
DEFAULT_OUTSIDE_ALL = frozenset({ACCESSIBILITY})
# Built-in groups outside daily time whatever the options say
ALWAYS_OUTSIDE_ALL = frozenset({INTERFACE})
# The categories only a confirmed answer puts an app in (an adult's move, list or override of what it is, Hearth's
# starter lists), never a guess (a device's own category, which any app declares for itself, a store's genre or an
# AI's answer: categories.py): Accessibility is never paused, and Messaging is kept for real messaging apps
CONFIRMED_ONLY = frozenset({MESSAGING, ACCESSIBILITY})
# Options: 2 once "messaging" left the stored outside_all (the time model: Messaging counts toward daily time)
CONF_MESSAGING_COUNTED = "messaging_counted"


def count_messaging(options: dict[str, Any]) -> dict[str, Any] | None:
    """The options with Messaging counted toward daily time, once (None: done already). Messaging was outside daily
    time by default; an adult's own "outside_all" can't be told from a page that saved the default with it, so
    "messaging" leaves it either way (said in the changelog), and a stored inside_all for it is dropped as moot."""
    if options.get(CONF_MESSAGING_COUNTED, 1) >= 2:
        return None
    out = {**options, CONF_MESSAGING_COUNTED: 2}
    if MESSAGING in (options.get(CONF_OUTSIDE_ALL) or []):
        out[CONF_OUTSIDE_ALL] = [g for g in options[CONF_OUTSIDE_ALL] if g != MESSAGING]
        _LOGGER.info("Hearth: Messaging counts toward daily time now (it was outside it)")
    if MESSAGING in (options.get(CONF_INSIDE_ALL) or []):
        out[CONF_INSIDE_ALL] = [g for g in options[CONF_INSIDE_ALL] if g != MESSAGING]
    return out
# Stricter still: only Hearth's own list, an adult's move or list, or `interface` from an adult's override or the
# categories starter list (categories.Hit.uncounted) puts an app in System screens. Never another value, an adult's map
# of a whole kind of app, a suggestion, a device's category or a hint
LISTED_ONLY = frozenset({INTERFACE})
# Options: {package: group id or "other"}: where an adult moved an app; beats every list and category
CONF_APP_GROUPS = "app_groups"
CONF_INSIDE_ALL = "inside_all"
CONF_OUTSIDE_ALL = "outside_all"
OTHER = "other"

STARTER_SOCIAL_APPS = frozenset(
    {
        "com.instagram.android",
        "com.instagram.barcelona",
        "com.zhiliaoapp.musically",
        "com.ss.android.ugc.trill",
        "com.snapchat.android",
        "com.facebook.katana",
        "com.facebook.lite",
        "com.reddit.frontpage",
        "com.pinterest",
        "com.twitter.android",
        "com.bereal.ft",
        "com.tumblr",
        "tv.twitch.android.app",
    }
)
STARTER_MESSAGING_APPS = frozenset(
    {
        "com.whatsapp",
        "com.facebook.orca",
        "org.telegram.messenger",
        "org.thoughtcrime.securesms",
        "com.discord",
        "com.google.android.apps.messaging",
        "com.samsung.android.messaging",
        "com.google.android.apps.dynamite",
        "com.microsoft.teams",
        "jp.naver.line.android",
        "com.viber.voip",
        "kik.android",
    }
)
# Google's own accessibility apps, spared whatever else is known about them
STARTER_ACCESSIBILITY_APPS = frozenset(
    {
        "com.google.android.apps.accessibility.voiceaccess",
        "com.google.android.apps.accessibility.reveal",
        "com.google.audio.hearing.visualization.accessibility.scribe",
        "com.google.android.accessibility.soundamplifier",
        "com.google.android.marvin.talkback",
    }
)

# What System screens starts with: Android's own screens, Family Link's lock screen, stock launchers, setup and
# keyboards
STARTER_INTERFACE_APPS = frozenset(
    {
        "android",
        "com.android.systemui",
        "com.android.permissioncontroller",
        "com.google.android.permissioncontroller",
        "com.android.packageinstaller",
        "com.google.android.packageinstaller",
        # Family Link's lock and downtime screen
        "com.google.android.gms.supervision",
        # Launchers: Pixel, Samsung, AOSP, Google TV and Android TV, and other phone makers'
        "com.google.android.apps.nexuslauncher",
        "com.sec.android.app.launcher",
        "com.android.launcher",
        "com.android.launcher3",
        "com.google.android.apps.tv.launcherx",
        "com.google.android.tvlauncher",
        "com.google.android.leanbacklauncher",
        "com.motorola.launcher3",
        "com.miui.home",
        "com.mi.android.globallauncher",
        "com.huawei.android.launcher",
        "com.oppo.launcher",
        "net.oneplus.launcher",
        "com.amazon.firelauncher",
        # Setup
        "com.google.android.setupwizard",
        "com.android.provision",
        "com.sec.android.app.SecSetupWizard",
        # Keyboards
        "com.google.android.inputmethod.latin",
        "com.android.inputmethod.latin",
        "com.samsung.android.honeyboard",
    }
)

# The retired Video pool's starter list (retire_video): video apps Android doesn't mark as video, or that TVs and phones
# commonly have
STARTER_VIDEO_APPS = frozenset(
    {
        "com.thesiegs.hearthtube",
        "com.thesiegs.hearthtube.mobile",
        "com.google.android.youtube",
        "com.google.android.youtube.tv",
        "com.google.android.apps.youtube.kids",
        "com.netflix.ninja",
        "com.netflix.mediaclient",
        "com.disney.disneyplus",
        "com.wbd.stream",
        "com.hulu.livingroomplus",
        "com.hulu.plus",
        "com.amazon.amazonvideo.livingroom",
        "com.amazon.avod.thirdpartyclient",
        "com.cbs.ott",
        "com.cbs.app",
        "com.peacocktv.peacockandroid",
        "com.apple.atve.androidtv.appletv",
        "com.apple.atve.amazon.appletv",
        "com.tubitv",
        "tv.pluto.android",
    }
)

# The two budgets: on school days ("weekday", its stored name from before school days) and on other days ("weekend")
DAY_TYPES = ("weekday", "weekend")
SCHOOL_DAY = "weekday"
OTHER_DAY = "weekend"


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    apps: frozenset[str] = frozenset()
    # Apps whose Android category is this are in it too ("video", "game")
    category: str | None = None
    builtin: bool = False
    # Its time counts in All screen time, and its apps are held when that runs out (off: music, say)
    in_all: bool = True
    # Of [apps], the ones from a built-in starter list (the rest an adult put there): an adult's list wins over these
    starter: frozenset[str] = frozenset()


BUILTIN_GROUPS = (
    # Daily time: the one total (its id stays "all"; an older Hearth called it All screen time)
    Group(ALL, "Daily time", builtin=True),
    Group(GAMES, "Games", frozenset(), "game", builtin=True),
    Group(SOCIAL, "Social", STARTER_SOCIAL_APPS, "social", builtin=True),
    Group(MESSAGING, "Messaging", STARTER_MESSAGING_APPS, "messaging", builtin=True),
    # No category: a device's own (any app can declare itself one) never puts an app here
    Group(ACCESSIBILITY, "Accessibility", STARTER_ACCESSIBILITY_APPS, builtin=True),
    # No category either, and never screen time
    Group(INTERFACE, "System screens", STARTER_INTERFACE_APPS, builtin=True, in_all=False),
)


def never_held_group(group: Group) -> bool:
    """The built-in Accessibility and System screens pools: nothing pauses their apps, so they have no budget or bonus
    to set."""
    return group.builtin and group.id in (ACCESSIBILITY, INTERFACE)


def never_counted_group(group: Group) -> bool:
    """The built-in System screens pool: its time is no one's screen time, in no group."""
    return group.builtin and group.id == INTERFACE


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:32] or "group"


def groups_from_options(options: dict[str, Any]) -> list[Group]:
    """The built-in groups (with apps an adult added to them) and the adult's own groups."""
    added: dict[str, list[str]] = options.get("group_apps", {})
    outside = (set(options.get("outside_all", [])) | (DEFAULT_OUTSIDE_ALL - set(options.get(CONF_INSIDE_ALL, [])))) - {ALL}
    outside |= ALWAYS_OUTSIDE_ALL
    # A household's own pool that already has a newer built-in's id (accessibility, interface) keeps it
    own_ids = {custom.get("id") for custom in options.get("groups", [])}
    groups = [
        Group(g.id, g.name, g.apps | frozenset(added.get(g.id, [])), g.category, True, g.id not in outside, g.apps)
        for g in BUILTIN_GROUPS
        if g.id not in own_ids or g.id in (ALL, GAMES, SOCIAL, MESSAGING)
    ]
    for custom in options.get("groups", []):
        groups.append(
            Group(
                custom["id"],
                custom["name"],
                frozenset(custom.get("apps", [])),
                # Only the pool retire_video kept has one: the apps Android marks as video, as the old Video pool had
                custom.get("category"),
                in_all=custom["id"] not in outside,
            )
        )
    return groups


def groups_of(
    groups: list[Group],
    categories: dict[str, str],
    moved: dict[str, str] | None = None,
    **resolver: Any,
):
    """The function counting needs: an app's groups, All and at most one pool (placer's answer)."""
    place = placer(groups, categories, moved, **resolver)

    def of(item: str) -> set[str]:
        pool = place(item).pool
        return {ALL, pool} if pool else {ALL}

    return of


# Options: {value: pool id or "other"}: an adult's own map from what an app is (categories.py, or the device's own
# category) to a pool; the rest come from pool_map's defaults. Its stored name dates from the retired shared catalog
CONF_CATEGORY_POOLS = "catalog_pools"
# The values a pool map knows: the finer values (`detail`) and the ten categories
DETAIL_VALUES = ("youtube", "streaming", "education", "companion", "system")
CATEGORY_VALUES = ("game", "video", "audio", "image", "social", "messaging", "news", "maps", "productivity", "accessibility")
# Pools of an adult's own, found by name, for the finer values' defaults
_DEFAULT_NAMES = {
    "youtube": ("youtube",),
    "streaming": ("streaming", "tv", "shows"),
    "audio": ("music", "audio"),
    "education": ("homework", "school", "education", "learning"),
}


def pool_map(groups: list[Group], adult: dict[str, str] | None = None) -> dict[str, str]:
    """What each value an app is (categories.py, or the device's own category) goes to in this household: a pool id, or "other"
    (no pool). Hearth's defaults: a game to Games, social to Social, messaging to Messaging, accessibility to
    Accessibility (placer lets only a confirmed answer put an app in those two), a value a pool claims by its
    category (the Video pool retire_video kept) to it, YouTube, streaming, music and education to a pool of the
    household's own of that name (YouTube; Streaming or TV; Music; Homework or School) when there is one, companion apps
    (a platform's hub or store) and system apps never to a pool; an adult's own map ([adult]) beats them. A value
    missing from the map goes to no pool."""
    ids = {g.id for g in groups if g.id != ALL}
    out: dict[str, str] = {}
    for g in groups:
        if g.id != ALL and g.category is not None:
            out.setdefault(g.category, g.id)
    for value, pool in (("game", GAMES), ("social", SOCIAL), ("messaging", MESSAGING), ("accessibility", ACCESSIBILITY)):
        if pool in ids:
            out.setdefault(value, pool)
    own = {**{slug(g.name): g.id for g in groups if not g.builtin}, **{g.id: g.id for g in groups if not g.builtin}}
    for value, names in _DEFAULT_NAMES.items():
        found = next((own[n] for n in names if n in own), None)
        if found is not None:
            out.setdefault(value, found)
    out.setdefault("education", OTHER)
    out.setdefault("companion", OTHER)
    out.setdefault("system", OTHER)
    for value, pool in (adult or {}).items():
        # System screens takes only listed apps, never a whole kind of them
        if pool == OTHER or (pool in ids and pool not in LISTED_ONLY):
            out[value] = pool
    return out


@dataclass(frozen=True)
class Placement:
    """Where an item counts, and why."""

    # A pool's id, or None: Other (All screen time only)
    pool: str | None
    # moved (an adult's move), list (a list an adult keeps), starter (Hearth's curated lists), category (a confirmed
    # answer of what the app is: an adult's, the starter list's, a store's sure genre), declared (the device's own
    # category), suggested (an unconfirmed answer: a store's loose genre, an AI's), hint (where its time came from: a
    # Switch's are games), other
    why: str
    # What the app is (a detail or a category), from categories.py or the device
    value: str | None = None
    # The confirmed answer and the device's own category disagree on whether it's a game
    disagree: bool = False
    declared: str | None = None


def placer(
    groups: list[Group],
    categories: dict[str, str],
    moved: dict[str, str] | None = None,
    *,
    lookup: Callable[[str], Any] | None = None,
    pools: dict[str, str] | None = None,
    hints: dict[str, set[str]] | None = None,
) -> Callable[[str], Placement]:
    """Where an item counts: the first of these that answers, each in the groups' order.

    1. Where an adult moved it ([moved]: item -> pool or "other").
    2. A list an adult keeps it in.
    3. Hearth's curated (starter) lists.
    4. A confirmed answer of what the app is ([lookup]: item -> categories.Hit or None: an adult's override, the
       starter list, a store's sure genre), by the household's map ([pools], pool_map's); a confirmed value the map
       sends to no pool is Other, and stops here.
    5. The device's own category ([categories]).
    6. An unconfirmed answer (a store's loose genre, an AI's), only when it goes to a pool (a guess never takes an app
       out of one). Neither 5 nor 6 puts an app in Messaging or Accessibility (CONFIRMED_ONLY): a suggestion that
       would is Other, with why "suggested" so an adult is asked (Check these).
       Only 1 to 3, and 4 for System screens from an override or the starter list (Hit.uncounted), put an app in
       System screens (LISTED_ONLY).
    7. Where its time came from ([hints]: a Switch's or an Xbox's titles are games).
    8. Other.
    """
    ids = {g.id for g in groups}
    pools_list = [g for g in groups if g.id != ALL]
    order = [g.id for g in pools_list]
    value_pools = pools if pools is not None else pool_map(groups)

    def to_pool(value: str | None) -> str | None:
        pool = value_pools.get(value) if value else None
        return pool if pool in ids and pool != ALL and pool not in LISTED_ONLY else None

    def of(item: str) -> Placement:
        if moved and item in moved:
            target = moved[item]
            return Placement(target if target in ids and target != ALL else None, "moved")
        found = next((g for g in pools_list if item in g.apps and item not in g.starter), None)
        if found:
            return Placement(found.id, "list")
        found = next((g for g in pools_list if item in g.starter), None)
        if found:
            return Placement(found.id, "starter")
        declared = categories.get(item)
        hit = lookup(item) if lookup is not None else None
        if hit is not None and hit.confirmed and getattr(hit, "uncounted", False):
            # Curated (an adult's override or the starter list): System screens, whatever a map says
            return Placement(INTERFACE if INTERFACE in ids else None, "category", hit.value, False, declared)
        if hit is not None and hit.confirmed:
            # Read the finer value first, then the category
            value = hit.detail if hit.detail in value_pools else hit.category
            disagree = declared is not None and (declared == "game") != (hit.category == "game")
            return Placement(to_pool(value), "category", hit.value, disagree, declared)
        # A guess never puts an app in a pool that loosens limits (Messaging, Accessibility): any app can declare
        # itself a category, and an unconfirmed answer isn't checked
        if (pool := to_pool(declared)) is not None and pool not in CONFIRMED_ONLY:
            return Placement(pool, "declared", declared, declared=declared)
        held_back = None
        if hit is not None:
            value = hit.detail if hit.detail in value_pools else hit.category
            if (pool := to_pool(value)) is not None:
                if pool not in CONFIRMED_ONLY:
                    return Placement(pool, "suggested", hit.value, declared=declared)
                # Other, but an adult sees it in Check these and can move it there
                held_back = Placement(None, "suggested", hit.value, declared=declared)
        hinted = sorted((hints or {}).get(item, set()) & (set(order) - LISTED_ONLY), key=order.index)
        if hinted:
            return Placement(hinted[0], "hint")
        return held_back or Placement(None, "other")

    return of


def pool_lists(options: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """Every list an adult keeps apps in, as (pool id, packages): the built-in pools' additions, then their own pools."""
    return [(gid, list(apps or [])) for gid, apps in (options.get(CONF_GROUP_APPS) or {}).items()] + [
        (g["id"], list(g.get("apps") or [])) for g in options.get(CONF_GROUPS) or []
    ]


def one_pool_per_app(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """[after] (options an adult just saved) with each app in one pool's list: the list it was just put in wins (else
    the first list holding it) and it leaves the others; where an adult had moved it ("app_groups") follows its new
    list. [before] is the options as they were."""
    had = {(gid, app) for gid, apps in pool_lists(before) for app in apps}
    holders: dict[str, list[str]] = {}
    for gid, apps in pool_lists(after):
        for app in apps:
            if gid not in holders.setdefault(app, []):
                holders[app].append(gid)
    winner = {app: ([g for g in gids if (g, app) not in had] or gids)[0] for app, gids in holders.items()}
    out = dict(after)
    if CONF_GROUP_APPS in after:
        out[CONF_GROUP_APPS] = {
            gid: [a for a in apps or [] if winner.get(a) == gid] for gid, apps in (after[CONF_GROUP_APPS] or {}).items()
        }
    if CONF_GROUPS in after:
        out[CONF_GROUPS] = [
            {**g, "apps": [a for a in g.get("apps") or [] if winner.get(a) == g["id"]]} for g in after[CONF_GROUPS] or []
        ]
    moved = dict(after.get(CONF_APP_GROUPS) or {})
    newly = {app for app, gid in winner.items() if (gid, app) not in had}
    if any(moved.get(app, winner[app]) != winner[app] for app in newly):
        out[CONF_APP_GROUPS] = {a: g for a, g in moved.items() if a not in newly or g == winner[a]}
    return out


def without_app(options: dict[str, Any], package: str, keep: str | None = None) -> dict[str, Any]:
    """[options] with [package] out of every pool's list but [keep]'s (an adult moved it there)."""
    if not any(package in apps for gid, apps in pool_lists(options) if gid != keep):
        return dict(options)
    out = dict(options)
    if CONF_GROUP_APPS in options:
        out[CONF_GROUP_APPS] = {
            gid: [a for a in apps or [] if a != package or gid == keep]
            for gid, apps in (options[CONF_GROUP_APPS] or {}).items()
        }
    if CONF_GROUPS in options:
        out[CONF_GROUPS] = [
            {**g, "apps": [a for a in g.get("apps") or [] if a != package or g["id"] == keep]}
            for g in options[CONF_GROUPS] or []
        ]
    return out


# Options: 2 once the pools are one per app and the built-in Video pool is gone (retire_video)
CONF_POOLS = "pools"
POOLS_VERSION = 2


def retire_video(options: dict[str, Any], budgets: dict[str, dict[str, dict[str, int | None]]]) -> dict[str, Any] | None:
    """The options without the built-in Video pool, once (None: done already). A household that budgeted Video for
    someone, or moved an app to it, keeps a pool of its own by the same id and name, so its budgets, bonuses, pauses and
    history stay: it holds the starter list and the apps an adult added, less any app another pool of theirs lists (one
    pool per app), and the apps Android marks as video. Otherwise Video goes, with the apps an adult added to it: they
    count in All screen time only until put in a pool. Logged either way; the lists are made one pool per app too."""
    if options.get(CONF_POOLS, 1) >= POOLS_VERSION:
        return None
    added = {gid: list(apps or []) for gid, apps in (options.get(CONF_GROUP_APPS) or {}).items()}
    video_added = added.pop(VIDEO, [])
    customs = [dict(g) for g in options.get(CONF_GROUPS) or []]
    moved = dict(options.get(CONF_APP_GROUPS) or {})
    out = {**options, CONF_POOLS: POOLS_VERSION}
    if CONF_GROUP_APPS in options:
        out[CONF_GROUP_APPS] = added
    budgeted = sorted(
        person for person, groups in budgets.items() if any(m is not None for m in (groups.get(VIDEO) or {}).values())
    )
    moved_here = sorted(a for a, g in moved.items() if g == VIDEO)
    if any(g.get("id") == VIDEO for g in customs):
        # A pool of their own by that id already: it stays as it is
        _LOGGER.info("Hearth: the built-in Video pool is retired; the pool of your own called %r stays", VIDEO)
    elif budgeted or moved_here:
        others = (
            {a for g in customs for a in g.get("apps") or []}
            | {a for apps in added.values() for a in apps}
            | {a for a, g in moved.items() if g != VIDEO}
        )
        wanted = STARTER_VIDEO_APPS | set(video_added)
        apps = sorted(wanted - others)
        out[CONF_GROUPS] = [*customs, {"id": VIDEO, "name": "Video", "apps": apps, "category": "video"}]
        _LOGGER.warning(
            "Hearth: the built-in Video pool is retired (each app now counts in one pool). %s, so it stays as a pool of "
            "your own, \"Video\", with %d apps and the apps Android marks as video; %d apps another pool lists stay "
            "there. Remove it in Hearth's settings once YouTube and streaming have pools of their own",
            f"Video had a budget for {', '.join(budgeted)}" if budgeted else "Apps were moved to Video",
            len(apps),
            len(wanted & others),
        )
    else:
        _LOGGER.info(
            "Hearth: the built-in Video pool is retired (each app now counts in one pool); nobody had a Video budget%s",
            f", and the apps added to it ({', '.join(sorted(video_added))}) count in All screen time until put in a pool"
            if video_added
            else "",
        )
        if VIDEO in (options.get(CONF_OUTSIDE_ALL) or []):
            out[CONF_OUTSIDE_ALL] = [g for g in options[CONF_OUTSIDE_ALL] if g != VIDEO]
        if CONF_INSIDE_ALL in options:
            out[CONF_INSIDE_ALL] = [g for g in options[CONF_INSIDE_ALL] if g != VIDEO]
    # Lists that held an app twice keep it in the first (nothing is "just put" in a list here)
    return one_pool_per_app(out, out)


def day_type(day: date) -> str:
    return "weekend" if day.weekday() >= 5 else "weekday"


@dataclass
class GroupState:
    counted_min: float
    # All screen time: today's base time. A category: its configured cap (None: none, or raised to no cap)
    budget_min: int | None
    # All screen time: today's bonus (an adult's and chores' together). A category: what a raised cap adds to it
    bonus_min: int
    # Of which chores earned today (todos.py; All screen time only under the time model)
    bonus_chores: int = 0
    # Set by the time model (household.recompute, time_model.account): what holds the group (0: held), what a person
    # is shown (a category's is never more than today's time left), the bonus left today, a category's raised cap
    modeled: bool = False
    held_left: int | None = None
    usable: int | None = None
    bonus_left: int = 0
    raised: Raise | None = None
    # A category's bonus today (usable only there) and what's left of it
    cat_bonus: int = 0
    cat_bonus_left: int = 0
    # The limit today is 0: bonus time doesn't open the category (time_model.account)
    closed: bool = False
    # A category's max as an adult set it for today (before any raise)
    configured: int | None = None

    @property
    def minutes_left(self) -> int | None:
        if self.modeled:
            return self.held_left
        if self.budget_min is None:
            return None
        return max(0, int(self.budget_min + self.bonus_min - self.counted_min))

    @property
    def shown_left(self) -> int | None:
        """The minutes a person can actually use (a category's never more than today's time left)."""
        return self.usable if self.modeled else self.minutes_left


MAX_BONUS = 24 * 60


@dataclass
class LimitsData:
    # person -> group -> {"weekday": minutes | None, "weekend": minutes | None}
    budgets: dict[str, dict[str, dict[str, int | None]]] = field(default_factory=dict)
    # Today's: the day they're for, person -> group -> minutes
    day: str | None = None
    bonus: dict[str, dict[str, int]] = field(default_factory=dict)
    reached: dict[str, list[str]] = field(default_factory=dict)
    # A TV's own rules taken (or passed over) once per "device_id:profile_id" (Household.import_local_rules)
    imported: list[str] = field(default_factory=list)
    # Today's raised caps: person -> group -> Raise.view() (time_model.py)
    raises: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    # TIME_MODEL once today's per-category bonuses were made raised caps
    model: int = 1
    # Where today's changes came from, per person: [{kind, source, by, at, detail, ...}] (household.note_origin)
    origins: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Today's category bonuses: person -> group -> minutes (usable only there, past daily time and its limit)
    cat_bonus: dict[str, dict[str, int]] = field(default_factory=dict)
    # Today's grants: person -> [{id, kind: bonus | raise | unlimited, group, minutes, to, no_cap, until, at, ended,
    # taken}] (add_grant)
    grants: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


MAX_ORIGINS = 50


# The stored data's version under the time model: per-category bonuses are raised caps
TIME_MODEL = 2
# ... and every bonus, raised limit and Unlimited is a grant of its own
GRANTS_MODEL = 3

# A TV's own rules name their groups all, games and youtube (ScreenTimeRules on the TV)
TV_GROUP_ALIASES: dict[str, tuple[str, ...]] = {"youtube": ("youtube", "video")}


class Limits:
    """The household's budgets and today's bonuses, kept across restarts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"hearth.limits.{entry_id}")
        self.data = LimitsData()
        # (person, group) -> the minutes chores earned today (todos.ChoreBook.minutes_today), folded into the bonus
        self.chore_minutes: Callable[[str, str], int] | None = None
        # The weekly schedule (weekly.Week): once an adult edited a person's, it holds their limits per day, and the
        # two budgets read Monday's and Saturday's and write Monday to Friday or the weekend and the Day off
        self.week: Any = None

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        self.data = LimitsData(
            budgets=stored.get("budgets", {}),
            day=stored.get("day"),
            bonus=stored.get("bonus", {}),
            reached=stored.get("reached", {}),
            imported=stored.get("imported", []),
            raises=stored.get("raises", {}),
            # A store with no version is an older Hearth's (or a new household's: nothing to move)
            model=stored.get("model", 1),
            origins=stored.get("origins", {}),
            cat_bonus=stored.get("cat_bonus", {}),
            grants=stored.get("grants", {}),
        )
        if self.migrate_bonuses():
            self._save()

    def _stored(self) -> dict[str, Any]:
        return {
            "budgets": self.data.budgets,
            "day": self.data.day,
            "bonus": self.data.bonus,
            "reached": self.data.reached,
            "imported": self.data.imported,
            "raises": self.data.raises,
            "model": self.data.model,
            "origins": self.data.origins,
            "cat_bonus": self.data.cat_bonus,
            "grants": self.data.grants,
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._stored, 5)

    async def async_flush(self) -> None:
        await self._store.async_save(self._stored())

    def migrate_bonuses(self) -> bool:
        """Once: today's per-category bonuses (an older Hearth's "+30 games") become raised caps by as many minutes.
        All screen time's bonus stays today's bonus time. Nothing counts twice: a category's minutes leave the bonus
        as they go to its raise, and the version is saved with them. Says whether it ran."""
        if self.data.model >= TIME_MODEL:
            return False
        moved = 0
        for person, groups in self.data.bonus.items():
            for group in [g for g in groups if g != ALL]:
                minutes = int(groups.pop(group) or 0)
                if minutes:
                    held = Raise.of(self.data.raises.get(person, {}).get(group)) or Raise()
                    self.data.raises.setdefault(person, {})[group] = Raise(
                        held.add + minutes, held.to, held.no_cap, held.until
                    ).view()
                    moved += 1
        self.data.model = TIME_MODEL
        if moved:
            _LOGGER.info("Hearth: %d of today's category bonuses are raised caps now (the time model)", moved)
        return True

    def new_day(self, today: date) -> bool:
        """Starts today's bonus and marks afresh when the day changed; says whether it did."""
        if self.data.day == today.isoformat():
            return False
        self.data.day = today.isoformat()
        self.data.bonus = {}
        self.data.reached = {}
        self.data.raises = {}
        self.data.origins = {}
        self.data.cat_bonus = {}
        self.data.grants = {}
        self._save()
        return True

    def add_origin(self, person: str, record: dict[str, Any]) -> None:
        """Where one of today's changes came from (household.note_origin); the latest MAX_ORIGINS a person."""
        kept = self.data.origins.setdefault(person, [])
        kept.append(record)
        del kept[:-MAX_ORIGINS]
        self._save()

    def end_origin(self, person: str, origin_id: str, by: str | None) -> None:
        """Notes that an origin's change was ended now ([by]: the adult's name when known), once: it stays ended."""
        from homeassistant.util import dt as dt_util

        record = next((o for o in self.data.origins.get(person, []) if o.get("id") == origin_id), None)
        if record is None or record.get("ended_at"):
            return
        record["ended_at"] = dt_util.now().isoformat()
        record["ended_by"] = by
        self._save()

    def budget(self, person: str, group: str, kind: str) -> int | None:
        if self.week is not None and self.week.is_set(person):
            return self.week.budget_of_kind(person, group, kind)
        return self.data.budgets.get(person, {}).get(group, {}).get(kind)

    def set_budget(self, person: str, group: str, kind: str, minutes: int | None) -> None:
        self.data.budgets.setdefault(person, {}).setdefault(group, {})[kind] = minutes
        if self.week is not None:
            self.week.set_budget_kind(person, group, kind, minutes)
        self._save()

    def take_rules(self, key: str, person: str, budgets: dict[str, dict[str, int]], groups: set[str]) -> bool:
        """A TV's own rules for one of its profiles ([key]: "device_id:profile_id"), mapped to [person]: they become
        the person's budgets when the person has none yet, once per key. The TV's YouTube group goes to Home Assistant's
        YouTube group, else Video; a group Home Assistant has nothing like is left out. Says whether any budget was set."""
        if key in self.data.imported:
            return False
        self.data.imported.append(key)
        taken = False
        if not any(m is not None for g in self.data.budgets.get(person, {}).values() for m in g.values()):
            for tv_group, kinds in budgets.items():
                # The TV's YouTube group is Home Assistant's own YouTube group when it has one, else Video (which
                # holds YouTube and HearthTube); other groups match by id
                group = next((g for g in TV_GROUP_ALIASES.get(tv_group, (tv_group,)) if g in groups), None)
                if group is None or group in self.data.budgets.get(person, {}):
                    continue
                for kind, minutes in kinds.items():
                    if kind in DAY_TYPES:
                        self.data.budgets.setdefault(person, {}).setdefault(group, {})[kind] = minutes
                        if self.week is not None:
                            self.week.set_budget_kind(person, group, kind, minutes)
                        taken = True
        self._save()
        return taken

    # Grants: each bonus (general or a category's), raised limit and Unlimited is its own record, linked to its origin
    # by id; the effective numbers are computed from them (see docs/contracts/time-model.md, Grants)

    def add_grant(
        self,
        person: str,
        kind: str,
        group: str | None = None,
        minutes: int = 0,
        to: int | None = None,
        no_cap: bool = False,
        until: str | None = None,
        grant_id: str | None = None,
        **about: Any,
    ) -> dict[str, Any]:
        """A new grant today: kind bonus (general when [group] is None), raise or unlimited."""
        import secrets

        from homeassistant.util import dt as dt_util

        record = {
            "id": grant_id or secrets.token_hex(6),
            "kind": kind,
            "group": group,
            "minutes": int(minutes),
            "to": to,
            "no_cap": bool(no_cap),
            "until": until,
            "at": dt_util.utcnow().isoformat(),
            "ended": None,
            "taken": 0,
            **about,
        }
        self.data.grants.setdefault(person, []).append(record)
        self._save()
        return record

    def grant(self, person: str, grant_id: str) -> dict[str, Any] | None:
        return next((g for g in self.data.grants.get(person, []) if g["id"] == grant_id), None)

    def grants(self, person: str, kind: str, group: Any = ..., now: Any = None) -> list[dict[str, Any]]:
        """The person's grants of [kind] (and [group]; ... any), oldest first: a raise or Unlimited only while active
        (not ended, its until not passed: [now]); a bonus always (its spent part stays given)."""
        out = []
        for g in self.data.grants.get(person, []):
            if g["kind"] != kind or (group is not ... and g.get("group") != group):
                continue
            if kind != "bonus":
                if g.get("ended"):
                    continue
                if now is not None and g.get("until"):
                    from homeassistant.util import dt as dt_util

                    until = dt_util.parse_datetime(g["until"])
                    if until is not None and until <= now:
                        continue
            out.append(g)
        return out

    @staticmethod
    def given(grant: dict[str, Any]) -> int:
        """What a bonus grant gives now (its minutes, less what an end took back)."""
        return max(0, int(grant.get("minutes") or 0) - int(grant.get("taken") or 0))

    def end_grant(self, person: str, grant_id: str, unused: int | None = None) -> dict[str, Any] | None:
        """Ends a raise or Unlimited grant; takes [unused] minutes back from a bonus grant (never more than it
        gives). The grant, None when there's no such."""
        from homeassistant.util import dt as dt_util

        record = self.grant(person, grant_id)
        if record is None:
            return None
        if record["kind"] == "bonus":
            take = max(0, min(int(unused or 0), self.given(record)))
            record["taken"] = int(record.get("taken") or 0) + take
        record["ended"] = dt_util.utcnow().isoformat()
        self._save()
        return record

    def take_back(self, person: str, group: str | None, minutes: int) -> int:
        """hearth.remove_time (and a lowered bonus): up to [minutes] of the bonus given (general: [group] None, or one
        category's), the newest grant first, then an older adjustment of the number entity's; never more than the net
        bonus given (chores' minutes stay, and daily time itself is never cut). The minutes taken back."""
        left = max(0, min(int(minutes), self._net(person, group)))
        taken = 0
        for record in reversed(self.grants(person, "bonus", group)):
            take = min(left, self.given(record))
            if take:
                record["taken"] = int(record.get("taken") or 0) + take
                left -= take
                taken += take
            if not left:
                break
        store = self.data.bonus if group is None else self.data.cat_bonus
        key = ALL if group is None else group
        adjust = int(store.get(person, {}).get(key, 0))
        if left and adjust > 0:
            more = min(left, adjust)
            store[person][key] = adjust - more
            taken += more
        # Always saved: a take-back from the adjustment is a change too
        self._save()
        return taken

    def _net(self, person: str, group: str | None) -> int:
        """The net bonus given (grants and the adjustment; chores' aside), never below 0."""
        return max(0, self.bonus(person, ALL) if group is None else self.cat_bonus(person, group))

    def bonus(self, person: str, group: str) -> int:
        """Daily time: the bonus time adults, asks and the day off gave today (its grants, and an older adjustment of
        the number entity's); chores' aside. A category: what its raised limits add now (expired ones aside)."""
        from homeassistant.util import dt as dt_util

        if group != ALL:
            held = self.raise_of(person, group, dt_util.now())
            return held.add if held else 0
        return self.data.bonus.get(person, {}).get(group, 0) + sum(self.given(g) for g in self.grants(person, "bonus", None))

    def set_bonus(self, person: str, group: str, minutes: int) -> None:
        """The number entities. Daily time's: today's bonus to [minutes]: more is an adjustment beside the grants, less
        takes the difference back from them, newest first (never a negative adjustment: it can't cut daily time).
        A category's: what its raised limit adds, beside the active raise grants "by" ("to" raises aside)."""
        from homeassistant.util import dt as dt_util

        minutes = max(-MAX_BONUS, min(MAX_BONUS, minutes))
        if group != ALL:
            held = Raise.of(self.data.raises.get(person, {}).get(group)) or Raise()
            active = [g for g in self.grants(person, "raise", group, dt_util.now()) if g.get("to") is None]
            # The number sets the total: the oldest "by" grants that fit in it stay, the others end (with their
            # origins) and the adjustment makes up the rest. Never a negative offset beside a grant: ending that grant
            # later would take its minutes off a second time
            kept, room = [], max(0, minutes)
            for g in active:
                given = int(g.get("minutes") or 0)
                if 0 < given <= room:
                    kept.append(g)
                    room -= given
                else:
                    self.end_grant(person, g["id"])
                    self.end_origin(person, g["id"], None)
            grants = sum(int(g.get("minutes") or 0) for g in kept)
            self.set_raise(person, group, Raise(minutes - grants, held.to, held.no_cap, held.until))
            return
        current = self.bonus(person, ALL)
        if minutes >= current:
            store = self.data.bonus.setdefault(person, {})
            store[ALL] = max(0, int(store.get(ALL, 0))) + (minutes - current)
            self._save()
        else:
            self.take_back(person, None, current - minutes)

    def cat_bonus(self, person: str, group: str) -> int:
        """Today's bonus for one category (hearth.add_time with a category): usable only there."""
        return int(self.data.cat_bonus.get(person, {}).get(group, 0)) + sum(
            self.given(g) for g in self.grants(person, "bonus", group)
        )

    def set_cat_bonus(self, person: str, group: str, minutes: int) -> None:
        """An adjustment of one category's bonus beside its grants; never below 0 (it can't take time away)."""
        minutes = max(0, min(MAX_BONUS, int(minutes)))
        if minutes:
            self.data.cat_bonus.setdefault(person, {})[group] = minutes
        else:
            self.data.cat_bonus.get(person, {}).pop(group, None)
        self._save()

    def raise_of(self, person: str, group: str, now: Any = None) -> Raise | None:
        """The category's raised limit today from its active raise grants and an adjustment (the number entity):
        the minutes "by" add up; a "to" or "no limit" sets a floor, the highest wins ([now]: an aware datetime; None:
        ends aren't checked)."""
        adjust = Raise.of(self.data.raises.get(person, {}).get(group))
        grants = self.grants(person, "raise", group, now)
        if adjust is None and not grants:
            return None
        add = (adjust.add if adjust else 0) + sum(int(g.get("minutes") or 0) for g in grants if g.get("to") is None)
        tos = [int(g["to"]) for g in grants if g.get("to") is not None] + ([adjust.to] if adjust and adjust.to is not None else [])
        no_cap = any(g.get("no_cap") for g in grants) or bool(adjust and adjust.no_cap)
        ends = [g["until"] for g in grants if g.get("until")]
        until = None if len(ends) < len(grants) or not ends else max(ends)
        return Raise(add, max(tos) if tos else None, no_cap, until)

    def set_raise(self, person: str, group: str, held: Raise | None) -> None:
        """The adjustment of a category's limit today (the number entity, a migration). None, or one that changes
        nothing: none."""
        if held is None or (not held.add and held.to is None and not held.no_cap):
            self.data.raises.get(person, {}).pop(group, None)
        else:
            self.data.raises.setdefault(person, {})[group] = held.view()
        self._save()

    def end_raises(self, person: str, group: str | None) -> list[str]:
        """Every raise of [group] (every category's: None) ends now: its grants and the adjustment. The categories."""
        ended = set()
        for g in self.grants(person, "raise"):
            if group is None or g.get("group") == group:
                self.end_grant(person, g["id"])
                ended.add(g["group"])
        for gid in list(self.data.raises.get(person, {})):
            if group is None or gid == group:
                self.set_raise(person, gid, None)
                ended.add(gid)
        return sorted(ended)

    def prune_raises(self, now: Any) -> bool:
        """An adjustment whose time is up goes; says whether any did (a grant's end is checked as it's read)."""
        gone = False
        for person, groups in self.data.raises.items():
            for group in list(groups):
                held = Raise.of(groups[group])
                if held is not None and held.until is not None:
                    from homeassistant.util import dt as dt_util

                    until = dt_util.parse_datetime(held.until)
                    if until is not None and until <= now:
                        del groups[group]
                        gone = True
        if gone:
            self._save()
        return gone

    def migrate_grants(self, unlimited: dict[str, dict[str, Any]], origin_of) -> bool:
        """Once (GRANTS_MODEL): today's bonus time, category bonuses, raised limits and a running Unlimited become one
        grant each, linked to their latest origin ([origin_of](person, kind, group) -> id or None). Nothing is counted
        twice: what moves to a grant leaves the older store. [unlimited]: person -> its running window."""
        if self.data.model >= GRANTS_MODEL:
            return False
        for person, groups in list(self.data.bonus.items()):
            minutes = int(groups.get(ALL) or 0)
            if minutes > 0:
                groups[ALL] = 0
                self.add_grant(person, "bonus", None, minutes, grant_id=origin_of(person, "bonus", None))
        for person, groups in list(self.data.cat_bonus.items()):
            for group, minutes in list(groups.items()):
                if minutes > 0:
                    del groups[group]
                    self.add_grant(person, "bonus", group, minutes, grant_id=origin_of(person, "bonus", group))
        for person, groups in list(self.data.raises.items()):
            for group, stored in list(groups.items()):
                held = Raise.of(stored)
                if held is None:
                    continue
                del groups[group]
                # An older raise "to" counted its "by" on top (to + add): kept as the same limit, a floor now
                self.add_grant(
                    person, "raise", group, 0 if held.to is not None else held.add,
                    None if held.to is None else held.to + held.add, held.no_cap, held.until,
                    grant_id=origin_of(person, "raise", group),
                )
        for person, window in unlimited.items():
            self.add_grant(
                person, "unlimited", None, until=window.get("until"), open=bool(window.get("open")),
                allow=window.get("allow"), grant_id=origin_of(person, "unlimited", None),
            )
        self.data.model = GRANTS_MODEL
        self._save()
        return True

    def chores_today(self, person: str, groups: list[str]) -> int:
        """Every chore minute the person earned today, whatever group its reward names: chores give bonus time."""
        if not self.chore_minutes:
            return 0
        return sum(max(0, self.chore_minutes(person, g)) for g in groups)

    def mark_reached(self, person: str, group: str) -> bool:
        """Notes that the person's group reached 0 today; False if it was noted already."""
        marks = self.data.reached.setdefault(person, [])
        if group in marks:
            return False
        marks.append(group)
        self._save()
        return True

    def is_reached(self, person: str, group: str) -> bool:
        """Whether the person's group reached 0 today (and nothing reopened it since)."""
        return group in self.data.reached.get(person, [])

    def clear_reached(self, person: str, group: str) -> bool:
        """A bonus reopened the group: reaching 0 again fires again. Says whether it was marked."""
        marks = self.data.reached.get(person, [])
        if group in marks:
            marks.remove(group)
            self._save()
            return True
        return False

    def state(self, person: str, group: str, counted_min: float, kind: str, budget: Any = ...) -> GroupState:
        """The group's state today, with the budget for [kind] of day (SCHOOL_DAY or OTHER_DAY), or [budget] (today's
        limit from the weekly schedule) when given."""
        chores = max(0, self.chore_minutes(person, group)) if self.chore_minutes else 0
        bonus = max(-MAX_BONUS, min(MAX_BONUS, self.bonus(person, group) + chores))
        return GroupState(counted_min, self.budget(person, group, kind) if budget is ... else budget, bonus, chores)
