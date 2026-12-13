"""The status a Hearth device posts (a TV's is the same JSON as its webhook post, see docs/home-assistant.md), made safe.

Everything a TV sends is untrusted: only known fields are kept, text is shortened and stripped of control characters,
numbers are bounded, and nothing is ever used as a template.
"""

from __future__ import annotations

import re
from typing import Any

from .const import APP_CATEGORIES, CAPS, MAX_CAPS, TV_STATES
from .profiles import is_local_key, is_ref

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

MAX_TEXT = 255
MAX_PROFILES = 20
MAX_APPS = 100
MAX_SECONDS_PER_DAY = 24 * 60 * 60

_TEXT_FIELDS = (
    "app",
    "app_package",
    "media_app",
    "media_title",
    "media_artist",
    "media_album",
    "profile",
    "profile_id",
    # Who profile_id is across the household's TVs ("name:sam"): its serial is this TV's own
    "profile_ref",
    "screen_time_reason",
    "screen_time_text",
    "screen_time_unlocks_at",
    "screen_time_unlocks_at_iso",
    "screen_time_event",
    "day",
    # The parent PINs a TV keeps (their version): their hashes are sent again only when they changed
    "parent_pins_version",
)
# google_time_up: Google TV's own Kids daily limit holds the profile in front (its time up screen), which Hearth can't lift
# media_can_pause: the front app's media session takes a pause (false for live TV); hearth.tv_duck mutes instead
_BOOL_FIELDS = ("now_playing_available", "kids_profile", "screen_time_up", "google_time_up", "media_can_pause")
_INT_FIELDS = {
    "media_duration_s": (0, 7 * MAX_SECONDS_PER_DAY),
    # Where the media session is (seconds) as of media_position_at (epoch milliseconds), for "8 min left"
    "media_position_s": (0, 7 * MAX_SECONDS_PER_DAY),
    "media_position_at": (0, 2**53),
    "screen_time_minutes_left": (0, 24 * 60),
    "screen_time_seen_at": (0, 2**53),
    "screen_time_event_at": (0, 2**53),
    "seconds_today": (0, MAX_SECONDS_PER_DAY),
    # How many times the TV's Parent PIN pad has locked out wrong guesses since it was installed (only goes up)
    "pin_lockouts": (0, 2**31),
    # The device's contract version (const.CONTRACT)
    "contract": (0, 1000),
    # The device's offset from UTC now, in minutes (-300 for EST): a day that differs from Hearth's because the
    # device is in another time zone isn't a moved clock (hub._on_hearth_day). UTC-14:00 to UTC+14:00
    "utc_offset_minutes": (-14 * 60, 14 * 60),
}


def text(value: Any, limit: int = MAX_TEXT) -> str | None:
    """A string without control characters, at most [limit] long; None for anything else or an empty one."""
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL.sub("", value).strip()[:limit]
    return cleaned or None


def number(value: Any, low: int, high: int) -> int | None:
    """A whole number within [low, high] (a float is rounded down); None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value:  # NaN
        return None
    whole = int(value)
    return whole if low <= whole <= high else None


def _seconds_by_app(value: Any) -> dict[str, int]:
    """{"<package>": seconds}, at most MAX_APPS of them."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for package, seconds in value.items():
        if len(out) >= MAX_APPS:
            break
        name = text(package, 128)
        count = number(seconds, 0, MAX_SECONDS_PER_DAY)
        if name and count is not None:
            out[name] = count
    return out


def _usage_today(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for profile_id, usage in value.items():
        if len(out) >= MAX_PROFILES:
            break
        key = text(profile_id, 128)
        if not key or not isinstance(usage, dict):
            continue
        out[key] = {
            "profile_name": text(usage.get("profile_name")),
            "profile_ref": _ref(usage.get("profile_ref")),
            "seconds": number(usage.get("seconds"), 0, MAX_SECONDS_PER_DAY) or 0,
            "apps": _seconds_by_app(usage.get("apps")),
            "playing": _seconds_by_app(usage.get("playing")),
        }
    return out


def _ref(value: Any) -> str | None:
    found = text(value, 70)
    return found if is_ref(found) else None


def _profiles(value: Any) -> dict[str, dict[str, Any]]:
    """Every profile the TV knows, by its own key: {"name", "ref", "kids"}."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for profile_id, entry in value.items():
        if len(out) >= MAX_PROFILES:
            break
        key = text(profile_id, 128)
        if not is_local_key(key) or not isinstance(entry, dict):
            continue
        kids = entry.get("kids")
        out[key] = {"name": text(entry.get("name")), "ref": _ref(entry.get("ref")), "kids": kids if isinstance(kids, bool) else None}
    return out


def clean_status(raw: Any) -> dict[str, Any] | None:
    """The status with only known, safe fields; None when [raw] isn't a JSON object."""
    if not isinstance(raw, dict):
        return None
    status: dict[str, Any] = {}
    screen = raw.get("screen")
    status["screen"] = screen if screen in ("on", "off") else None
    state = raw.get("state")
    status["state"] = state if state in TV_STATES else None
    for field in _TEXT_FIELDS:
        status[field] = text(raw.get(field))
    for field in _BOOL_FIELDS:
        value = raw.get(field)
        status[field] = value if isinstance(value, bool) else None
    for field, (low, high) in _INT_FIELDS.items():
        status[field] = number(raw.get(field), low, high)
    allowed = raw.get("allowed_apps")
    status["allowed_apps"] = (
        [name for name in (text(a, 128) for a in allowed[:MAX_APPS]) if name] if isinstance(allowed, list) else None
    )
    status["app_seconds_today"] = _seconds_by_app(raw.get("app_seconds_today"))
    status["playing_seconds_today"] = _seconds_by_app(raw.get("playing_seconds_today"))
    status["usage_today"] = _usage_today(raw.get("usage_today"))
    status["profiles"] = _profiles(raw.get("profiles"))
    status["profile_ref"] = _ref(raw.get("profile_ref"))
    status["app_categories"] = _categories(raw.get("app_categories"))
    # Contract 3: the client app (its id is checked against the one locked at pairing) and its own checks, shown as
    # given (client.py). catalog_categories is no longer read: Hearth knows app categories itself (categories.py)
    from .client import clean_checks, clean_client

    status["client"] = clean_client(raw.get("client"))
    status["checks"] = clean_checks(raw.get("checks"))
    # The one-shot commands (commands.py) the TV ran, or couldn't, since its last post
    status["commands_done"] = _commands_done(raw.get("commands_done"))
    # A TV's own screen-time rules for its kids profiles, from before it was paired: Hearth takes them as a kid's
    # first budgets (Household.import_local_rules)
    status["local_rules"] = local_rules(raw.get("local_rules"))
    # What the device says it can do (const.CAPS); None when it didn't say, and its kind's apply (hub.has_cap)
    status["caps"] = caps(raw.get("caps"))
    # A TV's Bluetooth sharing (bt_proxy.py): its value, what it comes to, and while on how ESPHome reaches it. The
    # key in it is taken out before the status is kept (hub.update_status)
    from .bt_proxy import clean_report

    status["bluetooth_proxy"] = clean_report(raw.get("bluetooth_proxy"))
    # What the TV did with a pause for voice (hearth.tv_duck, cap voice_pause)
    status["voice_pause"] = voice_pause(raw.get("voice_pause"))
    return status


_VOICE_ID = re.compile(r"^[0-9a-f]{16}$")


def voice_pause(value: Any) -> dict[str, str] | None:
    """{"id", "result"} (tv_duck.VOICE_RESULTS; anything else is "failed"); None for anything without a good id."""
    from .tv_duck import VOICE_RESULTS

    if not isinstance(value, dict) or not isinstance(value.get("id"), str) or not _VOICE_ID.match(value["id"]):
        return None
    result = value.get("result")
    return {"id": value["id"], "result": result if result in VOICE_RESULTS else "failed"}


def caps(value: Any) -> list[str] | None:
    """The known capabilities in a list of at most MAX_CAPS strings, each once (unknown ones dropped: a newer device
    may know more); None for anything but a list."""
    if not isinstance(value, list):
        return None
    return list(dict.fromkeys(c for c in value[:MAX_CAPS] if isinstance(c, str) and c in CAPS))


MAX_RULES_PROFILES = 20
MAX_RULES_GROUPS = 20
_GROUP_ID = re.compile(r"^[a-z0-9_]{1,32}$")


def _minutes_pair(value: Any) -> dict[str, int]:
    """{"weekday": minutes, "weekend": minutes}, each left out when there is no limit."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for kind in ("weekday", "weekend"):
        minutes = number(value.get(kind), 0, 24 * 60)
        if minutes is not None:
            out[kind] = int(minutes)
    return out


def local_rules(value: Any) -> dict[str, dict[str, dict[str, int]]] | None:
    """{profile_id: {group id: {"weekday": minutes, "weekend": minutes}}} from a TV's own rules
    ({profile_id: {"all": {weekday, weekend}, "groups": [{id, weekday, weekend}]}}); None when it sent none."""
    if not isinstance(value, dict):
        return None
    out: dict[str, dict[str, dict[str, int]]] = {}
    for profile_id, rules in list(value.items())[:MAX_RULES_PROFILES]:
        if not isinstance(profile_id, str) or not is_local_key(text(profile_id, 128)) or not isinstance(rules, dict):
            continue
        groups: dict[str, dict[str, int]] = {}
        if minutes := _minutes_pair(rules.get("all")):
            groups["all"] = minutes
        listed = rules.get("groups")
        for group in listed[:MAX_RULES_GROUPS] if isinstance(listed, list) else []:
            if not isinstance(group, dict) or not isinstance(group.get("id"), str) or not _GROUP_ID.match(group["id"]):
                continue
            if minutes := _minutes_pair(group):
                groups.setdefault(group["id"], minutes)
        if groups:
            out[profile_id] = groups
    return out


# What a TV says it did with a command; anything else it says counts as "failed"
COMMAND_RESULTS = ("ok", "failed", "refused")
MAX_COMMANDS_DONE = 20
_COMMAND_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _commands_done(value: Any) -> list[dict[str, Any]]:
    """[{"id", "result": ok | failed | refused, "error": a short reason}] (a bare id is "ok"), at most
    MAX_COMMANDS_DONE."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value[:MAX_COMMANDS_DONE]:
        if isinstance(item, str):
            item = {"id": item, "result": "ok"}
        if not isinstance(item, dict):
            continue
        command_id = item.get("id")
        if not isinstance(command_id, str) or not _COMMAND_ID.match(command_id):
            continue
        result = item.get("result")
        out.append(
            {
                "id": command_id,
                "result": result if result in COMMAND_RESULTS else "failed",
                "error": text(item.get("error"), 64),
            }
        )
    return out


def _categories(value: Any) -> dict[str, str]:
    """{"<package>": "game" | "video" | ...}: what Android says each app is, at most MAX_APPS."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, str] = {}
    for package, category in value.items():
        if len(out) >= MAX_APPS:
            break
        name = text(package, 128)
        if name and category in APP_CATEGORIES:
            out[name] = category
    return out
