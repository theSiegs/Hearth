"""Microsoft Family Safety in the fake household: the kids' Windows and Xbox schedules, usage, locks and extra time,
apps and their pauses, requests and websites, with Microsoft's and the installed fork's (ha/combined-next-4, 2.3.0)
quirks as Hearth meets them through the microsoft_family_safety integration. The stub integration
(testing/stubs/microsoft_family_safety) reads `snapshot()` and sends service calls to `call()`; tests act as the
parent in the Family Safety app (or as the console or PC) through `parent()`.

What it keeps faithful (each one is something Hearth works around):
- One override per platform: extra time (allowUntil) and a lock (blockUntil) replace each other. A lock never
  shortens a longer lock that's already there (a parent's is kept: parent_lock_kept). Extra time over our own lock
  needs replace_lock; the fork keeps the hold then, reads bonus_ours while it runs and puts the lock back on the
  first poll after it ends. Extra time over a parent's lock is refused.
- hold (who decides): ours (our lock, its end within 2 minutes of ours or no end shown), bonus_ours (extra time
  ending when ours does), parent (any other lock or extra time, or nothing in force while we hold), none. A Windows
  lock shows no end after a restart; the fork remembers the end it wrote.
- Allowed Now's reasons in Microsoft's order: locked, extra_time, no_limits, outside_allowed_hours, allowance_used,
  within_limits (unknown while the locks can't be read).
- Pause is a block: pause_app saves the prior policy and blocks; a parent unblocking it flips the row to "parent";
  resume_app gives the policy back; an app a parent blocked is skipped "already blocked".
- Weekdays run Sunday = 0. Windows has 7 limits and one allowed window a day in half-hour slots; the Xbox's limits
  exist only while its schedule is on. today_only changes are put back at local midnight, unless a parent changed
  that day since.
- Requests: approving gives allowUntil now + minutes on the request's platform; the answer is remembered for the
  resolved event (via "service"); a parent answering in the app just drops it (the stub resolves it as via "app",
  outcome "unknown", after 3 polls).
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import itertools
from typing import Any

FS_WEEKDAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
PLATFORMS = ("Windows", "Xbox", "Mobile")
TOLERANCE = timedelta(minutes=2)
DAY = 1440

BLOCK, ALLOW, NONE = "blockUntil", "allowUntil", "none"
OURS, BONUS_OURS, PARENT = "ours", "bonus_ours", "parent"


class FamilySafetyError(Exception):
    """A call the fake refused. [kind]: "ha" (HomeAssistantError), "validation" (ServiceValidationError) or "raw"."""

    def __init__(self, message: str, kind: str = "ha") -> None:
        super().__init__(message)
        self.kind = kind


def app_platform(app_id: str) -> str | None:
    """As Hearth (and the fork) tell an app's platform from its id; None for a phone app."""
    for prefix, platform in (("x:windowsplt:", "Windows"), ("x:", "Xbox"), ("appx:", "Windows"), ("win32:", "Windows")):
        if app_id.startswith(prefix):
            return platform
    return None


def clock(minutes: int, *, entity: bool = False) -> str:
    """Minutes from midnight as "HH:MM:SS"; midnight at the end of the day is 23:59:00 on a time entity."""
    if minutes >= DAY:
        return "23:59:00" if entity else "00:00:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def span(minutes: int) -> str:
    """An allowance as Microsoft shows it: "HH:MM:SS", a whole day "1.00:00:00"."""
    if minutes >= DAY:
        return "1.00:00:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def slots(start: int, end: int) -> list[bool]:
    """48 half-hour slots, slot 0 = 00:00-00:30."""
    return [start <= i * 30 and i * 30 + 30 <= end for i in range(48)]


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def _parse(value: Any, tz) -> datetime | None:
    if not value:
        return None
    found = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return found if found.tzinfo else found.replace(tzinfo=tz)


def _site(value: str) -> str:
    """A website as Microsoft lists it: https://<domain>/."""
    site = str(value).strip().lower()
    if "://" not in site:
        site = f"https://{site}"
    return site if site.endswith("/") else f"{site}/"


class FamilySafety:
    def __init__(self, data: dict[str, Any], now) -> None:
        """[data]: the household's "family_safety" part (testing/fakes/household/data.py); [now]: a callable giving
        the local now (aware)."""
        self.data = data
        self.now = now
        self.ids = itertools.count(1)
        # Knobs scenarios turn (POST /control/knob). hold_attributes False: upstream's shape, no hold attribute
        self.knobs = {"hold_attributes": True, "request_events": True, "windows_extra_time": True}
        for key in ("holds", "bonuses", "today_only", "resolved", "site_sync", "site_lists"):
            data.setdefault(key, {})

    # Reading

    def child(self, account: Any) -> dict[str, Any]:
        child = self.data["children"].get(str(account))
        if child is None:
            raise FamilySafetyError(f"No Microsoft Family Safety child with account id {account}", "validation")
        return child

    def _tz(self):
        return self.now().tzinfo

    def _today(self) -> tuple[datetime, str]:
        now = self.now()
        return now, FS_WEEKDAYS[now.isoweekday() % 7]

    def _midnight(self) -> datetime:
        now = self.now()
        return now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)

    def _week(self, child: dict[str, Any], platform: str) -> dict[str, Any] | None:
        if platform == "Windows":
            return child["windows_week"]
        if platform == "Xbox":
            return child.get("xbox_week")
        return None

    def _override(self, child: dict[str, Any], platform: str) -> tuple[str, datetime | None]:
        found = child["overrides"].get(platform) or {}
        return found.get("type", NONE), _parse(found.get("until"), self._tz())

    def _set_override(self, child: dict[str, Any], platform: str, kind: str, until: datetime | None) -> None:
        child["overrides"][platform] = {"type": kind, "until": _iso(until) if kind != NONE else None}

    def _key(self, account: str, platform: str) -> str:
        return f"{account}|{platform}"

    def _hold(self, account: str, platform: str) -> dict[str, Any] | None:
        """Our lock_platform hold, while it lasts (its end not passed)."""
        hold = self.data["holds"].get(self._key(account, platform))
        if hold is None:
            return None
        until = _parse(hold.get("until"), self._tz())
        if until is not None and until <= self.now() - TOLERANCE:
            return None
        return hold

    def _tick(self) -> None:
        """What the passing of time does before each reading: a new day's usage, overrides that ran out (our lock
        back after our extra time), today_only changes put back after midnight."""
        now = self.now()
        today = now.date().isoformat()
        for account, child in self.data["children"].items():
            if child.get("usage_date") is None:
                child["usage_date"] = today  # the seed's usage is today's
            elif child["usage_date"] != today:
                child["usage_date"] = today
                child["usage_today"] = {p: 0 for p in child["usage_today"]}
                for app in child["apps"]:
                    app["usage_minutes"] = 0.0
            for platform in PLATFORMS:
                kind, until = self._override(child, platform)
                if kind != NONE and until is not None and until <= now:
                    self._set_override(child, platform, NONE, None)
                key = self._key(account, platform)
                hold = self.data["holds"].get(key)
                bonus_until = _parse((hold or {}).get("bonus_until"), self._tz())
                if hold and bonus_until and bonus_until <= now:
                    hold.pop("bonus_until", None)
                    self.data["bonuses"].pop(key, None)
                    lock_until = _parse(hold.get("until"), self._tz())
                    if self._override(child, platform)[0] == NONE and (lock_until is None or lock_until > now):
                        self._set_override(child, platform, BLOCK, lock_until)
        for key, record in list(self.data["today_only"].items()):
            if record["date"] >= today:
                continue
            child = self.data["children"].get(record["account"])
            week = self._week(child, record["platform"]) if child else None
            if week is not None:
                day = week[record["weekday"]]
                for field, (was, made) in record["fields"].items():
                    if day.get(field) == made:  # a parent's change since is kept
                        day[field] = was
            del self.data["today_only"][key]

    def hold_state(self, account: str, platform: str) -> str | None:
        child = self.child(account)
        if not child.get("locks_known", True):
            return None
        kind, until = self._override(child, platform)
        hold = self._hold(account, platform)
        if kind == BLOCK:
            ours = _parse((hold or {}).get("until"), self._tz())
            if hold and hold.get("confirmed", True) and (until is None or ours is None or abs(until - ours) <= TOLERANCE):
                return OURS
            return PARENT
        if kind == ALLOW:
            bonus = self.data["bonuses"].get(self._key(account, platform))
            bonus_until = _parse((bonus or {}).get("until"), self._tz())
            if bonus_until is not None and until is not None and abs(until - bonus_until) <= TOLERANCE:
                return BONUS_OURS
            return PARENT
        return PARENT if hold else NONE

    def _platform_view(self, account: str, child: dict[str, Any], platform: str) -> dict[str, Any]:
        now, weekday = self._today()
        tz = self._tz()
        week = self._week(child, platform)
        day = week[weekday] if week else None
        minute = now.hour * 60 + now.minute
        to_midnight = int((self._midnight() - now).total_seconds() // 60)
        allowance = day["limit"] if day else None
        used = int(child["usage_today"].get(platform, 0))
        start, end = (day["start"], day["end"]) if day else (0, DAY)
        in_hours = start <= minute < end
        kind, until = self._override(child, platform)
        known = child.get("locks_known", True)
        hold = self._hold(account, platform)
        shown_until = until
        if kind == BLOCK and until is None and hold and hold.get("until"):
            shown_until = _parse(hold["until"], tz)  # the fork remembers the end it wrote
        if not known:
            reason, allowed, left = "unknown", None, None
        elif kind == BLOCK:
            reason, allowed, left = "locked", False, 0
        elif kind == ALLOW:
            reason, allowed = "extra_time", True
            left = min(int((until - now).total_seconds() // 60) if until else to_midnight, to_midnight)
        elif not child.get("limits_enabled", True) or day is None:
            reason, allowed, left = "no_limits", True, to_midnight
        elif not in_hours:
            reason, allowed, left = "outside_allowed_hours", False, 0
        elif allowance is not None and allowance < DAY and used >= allowance:
            reason, allowed, left = "allowance_used", False, 0
        else:
            reason, allowed = "within_limits", True
            left = min(end - minute, (allowance - used) if allowance is not None and allowance < DAY else DAY)
        return {
            "platform": platform,
            "schedule": day is not None,
            "allowed_now": allowed,
            "reason": reason,
            "remaining_minutes": left,
            "allowance_minutes": allowance,
            "used_minutes": used,
            "limits_enabled": child.get("limits_enabled", True),
            "in_allowed_hours": in_hours,
            "allowed_ranges": [{"begin": clock(start), "end": clock(end)}] if day else [],
            "blocked": (kind == BLOCK) if known else None,
            "hold": self.hold_state(account, platform) if known else None,
            "override": (kind if kind in (BLOCK, ALLOW) else NONE) if known else None,
            "override_until": shown_until.astimezone(tz).isoformat() if known and shown_until else None,
            "allow_until": until.astimezone(tz).isoformat() if known and kind == ALLOW and until else None,
            "extra_time_until": until.astimezone(tz).isoformat() if known and kind == ALLOW and until else None,
        }

    def _week_view(self, week: dict[str, Any] | None) -> dict[str, Any] | None:
        if week is None:
            return None
        return {
            name: {"limit": d["limit"], "start": clock(d["start"], entity=True), "end": clock(d["end"], entity=True),
                   "allowance": span(d["limit"]), "slots": slots(d["start"], d["end"]),
                   "ranges": [{"begin": clock(d["start"])[:5], "end": clock(d["end"])[:5] if d["end"] < DAY else "24:00"}]}
            for name, d in week.items()
        }

    def _today_only_view(self, account: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for record in self.data["today_only"].values():
            if record["account"] != account:
                continue
            fields = record["fields"]
            date = datetime.fromisoformat(record["date"]).date()
            restores = datetime.combine(date + timedelta(days=1), datetime.min.time(), self._tz())
            row: dict[str, Any] = {"date": record["date"], "restores_at": restores.isoformat()}
            if "limit" in fields:
                row["limit_minutes"] = fields["limit"][1]
                row["restore_limit_minutes"] = fields["limit"][0]
            if "start" in fields or "end" in fields:
                day = self._week(self.child(account), record["platform"])[record["weekday"]]
                was_start = fields.get("start", (day["start"],))[0]
                was_end = fields.get("end", (day["end"],))[0]
                row["allowed_hours"] = [{"start": clock(day["start"])[:5], "end": clock(day["end"])[:5]}]
                row["restore_allowed_hours"] = [{"start": clock(was_start)[:5], "end": clock(was_end)[:5]}]
            out[record["platform"]] = row
        return out

    def snapshot(self) -> dict[str, Any]:
        """Everything the stub shows, per child (what the fork's coordinator computes from Microsoft's answers)."""
        self._tick()
        children = {}
        for account, child in self.data["children"].items():
            apps = []
            for app in child["apps"]:
                row = {
                    "app_id": app["app_id"],
                    "app_name": app["app_name"],
                    "blocked": bool(app.get("blocked")),
                    "usage_minutes": float(app.get("usage_minutes", 0.0)),
                    "limit_minutes": app.get("limit_minutes"),
                    "icon": None,
                }
                if app.get("limit_enabled") is not None:
                    row["limit_enabled"] = app["limit_enabled"]
                apps.append(row)
            used = sorted((a for a in child["apps"] if a.get("usage_minutes")), key=lambda a: -a["usage_minutes"])
            usage_apps = [
                {"package": a["app_id"], "name": a["app_name"], "minutes": float(a["usage_minutes"]),
                 "platform": app_platform(a["app_id"]) or "Mobile"}
                for a in used
            ]
            blocked = {a["app_id"]: bool(a.get("blocked")) for a in child["apps"]}
            platforms = {p: self._platform_view(account, child, p) for p in child["platforms"]}
            children[account] = {
                "account_id": account,
                "first_name": child["first_name"],
                "surname": child["surname"],
                "platforms": list(child["platforms"]),
                "xbox_features": "Xbox" in child["platforms"],
                "xbox_linked": child.get("xbox_linked", True),
                "locks_known": child.get("locks_known", True),
                "screen_time": {
                    "minutes": int(sum(child["usage_today"].values())),
                    "xbox_minutes": child["usage_today"].get("Xbox"),
                    "apps": usage_apps,
                },
                "applications": apps,
                "paused_apps": [
                    {"app_id": app_id, "app_name": rec["app_name"],
                     "paused": OURS if blocked.get(app_id) else PARENT}
                    for app_id, rec in sorted(child["paused"].items())
                ],
                "requests": deepcopy(child["requests"]),
                "limits_enabled": child.get("limits_enabled", True),
                "has_saved_policy": child.get("saved_policy") is not None,
                "account_locked": all(d["limit"] == 0 for d in child["windows_week"].values()),
                "week": {"Windows": self._week_view(child["windows_week"]),
                         "Xbox": self._week_view(child.get("xbox_week"))},
                "today_only": self._today_only_view(account),
                "platform_state": platforms,
                "sites": {"blocked": list(child["sites"]["blocked"]), "allowed": list(child["sites"]["allowed"])},
            }
        return {
            "children": children,
            "connection": dict(self.data.get("connection") or {"state": "connected", "reauth_required": False}),
            "resolved": deepcopy(self.data["resolved"]),
            "site_sync": deepcopy(self.data["site_sync"]),
            "knobs": dict(self.knobs),
        }

    # Service calls (from the stub, as the integration makes them)

    def call(self, service: str, body: dict[str, Any]) -> Any:
        handler = getattr(self, f"_svc_{service}", None)
        if handler is None:
            raise FamilySafetyError(f"Family Safety stub has no service {service}", "validation")
        if service in self.data.get("fail_services", {}):
            message, kind = self.data["fail_services"].pop(service)
            raise FamilySafetyError(message, kind)
        self._tick()
        return handler(body)

    def _platform(self, body: dict[str, Any], default: str | None = None) -> str:
        value = body.get("platform", default)
        for platform in PLATFORMS:
            if str(value).lower() == platform.lower():
                return platform
        raise FamilySafetyError(f"Unknown platform {value}", "validation")

    def _until(self, body: dict[str, Any], *, max_hours: int, what: str) -> datetime:
        until = _parse(body["until"], self._tz())
        now = self.now()
        if until <= now:
            raise FamilySafetyError(f"until ({body['until']}) is not in the future.", "validation")
        if until - now > timedelta(hours=max_hours):
            raise FamilySafetyError(what, "validation")
        return until

    def _need_xbox(self, child: dict[str, Any], action: str) -> None:
        if not child.get("xbox_linked", True):
            raise FamilySafetyError(
                f"Cannot {action} the Xbox: the Xbox Family Settings sign-in is not linked; link it in the "
                "integration's options."
            )

    def _svc_lock_platform(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body)
        if body.get("until") and body.get("duration_hours"):
            raise FamilySafetyError("Give either duration_hours or until, not both.", "validation")
        if body.get("until"):
            until = self._until(body, max_hours=168, what=f"until ({body['until']}) is more than 168 hours away.")
        else:
            until = self.now() + timedelta(hours=int(body.get("duration_hours") or 24))
        if platform not in child["platforms"]:
            raise FamilySafetyError(
                f"Microsoft lists no {platform} device limits for this child, so there is nothing to lock."
            )
        if platform == "Xbox":
            self._need_xbox(child, "lock")
        kind, current = self._override(child, platform)
        prior = {"type": kind, "valid_until": _iso(current)}
        key = self._key(account, platform)
        state = self.hold_state(account, platform)
        if kind == BLOCK and state != OURS and (current is None or current >= until - TOLERANCE):
            return {"prior": prior, "applied": "parent_lock_kept", "current": prior}
        existing = self.data["holds"].get(key)
        if existing and state in (OURS, BONUS_OURS):
            prior = existing["prior"]  # locking again keeps what was there before our first lock
        self._set_override(child, platform, BLOCK, until)
        self.data["holds"][key] = {"prior": prior, "until": _iso(until), "confirmed": True}
        self.data["bonuses"].pop(key, None)
        return {"prior": prior, "applied": {"type": BLOCK, "valid_until": _iso(until).replace("+00:00", "Z")}}

    def _svc_unlock_platform(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body)
        key = self._key(account, platform)
        kind, current = self._override(child, platform)
        prior = {"type": kind, "valid_until": _iso(current)}
        state = self.hold_state(account, platform)
        raw_hold = self.data["holds"].get(key)
        hold = self._hold(account, platform)
        if raw_hold is not None and hold is None:
            del self.data["holds"][key]
            return {"prior": prior, "applied": "hold_expired"}
        if hold is None:
            if kind == BLOCK:
                return {"prior": prior, "applied": "left_parent_override", "current": prior}
            return {"prior": prior, "applied": "not_locked"}
        del self.data["holds"][key]
        if state == BONUS_OURS:
            return {"prior": prior, "applied": "bonus_kept"}
        if state == PARENT:
            if kind == NONE:
                return {"prior": prior, "applied": "not_locked"}
            return {"prior": prior, "applied": "left_parent_override", "current": prior}
        saved = hold.get("prior") or {}
        saved_until = _parse(saved.get("valid_until"), self._tz())
        if saved.get("type") == BLOCK and (saved_until is None or saved_until > self.now()):
            self._set_override(child, platform, BLOCK, saved_until)
            return {"prior": prior, "applied": {"type": BLOCK, "valid_until": saved.get("valid_until")}}
        self._set_override(child, platform, NONE, None)
        answer: dict[str, Any] = {"prior": prior, "applied": {"type": NONE}}
        if saved.get("type") == ALLOW:
            answer["applied"]["not_restored"] = saved
        return answer

    def _svc_add_time_bonus(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body, "Xbox")
        if (body.get("minutes") is None) == (body.get("until") is None):
            raise FamilySafetyError("Give either minutes or until.", "validation")
        if body.get("until"):
            until = self._until(body, max_hours=24, what="Extra time can be given for 24 hours at most.")
        else:
            until = self.now() + timedelta(minutes=int(body["minutes"]))
        if platform == "Xbox":
            if "Xbox" not in child["platforms"] or not child.get("xbox_linked", True):
                raise FamilySafetyError(
                    "Xbox extra time needs Xbox among the monitored platforms and the Xbox Family Settings sign-in "
                    "linked in the integration's options."
                )
        elif platform == "Windows" and not self.knobs["windows_extra_time"]:
            raise FamilySafetyError("This Family Safety gives extra time on the Xbox only.", "validation")
        key = self._key(account, platform)
        kind, current = self._override(child, platform)
        state = self.hold_state(account, platform)
        replaced = hold_kept = False
        if kind == BLOCK:
            ends = current.astimezone(self._tz()).isoformat() if current else "no end"
            if state != OURS or not body.get("replace_lock"):
                raise FamilySafetyError(
                    f"The {platform} is locked (until {ends}); extra time would lift that lock. Pass replace_lock: "
                    "true to replace it."
                )
            replaced = hold_kept = True
            self.data["holds"][key]["bonus_until"] = _iso(until)
        elif state == BONUS_OURS and self.data["holds"].get(key):
            hold_kept = True
            self.data["holds"][key]["bonus_until"] = _iso(until)
        self._set_override(child, platform, ALLOW, until)
        self.data["bonuses"][key] = {"until": _iso(until)}
        local = until.astimezone(self._tz()).replace(microsecond=0).isoformat()
        return {"added": True, "until": local, "replaced_lock": replaced, "applied_until": local,
                "hold_kept": hold_kept}

    def _svc_cancel_time_bonus(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body, "Xbox")
        key = self._key(account, platform)
        kind, current = self._override(child, platform)
        if kind == BLOCK:
            raise FamilySafetyError(f"The {platform} is locked, so nothing was cancelled: a lock is never lifted here.")
        if kind != ALLOW:
            return {"cancelled": False, "reason": "no_extra_time"}
        self.data["bonuses"].pop(key, None)
        hold = self._hold(account, platform)
        if hold and hold.pop("bonus_until", None):
            lock_until = _parse(hold.get("until"), self._tz())
            self._set_override(child, platform, BLOCK, lock_until)
            return {"cancelled": True, "lock_in_force": True, "lock_restored": True, "lock_until": hold.get("until")}
        self._set_override(child, platform, NONE, None)
        return {"cancelled": True, "lock_in_force": False}

    # Apps

    def _app(self, child: dict[str, Any], app_id: str) -> dict[str, Any] | None:
        return next((a for a in child["apps"] if a["app_id"] == app_id), None)

    def _svc_pause_app(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        apps = body.get("apps") or []
        apps = [apps] if isinstance(apps, str) else list(apps)
        paused, skipped, failed = [], {}, {}
        for app_id in apps:
            if app_platform(app_id) is None:
                skipped[app_id] = "not a Windows or Xbox app"
                continue
            app = self._app(child, app_id)
            if app is None:
                skipped[app_id] = "unknown app"
                continue
            if app.get("blocked"):
                skipped[app_id] = "already blocked"
                continue
            if app_id in self.data.get("fail_apps", []):
                failed[app_id] = "Microsoft rejected the change"
                continue
            child["paused"][app_id] = {
                "app_name": app["app_name"],
                "prior": {"blocked": False, "limit_minutes": app.get("limit_minutes"),
                          "limit_enabled": app.get("limit_enabled")},
            }
            app["blocked"] = True
            paused.append(app_id)
        if failed and not paused:
            raise FamilySafetyError("pause_app failed: " + "; ".join(f"{a}: {w}" for a, w in failed.items()))
        return {"account_id": account, "paused": paused, "changed_by_parent": [], "skipped": skipped,
                "failed": failed}

    def _svc_resume_app(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        apps = body.get("apps") or sorted(child["paused"])
        apps = [apps] if isinstance(apps, str) else list(apps)
        resumed, released, skipped, failed = [], [], {}, {}
        for app_id in apps:
            record = child["paused"].get(app_id)
            if record is None:
                skipped[app_id] = "not paused"
                continue
            app = self._app(child, app_id)
            if app_id in self.data.get("fail_apps", []):
                failed[app_id] = "Microsoft rejected the change"
                continue
            del child["paused"][app_id]
            if app is None or not app.get("blocked"):
                released.append(app_id)  # unblocked by someone since
                continue
            prior = record["prior"]
            app["blocked"] = bool(prior.get("blocked"))
            app["limit_minutes"] = prior.get("limit_minutes")
            app["limit_enabled"] = prior.get("limit_enabled")
            resumed.append(app_id)
        if failed and not (resumed or released):
            raise FamilySafetyError("resume_app failed: " + "; ".join(f"{a}: {w}" for a, w in failed.items()))
        return {"account_id": account, "resumed": resumed, "released": released, "changed_by_parent": [],
                "skipped": skipped, "failed": failed}

    def _known_app(self, account: str, child: dict[str, Any], app_id: str) -> dict[str, Any]:
        app = self._app(child, app_id)
        if app is None:
            raise FamilySafetyError(f"Application {app_id} not found for account {account}")
        return app

    def _svc_block_app(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        child = self.child(account)
        app = self._known_app(account, child, body["app_id"])
        if body["app_id"] in self.data.get("fail_apps", []):
            raise FamilySafetyError(f"Microsoft rejected blocking {body['app_id']}: the change was refused")
        app["blocked"] = True  # an existing limit is kept (blockState BlockedAlways)

    def _svc_unblock_app(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        child = self.child(account)
        app = self._known_app(account, child, body["app_id"])
        if body["app_id"] in child["paused"]:
            self._svc_resume_app({"account_id": account, "apps": [body["app_id"]]})
            return
        app["blocked"] = False

    def _svc_remove_app_time_limit(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        app = self._known_app(account, self.child(account), body["app_id"])
        app["limit_minutes"] = None
        app["limit_enabled"] = False

    def _svc_set_app_time_limit(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        app = self._known_app(account, self.child(account), body["app_id"])
        app["limit_minutes"] = int(body.get("hours", 0)) * 60 + int(body.get("minutes", 0))
        app["limit_enabled"] = True

    # Schedules

    def _day_of(self, body: dict[str, Any], service: str) -> tuple[str, bool]:
        _now, today = self._today()
        today_index = FS_WEEKDAYS.index(today)
        if body.get("today_only"):
            day = body.get("day_of_week")
            if day is not None and int(day) != today_index:
                raise FamilySafetyError(
                    f"today_only changes today (day_of_week {today_index}), not day {day}; leave day_of_week out or "
                    "pass today's."
                )
            return today, True
        if body.get("day_of_week") is None:
            raise FamilySafetyError(
                f"Microsoft Family Safety {service} failed: day_of_week is required unless today_only is set"
            )
        return FS_WEEKDAYS[int(body["day_of_week"])], False

    def _schedule_week(self, account: str, child: dict[str, Any], platform: str) -> dict[str, Any]:
        if platform == "Xbox":
            self._need_xbox(child, "change")
            if child.get("xbox_week") is None:
                raise FamilySafetyError("The child's Xbox schedule is off; turn it on in the Family Safety app first.")
        return self._week(child, platform)

    def _write_day(self, account: str, child: dict[str, Any], platform: str, weekday: str, today_only: bool,
                   values: dict[str, int]) -> None:
        week = self._schedule_week(account, child, platform)
        day = week[weekday]
        if today_only:
            date = self.now().date().isoformat()
            record = self.data["today_only"].setdefault(
                f"{account}|{platform}|{date}",
                {"account": account, "platform": platform, "weekday": weekday, "date": date, "fields": {}},
            )
            for field, value in values.items():
                was = record["fields"].get(field, (day[field],))[0]
                record["fields"][field] = (was, value)
        day.update(values)
        saved = child.get("saved_policy")
        if platform == "Windows" and saved is not None and not today_only:
            saved.setdefault(weekday, dict(day)).update(values)

    def _svc_set_screentime_limit(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body, "Windows")
        minutes = int(body["hours"]) * 60 + int(body.get("minutes", 0))
        if minutes > DAY:
            raise FamilySafetyError(
                "Microsoft Family Safety set_screentime_limit failed: allowance must be between 0 and 24 hours"
            )
        weekday, today_only = self._day_of(body, "set_screentime_limit")
        self._write_day(account, child, platform, weekday, today_only, {"limit": minutes})

    def _svc_set_screentime_intervals(self, body: dict[str, Any]) -> None:
        account = str(body["account_id"])
        child = self.child(account)
        platform = self._platform(body, "Windows")
        start = int(body["start_hour"]) * 60 + int(body.get("start_minute", 0))
        end = int(body["end_hour"]) * 60 + int(body.get("end_minute", 0))
        if not 0 <= start < end <= DAY:
            raise FamilySafetyError("screen-time interval end must be later than start", "validation")
        if platform == "Xbox" and (start % 30 or end % 30):
            raise FamilySafetyError("Xbox allowed hours start and end on the hour or half hour", "validation")
        weekday, today_only = self._day_of(body, "set_screentime_intervals")
        self._write_day(account, child, platform, weekday, today_only, {"start": start, "end": end})

    def _svc_account_lock(self, body: dict[str, Any]) -> None:
        """The Account Lock switch: on saves the Windows week and sets every day to 0; off puts it back."""
        child = self.child(str(body["account_id"]))
        if body["on"]:
            if child.get("saved_policy") is None:
                child["saved_policy"] = deepcopy(child["windows_week"])
            for day in child["windows_week"].values():
                day["limit"] = 0
        elif child.get("saved_policy") is not None:
            child["windows_week"] = child.pop("saved_policy")
            child["saved_policy"] = None

    def _svc_limits_switch(self, body: dict[str, Any]) -> None:
        """The Screen Time Limits switch: off keeps a restore point and stops enforcing limits."""
        child = self.child(str(body["account_id"]))
        child["limits_enabled"] = bool(body["on"])
        if body["on"]:
            if child.get("saved_policy") is not None:
                child["windows_week"] = child["saved_policy"]
            child["saved_policy"] = None
        elif child.get("saved_policy") is None:
            child["saved_policy"] = deepcopy(child["windows_week"])

    # Requests

    def _request(self, request_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        for child in self.data["children"].values():
            for request in child["requests"]:
                if request["id"] == request_id:
                    return child, request
        raise FamilySafetyError(
            f"Request {request_id} is no longer pending: it was probably already approved or denied from the Family "
            "Safety app, or it expired. The pending requests have been refreshed."
        )

    def _svc_approve_request(self, body: dict[str, Any]) -> None:
        child, request = self._request(str(body["request_id"]))
        minutes = int(body.get("extension_minutes", 60))
        platform = request.get("platform") or "Windows"
        self._set_override(child, platform, ALLOW, self.now() + timedelta(minutes=minutes))
        child["requests"].remove(request)
        self.data["resolved"][request["id"]] = {"outcome": "approved", "minutes": minutes, "via": "service"}

    def _svc_deny_request(self, body: dict[str, Any]) -> None:
        child, request = self._request(str(body["request_id"]))
        child["requests"].remove(request)
        self.data["resolved"][request["id"]] = {"outcome": "denied", "minutes": None, "via": "service"}

    # Websites

    def _svc_get_sites(self, body: dict[str, Any]) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        records = self.data["site_sync"].get(account, {})
        return {
            "account_id": account,
            "blocked": list(child["sites"]["blocked"]),
            "allowed": list(child["sites"]["allowed"]),
            "filter_enabled": child["sites"].get("filter_enabled", True),
            "from_list": sorted({d for domains in records.values() for d in domains}),
            "from_list_by_url": deepcopy(records),
        }

    def _sites(self, service: str, body: dict[str, Any], write) -> dict[str, Any]:
        account = str(body["account_id"])
        child = self.child(account)
        sites = body.get("website")
        sites = [sites] if isinstance(sites, str) else list(sites or [])
        if not sites:
            raise FamilySafetyError(f"{service}: give at least one website.", "validation")
        done, failed = [], []
        for site in sites:
            if site in self.data.get("fail_sites", []) or _site(site) in self.data.get("fail_sites", []):
                failed.append((site, "Microsoft refused the change"))
                continue
            write(child["sites"], _site(site))
            done.append(site)
        if failed:
            raise FamilySafetyError(
                f"{service}: {len(failed)} of {len(sites)} site(s) failed. Done: {', '.join(done) or 'none'}. "
                f"Failed: {'; '.join(f'{s} ({e})' for s, e in failed)}"
            )
        return {"done": done, "failed": []}

    def _svc_block_website(self, body: dict[str, Any]) -> dict[str, Any]:
        def write(lists: dict[str, Any], site: str) -> None:
            if site in lists["allowed"]:
                lists["allowed"].remove(site)
            if site not in lists["blocked"]:
                lists["blocked"].append(site)

        return self._sites("block_website", body, write)

    def _svc_allow_website(self, body: dict[str, Any]) -> dict[str, Any]:
        def write(lists: dict[str, Any], site: str) -> None:
            if site in lists["blocked"]:
                lists["blocked"].remove(site)
            if site not in lists["allowed"]:
                lists["allowed"].append(site)

        return self._sites("allow_website", body, write)

    def _svc_remove_website(self, body: dict[str, Any]) -> dict[str, Any]:
        def write(lists: dict[str, Any], site: str) -> None:
            for kind in ("blocked", "allowed"):
                if site in lists[kind]:
                    lists[kind].remove(site)

        return self._sites("remove_website", body, write)

    def _svc_sync_site_list(self, body: dict[str, Any]) -> dict[str, Any]:
        """Blocks a list's domains (the lab's lists are set with parent("site_list")); records what it added, which
        the stub keeps in the fork's Store for Hearth to read."""
        account = str(body["account_id"])
        child = self.child(account)
        url = str(body["url"])
        records = self.data["site_sync"].setdefault(account, {})
        if body.get("stop"):
            mine = records.pop(url, [])
            for domain in mine:
                if _site(domain) in child["sites"]["blocked"]:
                    child["sites"]["blocked"].remove(_site(domain))
            return {"account_id": account, "url": url, "domains": 0, "added": {"count": 0, "examples": []},
                    "removed": len(mine), "kept": 0, "skipped_allowed": 0, "failed": {"count": 0, "examples": []},
                    "ignored": 0}
        listed = self.data["site_lists"].get(url)
        if listed is None:
            raise FamilySafetyError(f"Could not download the website list {url}: not found")
        domains = list(listed)[: int(body.get("max_domains", 2000))]
        mine = set(records.get(url, []))
        added, kept, skipped = [], [], []
        for domain in domains:
            site = _site(domain)
            if site in child["sites"]["allowed"]:
                skipped.append(domain)
            elif site in child["sites"]["blocked"]:
                kept.append(domain)
            else:
                child["sites"]["blocked"].append(site)
                added.append(domain)
        removed = [d for d in sorted(mine - set(domains)) if _site(d) in child["sites"]["blocked"]]
        for domain in removed:
            child["sites"]["blocked"].remove(_site(domain))
        records[url] = sorted((mine & set(domains)) | set(added))
        return {"account_id": account, "url": url, "domains": len(domains),
                "added": {"count": len(added), "examples": added[:5]}, "removed": len(removed), "kept": len(kept),
                "skipped_allowed": len(skipped), "failed": {"count": 0, "examples": []}, "ignored": 0}

    # The parent in the Family Safety app, and the PC or console (POST /control/microsoft_family_safety/<action>)

    def parent(self, action: str, body: dict[str, Any]) -> Any:
        self._tick()
        if action == "connection":
            self.data["connection"] = {"state": body.get("state", "connected"),
                                       "reauth_required": bool(body.get("reauth_required"))}
            return {"ok": True}
        if action == "site_list":
            self.data["site_lists"][body["url"]] = list(body["domains"])
            return {"ok": True}
        if action == "fail_next":
            self.data.setdefault("fail_services", {})[body["service"]] = (body.get("error", "Microsoft failed"),
                                                                          body.get("kind", "ha"))
            return {"ok": True}
        if action == "answer":
            # The parent answers in the app: it just leaves the list (no outcome recorded here)
            found, request = self._request(str(body["request_id"]))
            if body.get("approve"):
                self._set_override(found, request.get("platform") or "Windows", ALLOW,
                                   self.now() + timedelta(minutes=int(body.get("minutes", 60))))
            found["requests"].remove(request)
            return {"ok": True}
        account = str(body["account_id"])
        child = self.child(account)
        now = self.now()
        if action == "lock":
            until = _parse(body.get("until"), self._tz()) or now + timedelta(hours=int(body.get("hours", 24)))
            self._set_override(child, self._platform(body), BLOCK, until)
            self.data["bonuses"].pop(self._key(account, self._platform(body)), None)
        elif action == "extra_time":
            until = _parse(body.get("until"), self._tz()) or now + timedelta(minutes=int(body.get("minutes", 30)))
            self._set_override(child, self._platform(body), ALLOW, until)
        elif action == "unlock":
            self._set_override(child, self._platform(body), NONE, None)
        elif action == "restart":
            # The fork restarted: Microsoft shows a Windows or Mobile lock with no end
            for platform in ("Windows", "Mobile"):
                if self._override(child, platform)[0] == BLOCK:
                    child["overrides"][platform]["until"] = None
        elif action == "locks_known":
            child["locks_known"] = bool(body["known"])
        elif action == "usage":
            platform = self._platform(body)
            child["usage_today"][platform] = child["usage_today"].get(platform, 0) + int(body["minutes"])
            if body.get("app_id"):
                app = self._app(child, body["app_id"])
                if app is not None:
                    app["usage_minutes"] = float(app.get("usage_minutes", 0.0)) + float(body["minutes"])
        elif action == "app":
            app = self._app(child, body["app_id"])
            if app is None:
                app = {"app_id": body["app_id"], "app_name": body.get("app_name", body["app_id"]), "blocked": False,
                       "usage_minutes": 0.0, "limit_minutes": None, "limit_enabled": None}
                child["apps"].append(app)
            for field in ("app_name", "blocked", "usage_minutes", "limit_minutes", "limit_enabled"):
                if field in body:
                    app[field] = body[field]
        elif action == "unblock_app":
            app = self._known_app(account, child, body["app_id"])
            app["blocked"] = False
        elif action == "request":
            request = {
                "id": body.get("request_id") or f"req-{next(self.ids)}",
                "puid": account,
                "type": body.get("type", "ScreenTime"),
                "platform": self._platform(body, "Xbox"),
                "requestedTime": int(body.get("requested_time", 3600000)),
            }
            if body.get("app_id"):
                request["appId"] = body["app_id"]
            if body.get("app_name"):
                request["displayName"] = body["app_name"]
            child["requests"].append(request)
            return {"ok": True, "request_id": request["id"]}
        elif action == "day":
            week = self._week(child, self._platform(body, "Windows"))
            if week is None:
                raise FamilySafetyError("no such schedule", "validation")
            day = week[body["weekday"]]
            for field in ("limit", "start", "end"):
                if field in body:
                    day[field] = int(body[field])
        elif action == "xbox_schedule":
            if body.get("on"):
                if child.get("xbox_week") is None:
                    child["xbox_week"] = deepcopy(child["windows_week"])
            else:
                child["xbox_week"] = None
        else:
            raise FamilySafetyError(f"unknown parent action {action}", "validation")
        return {"ok": True}
