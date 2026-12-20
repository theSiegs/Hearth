"""The fake household, made from a seed (docs/testing.md, "The household"). No real data: the adult is Alex, the kids
are Sam and Robin, ids are made up.

Sam: a phone, a tablet and a Google TV in Family Link; an Xbox and a Windows PC in Family Safety; the family Switch.
Robin: a phone in Family Link, a newly supervised tablet Google lists no time data for yet; the family Switch (shared
with Sam) and a Switch of their own.

Each integration's part is drawn from its own random stream (seeded from the seed), so adding to one never changes
another's.
"""

from __future__ import annotations

import random
from typing import Any

from testing.fakes.household.familylink import ALWAYS, BLOCKED, CAPS_PHONE, CAPS_TV, NONE

SAM_ID = "100000000000000000002"
ROBIN_ID = "100000000000000000003"

# (package, title, group the seed draws usage for)
APPS = [
    ("com.google.android.youtube", "YouTube", "youtube"),
    ("com.thesiegs.hearthtube", "HearthTube", "youtube"),
    ("com.whatsapp", "WhatsApp", "messaging"),
    ("com.google.android.apps.messaging", "Messages", "messaging"),
    ("com.example.blocks", "Example Blocks", "games"),
    ("com.example.racer", "Example Racer", "games"),
    ("com.example.drawing", "Example Drawing", "other"),
    ("com.example.music", "Example Music", "music"),
    ("com.android.chrome", "Chrome", "other"),
    ("com.google.android.apps.classroom", "Classroom", "school"),
    ("com.thesiegs.glint", "Glint", "launcher"),
]
WEEKDAYS = [str(d) for d in range(1, 8)]
SCHOOL_DAYS = [str(d) for d in range(1, 6)]


def _apps(rng: random.Random, blocked: list[str]) -> dict[str, Any]:
    apps = {}
    for package, title, _group in APPS:
        setting: Any = NONE
        if package in blocked:
            setting = BLOCKED
        elif package == "com.thesiegs.glint":
            setting = ALWAYS
        elif package == "com.google.android.youtube" and rng.random() < 0.5:
            setting = {"limit": 120, "enabled": True}
        apps[package] = {"title": title, "setting": setting, "installed": True}
    return apps


def _usage(rng: random.Random, share: float) -> dict[str, float]:
    """Seconds today per app, a little of each."""
    used = {}
    for package, _title, group in APPS:
        if group in ("launcher", "school") or rng.random() > share:
            continue
        used[package] = float(rng.randint(1, 20) * 60)
    return used


def _child(rng: random.Random, name: str, devices: dict[str, Any], blocked: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "devices": devices,
        "apps": _apps(rng, blocked),
        "pause_records": {},
        "policies": {
            "school_time_weekly": True,
            "bedtime_weekly": True,
            "daily_limit_switch": True,
            "downtime_unlimited_apps": False,
        },
        "school_slots": {d: {"start": "08:10", "end": "15:00", "enabled": True} for d in SCHOOL_DAYS},
        "bedtime_slots": {d: {"start": "21:00", "end": "06:30", "enabled": True} for d in WEEKDAYS},
        "daily_limit_rows": {d: {"minutes": 120} for d in WEEKDAYS},
        "overrides": [],
        "sites": {"filter_level": "safeSites", "approved": [], "blocked": []},
    }


# Family Safety (16-digit Microsoft account ids, made up)
SAM_FS_ID = "1000000000000002"
FS_WEEKDAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
# (app id, name); Xbox ids start x:xboxplt: (what Hearth's Xbox filter counts)
FS_APPS = [
    ("x:xboxplt:9N0000000001", "Example Racing Game"),
    ("x:xboxplt:9N0000000002", "Example Block Builder"),
    ("x:xboxplt:9N0000000003", "Example Video App"),
    ("appx:Example.Paint_8wekyb3d8bbwe", "Example Paint"),
    ("x:windowsplt:9N0000000010", "Example Store Game"),
    ("win32:C:/Games/example/launcher.exe", "Example Launcher"),
    ("a:com.example.chat", "Example Chat"),
]

# Nintendo (opaque console ids without "_", player ids)
FAMILY_SWITCH_ID = "a1b2c3d4e5f6"
ROBIN_SWITCH_ID = "f6e5d4c3b2a1"
SAM_PLAYER_ID = "p1sam0001"
ROBIN_PLAYER_ID = "p2robin0002"
ROBIN_OWN_PLAYER_ID = "p3robin0003"
SWITCH_APPS = [
    ("0100ABCDEF012000", "Example Kart Game"),
    ("0100ABCDEF013000", "Example Island Life"),
    ("0100ABCDEF014000", "Example Shooter"),
]
NINTENDO_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _fs_day(limit: int, start: int, end: int) -> dict[str, int]:
    return {"limit": limit, "start": start, "end": end}


def family_safety(seed: int) -> dict[str, Any]:
    rng = random.Random(f"family_safety-{seed}")
    school = {d: _fs_day(120, 7 * 60, 21 * 60) for d in FS_WEEKDAYS}
    for d in ("friday", "saturday"):
        school[d] = _fs_day(180, 7 * 60, 22 * 60)
    # All day, so the lab (it runs at night) tests Hearth's own Xbox hold, never Microsoft's allowed hours
    xbox = {d: _fs_day(90, 0, 24 * 60) for d in FS_WEEKDAYS}
    apps = []
    for app_id, name in FS_APPS:
        apps.append({
            "app_id": app_id,
            "app_name": name,
            "blocked": app_id == "x:xboxplt:9N0000000003",
            "usage_minutes": float(rng.randint(0, 30)) if rng.random() < 0.6 else 0.0,
            "limit_minutes": 60 if app_id == "x:xboxplt:9N0000000001" else None,
            "limit_enabled": True if app_id == "x:xboxplt:9N0000000001" else None,
        })
    usage = {
        "Windows": int(sum(a["usage_minutes"] for a in apps if not a["app_id"].startswith(("x:xboxplt:", "a:")))),
        "Xbox": int(sum(a["usage_minutes"] for a in apps if a["app_id"].startswith("x:xboxplt:"))),
    }
    return {
        "children": {
            SAM_FS_ID: {
                "first_name": "Sam",
                "surname": "Rivera",
                "platforms": ["Windows", "Xbox"],
                "xbox_linked": True,
                "locks_known": True,
                "limits_enabled": True,
                "usage_date": None,  # the fake's first reading starts today's (keeps the seeded usage)
                "usage_today": usage,
                "windows_week": school,
                "xbox_week": xbox,
                "overrides": {"Windows": {"type": "none", "until": None}, "Xbox": {"type": "none", "until": None}},
                "apps": apps,
                "paused": {},
                "requests": [],
                "sites": {"blocked": ["https://example-blocked.test/"], "allowed": [], "filter_enabled": True},
                "saved_policy": None,
            }
        },
        "connection": {"state": "connected", "reauth_required": False},
    }


def _regulation(limit: int | None, alarm: str | None = "21:00", end: str | None = "06:30") -> dict[str, Any]:
    return {"limit": limit, "bedtime_alarm": alarm, "bedtime_end": end}


def nintendo(seed: int) -> dict[str, Any]:
    rng = random.Random(f"nintendo-{seed}")

    def apps(count: int) -> list[dict[str, Any]]:
        return [{"application_id": a, "name": n, "allowed": False, "image": None} for a, n in SWITCH_APPS[:count]]

    sam_minutes, robin_minutes = rng.randint(0, 40), rng.randint(0, 40)
    weekdays = {d: _regulation(120 if d not in ("saturday", "sunday") else 180) for d in NINTENDO_WEEKDAYS}
    return {
        "consoles": {
            # Shared by Sam and Robin, a limit per weekday
            FAMILY_SWITCH_ID: {
                "name": "Family Switch",
                "model": "Switch",
                "timer_mode": "each_day_of_the_week",
                "suspend": False,
                "daily": _regulation(120),
                "weekdays": weekdays,
                "extra": None,
                "extra_date": None,
                "bedtime_push": 0,
                "minutes": sam_minutes + robin_minutes,
                "summary_date": None,  # today's when the fake starts (its seeded minutes)
                "last_sync": None,
                "players": [
                    {"player_id": SAM_PLAYER_ID, "nickname": "Sam", "minutes": sam_minutes},
                    {"player_id": ROBIN_PLAYER_ID, "nickname": "Robin", "minutes": robin_minutes},
                ],
                "apps": apps(3),
                "available": True,
            },
            # Robin's own, one limit every day
            ROBIN_SWITCH_ID: {
                "name": "Robin's Switch",
                "model": "Switch 2",
                "timer_mode": "daily",
                "suspend": False,
                "daily": _regulation(90, "20:30", "07:00"),
                "weekdays": {d: _regulation(90, "20:30", "07:00") for d in NINTENDO_WEEKDAYS},
                "extra": None,
                "extra_date": None,
                "bedtime_push": 0,
                "minutes": 0,
                "summary_date": None,
                "last_sync": None,
                "players": [{"player_id": ROBIN_OWN_PLAYER_ID, "nickname": "Robin", "minutes": 0}],
                "apps": apps(2),
                "available": True,
            },
        }
    }


def household(seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    sam_devices = {
        "samphone01": {"name": "Sam Phone", "model": "Pixel 8", "capabilities": CAPS_PHONE,
                       "app_usage_today": _usage(rng, 0.6), "bonuses": [], "battery": rng.randint(30, 100)},
        "samtablet01": {"name": "Sam Tablet", "model": "Galaxy Tab", "capabilities": CAPS_PHONE,
                        "app_usage_today": _usage(rng, 0.3), "bonuses": [], "battery": rng.randint(30, 100)},
        "samtv01": {"name": "Sam TV", "model": "Google TV", "capabilities": CAPS_TV,
                    "app_usage_today": _usage(rng, 0.2), "bonuses": []},
    }
    robin_devices = {
        "robinphone01": {"name": "Robin Phone", "model": "Pixel 7a", "capabilities": CAPS_PHONE,
                         "app_usage_today": _usage(rng, 0.5), "bonuses": [], "battery": rng.randint(30, 100)},
        # Newly supervised: Google lists no time data for it yet (it never takes a daily limit meanwhile)
        "robintablet01": {"name": "Robin Tablet", "model": "Galaxy Tab", "capabilities": CAPS_PHONE,
                          "listed_in_applied_limits": False, "app_usage_today": {}, "bonuses": []},
    }
    return {
        "seed": seed,
        "familylink": {
            "children": {
                SAM_ID: _child(rng, "Sam", sam_devices, blocked=["com.example.racer"]),
                ROBIN_ID: _child(rng, "Robin", robin_devices, blocked=[]),
            }
        },
        "family_safety": family_safety(seed),
        "nintendo": nintendo(seed),
    }
