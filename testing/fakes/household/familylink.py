"""Family Link in the fake household: supervised kids, their devices and apps, usage, daily limits, School time,
bedtime, bonuses and pauses, with Google's quirks as Hearth meets them through the familylink integration
(docs/testing.md, "Family Link stub"). The stub integration (testing/stubs/familylink) reads `snapshot()` and sends
service calls to `call()`; tests act as the parent in the app or as the device through `parent()`.

What it keeps faithful (each one is something Hearth works around):
- One saved setting per kid and app: a pause (limit 1), a limit, a block, Always allowed and "no limit" overwrite each
  other; a limit written to a blocked app lifts the block.
- School time on (the switch, or enable) flips the weekly policy and opens today now -> 23:59; off flips it and closes
  now -> 23:59; set_school_time scope today drops today's School time overrides and opens that window (on, even when
  the switch was off). Overrides append; the latest posted today wins.
- Bedtime on uses today's weekly hours; a bedtime under way isn't ended by moving its start.
- set_daily_limit with a day writes that weekday's weekly row too; with the Daily limit switch on and today, each
  device with time limits gets an override; overrides outlive the day until the switch goes off; a device Google
  lists no time data for (a TV, a newly supervised phone) doesn't take one, and the call fails naming it.
- A bonus replaces the day's time left rather than adding to it; only the newest is reported; Android bonuses succeed
  even when they never show.
- pause_app saves the setting to come back to before writing 1; resume_app keeps a parent's change.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, time, timedelta
import itertools
from typing import Any

CAPS_PHONE = [
    "capabilityOnDemandLockDevice",
    "capabilityRing",
    "capabilityUnlockFor",
    "capabilityTimeLimitUnlockUntilLockDeadline",
    "capabilityBedtime",
    "capabilitySchoolTimeMode",
    "capabilityLockWithDeadline",
    "capabilityAppActivity",
    "capabilityBatteryReporting",
]
CAPS_TV = ["capabilityAppActivity"]
TIME_LIMIT_CAPS = ("capabilityBedtime", "capabilityLockWithDeadline")
BONUS_CAPS = ("capabilityUnlockFor", "capabilityTimeLimitUnlockUntilLockDeadline")

# An app's one setting
NONE, BLOCKED, ALWAYS = "none", "blocked", "always_allowed"
END_OF_DAY = time(23, 59)


class FamilyLinkError(Exception):
    """A call Family Link refused. [kind]: "ha" (HomeAssistantError), "validation" (ServiceValidationError) or "raw"
    (a plain exception, as the real client lets some out)."""

    def __init__(self, message: str, kind: str = "ha") -> None:
        super().__init__(message)
        self.kind = kind


def hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def parse_hm(value: str) -> time:
    parts = str(value).split(":")
    return time(int(parts[0]), int(parts[1]))


def app_setting_value(setting: Any) -> int | None:
    """As the integration reports a setting: None blocked, -2 Always allowed, minutes for a limit, -1 none."""
    if setting == BLOCKED:
        return None
    if setting == ALWAYS:
        return -2
    if isinstance(setting, dict) and setting.get("enabled", True):
        return int(setting["limit"])
    return -1


def setting_from_value(value: int | None) -> Any:
    if value is None:
        return BLOCKED
    if value == -2:
        return ALWAYS
    if value < 0:
        return NONE
    return {"limit": int(value), "enabled": True}


class FamilyLink:
    def __init__(self, data: dict[str, Any], now) -> None:
        """[data]: the household's "familylink" part (testing/fakes/household/data.py); [now]: a callable giving the
        local now (aware), the same clock Home Assistant's day runs on."""
        self.data = data
        self.now = now
        self.ids = itertools.count(1)
        # Knobs scenarios turn (POST /control/knob)
        self.knobs = {"block_replaces_limit": True, "android_bonus_ok_unseen": True}

    # Reading

    def child(self, child_id: str) -> dict[str, Any]:
        child = self.data["children"].get(str(child_id))
        if child is None:
            raise FamilyLinkError(f"No supervised child {child_id}", "validation")
        return child

    def _today(self) -> tuple[datetime, int]:
        now = self.now()
        return now, now.isoweekday()

    def _midnight_ms(self) -> int:
        now = self.now()
        return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)

    def _post_override(self, child: dict[str, Any], **override: Any) -> dict[str, Any]:
        override = {"uuid": f"ov{next(self.ids)}", "created_ms": int(self.now().timestamp() * 1000), **override}
        child["overrides"].append(override)
        return override

    def _todays(self, child: dict[str, Any], kind: str) -> list[dict[str, Any]]:
        since = self._midnight_ms()
        return [o for o in child["overrides"] if o["kind"] == kind and o["created_ms"] >= since]

    def _school_today(self, child: dict[str, Any]) -> tuple[bool, tuple[time, time] | None]:
        """Whether School time is on today, and its window."""
        _now, iso = self._today()
        todays = self._todays(child, "school")
        slot = child["school_slots"].get(str(iso))
        weekly = (parse_hm(slot["start"]), parse_hm(slot["end"])) if slot and slot.get("enabled", True) else None
        if todays:
            latest = todays[-1]
            if latest["action"] == 1:
                return False, None
            return True, (parse_hm(latest["start"]), parse_hm(latest["end"]))
        if child["policies"]["school_time_weekly"] and weekly:
            return True, weekly
        return False, None

    def _bedtime_tonight(self, child: dict[str, Any]) -> tuple[bool, tuple[time, time] | None]:
        _now, iso = self._today()
        todays = self._todays(child, "bedtime")
        slot = child["bedtime_slots"].get(str(iso))
        weekly = (parse_hm(slot["start"]), parse_hm(slot["end"])) if slot and slot.get("enabled", True) else None
        if todays:
            latest = todays[-1]
            if latest["action"] == 1:
                return False, None
            return True, (parse_hm(latest["start"]), parse_hm(latest["end"]))
        if child["policies"]["bedtime_weekly"] and weekly:
            return True, weekly
        return False, None

    def _in_bedtime(self, child: dict[str, Any], device: dict[str, Any]) -> tuple[bool, datetime | None, datetime | None]:
        """Whether the device is in bedtime now, and tonight's start and end. A bedtime under way stays under way when
        its start is moved later (kept on the device as `bedtime_since`)."""
        now, _iso = self._today()
        on, window = self._bedtime_tonight(child)
        if not on or window is None:
            device.pop("bedtime_since", None)
            return False, None, None
        start = now.replace(hour=window[0].hour, minute=window[0].minute, second=0, microsecond=0)
        end = now.replace(hour=window[1].hour, minute=window[1].minute, second=0, microsecond=0)
        if end <= start:
            end += timedelta(days=1)
        # The morning part of last night's bedtime
        early_end = end - timedelta(days=1)
        active = now >= start or now < early_end
        since = device.get("bedtime_since")
        if active:
            device.setdefault("bedtime_since", now.isoformat())
        elif since and now < end and datetime.fromisoformat(since).date() == now.date():
            # Moving the start of a bedtime already under way doesn't end it
            active = True
        else:
            device.pop("bedtime_since", None)
        return active, start, end

    def _quota(self, child: dict[str, Any], device_id: str) -> tuple[int | None, bool]:
        """Today's daily limit on the device and whether it's an override."""
        _now, iso = self._today()
        quotas = [o for o in child["overrides"] if o["kind"] == "quota"]
        mine = [o for o in quotas if o["device_id"] == device_id]
        if mine and mine[-1]["day"] == iso:
            return int(mine[-1]["minutes"]), True
        row = child["daily_limit_rows"].get(str(iso))
        return (int(row["minutes"]) if row else None), False

    def _week(self, child: dict[str, Any]) -> dict[str, dict[str, Any]]:
        _now, today = self._today()
        quotas = [o for o in child["overrides"] if o["kind"] == "quota"]
        latest_any = quotas[-1] if quotas else None
        out = {}
        for iso in range(1, 8):
            row = child["daily_limit_rows"].get(str(iso))
            weekly = int(row["minutes"]) if row else None
            of_day = [o for o in quotas if o["day"] == iso]
            override = int(of_day[-1]["minutes"]) if of_day else None
            applied = iso == today and latest_any is not None and latest_any["day"] == today
            effective = override if applied else weekly
            out[str(iso)] = {
                "weekly_minutes": weekly,
                "override_minutes": override,
                "applied_override": applied,
                "effective_minutes": effective,
                "source": "override" if applied else ("weekly" if weekly is not None else None),
                "enabled": (weekly or 0) > 0 if weekly is not None else None,
            }
        return out

    def _device_view(self, child: dict[str, Any], device_id: str, device: dict[str, Any]) -> dict[str, Any]:
        now, _iso = self._today()
        caps = device.get("capabilities") or CAPS_PHONE
        takes_limits = any(c in caps for c in TIME_LIMIT_CAPS)
        listed = takes_limits and device.get("listed_in_applied_limits", True)
        used = round(sum(device.get("app_usage_today", {}).values()) / 60, 1)
        view: dict[str, Any] = {
            "device_id": device_id,
            "name": device["name"],
            "model": device.get("model", "Pixel 8"),
            "capabilities": caps,
            "listed": listed,
            "used_minutes": used,
            "apps": self._usage_rows(child, device.get("app_usage_today", {})),
            "battery": device.get("battery", 80),
        }
        if not listed:
            return view
        limit, is_override = self._quota(child, device_id)
        switch_on = child["policies"]["daily_limit_switch"]
        limit_on = bool(switch_on) or is_override  # Google enforces today's override even with the switch off
        bonus = device["bonuses"][-1] if device.get("bonuses") else None
        if limit_on and limit is not None:
            remaining_plain = max(0.0, limit - used)
        else:
            remaining_plain = None
        school_on, school_window = self._school_today(child)
        school_active = False
        school_start = school_end = None
        if school_on and school_window:
            school_start = now.replace(hour=school_window[0].hour, minute=school_window[0].minute, second=0, microsecond=0)
            school_end = now.replace(hour=school_window[1].hour, minute=school_window[1].minute, second=0, microsecond=0)
            school_active = school_start <= now < school_end
        bedtime_active, bed_start, bed_end = self._in_bedtime(child, device)
        reached = remaining_plain is not None and remaining_plain <= 0
        code = device.get("lock_override")
        locked = code in (1, 7)
        usable = not locked and not ((bedtime_active or school_active or reached) and not bonus) or code == 4
        view.update(
            {
                "daily_limit_enabled": limit_on,
                "daily_limit_minutes": limit if limit_on else None,
                "remaining_minutes": float(bonus["minutes"]) if bonus else remaining_plain,
                "total_allowed_minutes": float(bonus["minutes"]) if bonus else (limit if limit_on else None),
                "daily_limit_remaining": remaining_plain,
                "daily_limit_reached": bool(reached),
                "bonus_minutes": int(bonus["minutes"]) if bonus else 0,
                "bonus_override_id": bonus["id"] if bonus else None,
                "bonus_granted_ms": bonus["granted_ms"] if bonus else None,
                "lock_override_code": code,
                "locked": locked,
                "usable": bool(usable),
                "school_time_active": school_active,
                "schooltime_start": school_start.isoformat() if school_start else None,
                "schooltime_end": school_end.isoformat() if school_end else None,
                "bedtime_active": bedtime_active,
                "bedtime_start": bed_start.isoformat() if bed_start else None,
                "bedtime_end": bed_end.isoformat() if bed_end else None,
            }
        )
        return view

    def _usage_rows(self, child: dict[str, Any], seconds: dict[str, float]) -> list[dict[str, Any]]:
        rows = []
        for package, secs in sorted(seconds.items(), key=lambda kv: -kv[1]):
            app = child["apps"].get(package, {})
            minutes = round(secs / 60, 1)
            rows.append({"name": app.get("title", package), "package": package, "time": f"{int(minutes)}m",
                         "minutes": minutes})
        return rows

    def snapshot(self) -> dict[str, Any]:
        """Everything the stub shows, per child (what the real coordinator computes from Google's answers)."""
        children = {}
        for child_id, child in self.data["children"].items():
            total: dict[str, float] = {}
            for device in child["devices"].values():
                for package, secs in device.get("app_usage_today", {}).items():
                    total[package] = total.get(package, 0) + secs
            lists = {"blocked": [], "with_limits": [], "without_limits": [], "always_allowed": []}
            for package, app in sorted(child["apps"].items()):
                setting = app.get("setting", NONE)
                row = {"name": app.get("title", package), "package": package}
                if setting == BLOCKED:
                    lists["blocked"].append(row)
                elif setting == ALWAYS:
                    lists["always_allowed"].append(row)
                elif isinstance(setting, dict):
                    lists["with_limits"].append({**row, "limit_minutes": setting["limit"],
                                                 "enabled": setting.get("enabled", True)})
                else:
                    lists["without_limits"].append(row)
            school_on, _ = self._school_today(child)
            bedtime_on, _ = self._bedtime_tonight(child)
            children[child_id] = {
                "child_id": child_id,
                "name": child["name"],
                "policies": {
                    "school_time_today": school_on,
                    "school_time_weekly": child["policies"]["school_time_weekly"],
                    "school_time_scheduled_today": str(self._today()[1]) in child["school_slots"],
                    "bedtime_today": bedtime_on,
                    "daily_limit_switch": child["policies"]["daily_limit_switch"],
                    "downtime_unlimited_apps": child["policies"].get("downtime_unlimited_apps"),
                },
                "week": self._week(child),
                "school_slots": child["school_slots"],
                "bedtime_slots": child["bedtime_slots"],
                "apps": lists,
                "paused_apps": [
                    {
                        "package": package,
                        "prior": prior,
                        "pause_intact": package in child["apps"]
                        and app_setting_value(child["apps"][package].get("setting")) == 1,
                    }
                    for package, prior in sorted(child["pause_records"].items())
                ],
                "usage": {"minutes": round(sum(total.values()) / 60, 1), "apps": self._usage_rows(child, total)},
                "devices": [self._device_view(child, d_id, d) for d_id, d in child["devices"].items()],
                "sites": deepcopy(child["sites"]),
            }
        return {"children": children}

    # Service calls (from the stub, as the integration makes them)

    def call(self, service: str, body: dict[str, Any]) -> Any:
        handler = getattr(self, f"_svc_{service}", None)
        if handler is None:
            raise FamilyLinkError(f"Family Link stub has no service {service}", "validation")
        return handler(body)

    def _app(self, child: dict[str, Any], package: str) -> dict[str, Any]:
        return child["apps"].setdefault(package, {"title": package, "setting": NONE, "installed": False})

    def _write_setting(self, child: dict[str, Any], package: str, setting: Any) -> None:
        app = self._app(child, package)
        if app.get("ignores_limit") and isinstance(setting, dict) and setting["limit"] == 1:
            return  # Google takes it and never shows it
        app["setting"] = setting

    def _svc_pause_app(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        paused, skipped = [], {}
        for package in body.get("packages", []):
            app = child["apps"].get(package)
            setting = app.get("setting", NONE) if app else NONE
            if setting == BLOCKED:
                skipped[package] = "blocked"
                continue
            current = app_setting_value(setting) if app else -1
            record = child["pause_records"].get(package)
            if record is None or (app is not None and current not in (1, record)):
                child["pause_records"][package] = current if current is not None else -1
            if self.data.get("fail_write_package") == package:
                raise FamilyLinkError(f"Family Link did not take the app limit for {package}")
            self._write_setting(child, package, {"limit": 1, "enabled": True})
            paused.append(package)
        return {"child_id": body["child_id"], "paused": paused, "skipped": skipped}

    def _svc_resume_app(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        resumed, kept, not_paused, skipped = {}, {}, [], {}
        for package in body.get("packages", []):
            if package not in child["pause_records"]:
                not_paused.append(package)
                continue
            saved = child["pause_records"][package]
            app = child["apps"].get(package)
            setting = app.get("setting", NONE) if app else NONE
            if setting == BLOCKED:
                skipped[package] = "blocked"
                continue
            current = app_setting_value(setting)
            if app is not None and current not in (1, saved):
                kept[package] = current
                del child["pause_records"][package]
                continue
            self._write_setting(child, package, setting_from_value(saved))
            resumed[package] = saved
            del child["pause_records"][package]
        return {"child_id": body["child_id"], "resumed": resumed, "kept_current": kept, "not_paused": not_paused,
                "skipped": skipped}

    def _svc_set_app_daily_limit(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        minutes = int(body["minutes"])
        self._write_setting(child, body["package_name"], setting_from_value(minutes))

    def _svc_block_app(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        app = self._app(child, body["package_name"])
        if self.knobs["block_replaces_limit"] or not isinstance(app.get("setting"), dict):
            app["setting"] = BLOCKED
        else:
            app["setting"] = BLOCKED  # same outcome in this model: one setting

    def _svc_unblock_app(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        self._app(child, body["package_name"])["setting"] = NONE

    def _svc_set_downtime_unlimited_apps(self, body: dict[str, Any]) -> None:
        self.child(body["child_id"])["policies"]["downtime_unlimited_apps"] = bool(body["allow"])

    def _svc_set_daily_limit(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        minutes = int(body["daily_minutes"])
        _now, today = self._today()
        day = body.get("day")
        switch_on = child["policies"]["daily_limit_switch"]
        if not switch_on and day is None:
            day = today
        if day is not None:
            child["daily_limit_rows"][str(int(day))] = {"minutes": minutes}
        if switch_on and (day is None or int(day) == today):
            failed, no_data = [], []
            takers = 0
            only = body.get("device_id")
            if only is not None and only not in child["devices"]:
                raise FamilyLinkError(f"No device {only} of child_id {body['child_id']}", "raw")
            for device_id, device in child["devices"].items():
                caps = device.get("capabilities") or CAPS_PHONE
                if not any(c in caps for c in TIME_LIMIT_CAPS) or (only is not None and device_id != only):
                    continue
                takers += 1
                self._post_override(child, kind="quota", device_id=device_id, day=today, minutes=minutes)
                if not device.get("listed_in_applied_limits", True):
                    failed.append(device_id)
                    no_data.append(device_id)
            if not takers:
                raise FamilyLinkError(f"No device of child_id {body['child_id']} takes a daily limit", "raw")
            if failed:
                hint = (
                    f" Google has no time limits for device(s) {', '.join(no_data)} yet: a newly supervised device is "
                    "only listed after a while (about 30 minutes seen), try again later."
                    if no_data
                    else ""
                )
                raise FamilyLinkError(
                    f"Daily limit of {minutes} minutes was not applied for device(s): {', '.join(failed)}.{hint} "
                    "See the Family Link log for details."
                )

    def _svc_set_school_time(self, body: dict[str, Any]) -> None:
        """As the real service: start_time and end_time, or every window of the day (windows), or enabled on its
        own; windows and enabled change the weekly schedule only."""
        child = self.child(body["child_id"])
        windows, enabled = body.get("windows"), body.get("enabled")
        start_time, end_time = body.get("start_time"), body.get("end_time")
        if enabled is not None and (windows is not None or start_time or end_time):
            raise FamilyLinkError("enabled switches the day on or off on its own: no start_time, end_time or windows with it.", "validation")
        if windows is not None and (start_time or end_time):
            raise FamilyLinkError("Pass either start_time and end_time, or windows, not both.", "validation")
        if enabled is None and windows is None and not (start_time and end_time):
            raise FamilyLinkError("Pass start_time and end_time, windows (every window of the day), or enabled.", "validation")
        if (windows is not None or enabled is not None) and body.get("scope", "weekly") != "weekly":
            raise FamilyLinkError("windows and enabled edit the weekly schedule only: use scope weekly.", "validation")
        _now, today = self._today()
        if windows is not None or enabled is not None:
            day = str(int(body.get("day") or today))
            slot = child["school_slots"].get(day)
            if slot is None:
                raise FamilyLinkError(
                    "Family Link rejected school time (see the log for details): Create a school time window for that "
                    "day once in the Family Link app"
                )
            if enabled is not None:
                slot["enabled"] = bool(enabled)
                return
            spans = [tuple(part.strip() for part in w.split("-")) for w in windows]
            slot.update({"start": hhmm(parse_hm(spans[0][0])), "end": hhmm(parse_hm(spans[-1][1])),
                         "windows": [f"{hhmm(parse_hm(a))}-{hhmm(parse_hm(b))}" for a, b in spans]})
            return
        start, end = parse_hm(start_time), parse_hm(end_time)
        if end <= start:
            raise FamilyLinkError(f"Family Link rejected school time {hhmm(start)}-{hhmm(end)} (see the log for details)")
        _now, today = self._today()
        if body.get("scope", "weekly") == "today":
            if body.get("day") not in (None, today, str(today)):
                raise FamilyLinkError(f"Family Link rejected school time {hhmm(start)}-{hhmm(end)} (see the log for details)")
            since = self._midnight_ms()
            child["overrides"] = [
                o for o in child["overrides"] if not (o["kind"] == "school" and o["created_ms"] >= since)
            ]
            self._post_override(child, kind="school", action=2, start=hhmm(start), end=hhmm(end))
            return
        day = str(int(body.get("day") or today))
        if day not in child["school_slots"]:
            raise FamilyLinkError(
                f"Family Link rejected school time {hhmm(start)}-{hhmm(end)} (see the log for details): Create a "
                "school time window for that day once in the Family Link app"
            )
        child["school_slots"][day].update({"start": hhmm(start), "end": hhmm(end)})

    def _svc_school_switch(self, body: dict[str, Any]) -> None:
        """The School time switch: on/off flips the weekly policy and posts now -> 23:59 for today."""
        child = self.child(body["child_id"])
        now, _ = self._today()
        on = bool(body["on"])
        child["policies"]["school_time_weekly"] = on
        if not on:
            since = self._midnight_ms()
            child["overrides"] = [
                o for o in child["overrides"] if not (o["kind"] == "school" and o["created_ms"] >= since)
            ]
        self._post_override(child, kind="school", action=2 if on else 1, start=hhmm(now.time()), end=hhmm(END_OF_DAY))

    def _svc_bedtime_switch(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        on = bool(body["on"])
        child["policies"]["bedtime_weekly"] = on
        _now, iso = self._today()
        slot = child["bedtime_slots"].get(str(iso)) or {"start": "21:30", "end": "07:00"}
        self._post_override(child, kind="bedtime", action=2 if on else 1, start=slot["start"], end=slot["end"])

    def _svc_enable_bedtime(self, body: dict[str, Any]) -> None:
        self._svc_bedtime_switch({**body, "on": True})

    def _svc_set_bedtime(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        start, end = str(body["start_time"]), str(body["end_time"])
        if body.get("scope", "weekly") == "today":
            self._post_override(child, kind="bedtime", action=2, start=start, end=end)
            return
        day = str(int(body.get("day") or self._today()[1]))
        child["bedtime_slots"][day] = {"start": start, "end": end, "enabled": True}

    def _svc_daily_limit_switch(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        on = bool(body["on"])
        child["policies"]["daily_limit_switch"] = on
        if not on:
            # Google enforces an override even with the limit off: turning it off deletes them all
            child["overrides"] = [o for o in child["overrides"] if o["kind"] != "quota"]

    def _device(self, child: dict[str, Any], device_id: str) -> dict[str, Any]:
        device = child["devices"].get(device_id)
        if device is None:
            raise FamilyLinkError(f"No device {device_id}", "validation")
        return device

    def _svc_add_time_bonus(self, body: dict[str, Any]) -> None:
        child = self.child(body["child_id"])
        device = self._device(child, body["device_id"])
        caps = device.get("capabilities") or CAPS_PHONE
        if not any(c in caps for c in BONUS_CAPS):
            raise FamilyLinkError(f"Family Link did not add the time bonus to device {body['device_id']}")
        minutes = int(body["bonus_minutes"])
        if not device.get("listed_in_applied_limits", True) and self.knobs["android_bonus_ok_unseen"]:
            return  # Android: the call succeeds, the bonus never shows
        device.setdefault("bonuses", []).append(
            {"id": f"b{next(self.ids)}", "minutes": minutes, "granted_ms": int(self.now().timestamp() * 1000)}
        )

    def _svc_device_lock(self, body: dict[str, Any]) -> None:
        """The device switch: off locks (keeping Always allowed apps, code 7), on unlocks until the next scheduled
        event (code 4)."""
        child = self.child(body["child_id"])
        self._device(child, body["device_id"])["lock_override"] = 7 if body["lock"] else 4

    def _svc_reset_bonus(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        device = self._device(child, body["device_id"])
        cancelled = len(device.get("bonuses", []))
        device["bonuses"] = []
        return {"child_id": body["child_id"], "device_id": body["device_id"], "cancelled": cancelled}

    def _svc_get_sites(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        sites = child["sites"]
        return {"child_id": body["child_id"], "filter_level": sites.get("filter_level"),
                "approved": list(sites["approved"]), "blocked": list(sites["blocked"]), "from_list": [],
                "from_list_by_url": {}}

    def _svc_block_site(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        for site in body.get("sites", []):
            pattern = str(site).lower()
            if pattern in child["sites"]["approved"]:
                child["sites"]["approved"].remove(pattern)
            if pattern not in child["sites"]["blocked"]:
                child["sites"]["blocked"].append(pattern)
        return {"child_id": body["child_id"], "covered": {}}

    def _svc_allow_site(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        for site in body.get("sites", []):
            pattern = str(site).lower()
            if pattern in child["sites"]["blocked"]:
                child["sites"]["blocked"].remove(pattern)
            if pattern not in child["sites"]["approved"]:
                child["sites"]["approved"].append(pattern)
        return {"child_id": body["child_id"], "covered": {}}

    def _svc_remove_site(self, body: dict[str, Any]) -> dict[str, Any]:
        child = self.child(body["child_id"])
        removed, not_listed = [], []
        for site in body.get("sites", []):
            pattern = str(site).lower()
            found = False
            for kind in ("blocked", "approved"):
                if pattern in child["sites"][kind]:
                    child["sites"][kind].remove(pattern)
                    found = True
            (removed if found else not_listed).append(pattern)
        return {"child_id": body["child_id"], "removed": removed, "not_listed": not_listed}

    # The parent in the Family Link app, and the device (POST /control/familylink/<action>)

    def parent(self, action: str, body: dict[str, Any]) -> Any:
        child = self.child(body["child_id"])
        if action == "app_setting":
            child["apps"].setdefault(body["package"], {"title": body["package"]})["setting"] = setting_from_value(
                body.get("value")
            )
        elif action == "usage":
            device = self._device(child, body["device_id"])
            usage = device.setdefault("app_usage_today", {})
            usage[body["package"]] = usage.get(body["package"], 0) + float(body["minutes"]) * 60
        elif action == "bonus":
            self._svc_add_time_bonus({"child_id": body["child_id"], "device_id": body["device_id"],
                                      "bonus_minutes": body["minutes"]})
        elif action == "unlock":
            self._device(child, body["device_id"])["lock_override"] = 4
        elif action == "lock":
            self._device(child, body["device_id"])["lock_override"] = 7
        elif action == "weekly_limit":
            child["daily_limit_rows"][str(int(body["day"]))] = {"minutes": int(body["minutes"])}
        elif action == "school_switch":
            self._svc_school_switch({"child_id": body["child_id"], "on": body["on"]})
        elif action == "school_slot":
            child["school_slots"][str(int(body["day"]))] = {"start": body["start"], "end": body["end"], "enabled": True}
        elif action == "device":
            child["devices"][body["device_id"]] = {
                "name": body.get("name", body["device_id"]),
                "model": body.get("model", "Pixel 8"),
                "capabilities": body.get("capabilities") or CAPS_PHONE,
                "listed_in_applied_limits": body.get("listed", True),
                "app_usage_today": {},
                "bonuses": [],
            }
        elif action == "listed":
            self._device(child, body["device_id"])["listed_in_applied_limits"] = bool(body["listed"])
        else:
            raise FamilyLinkError(f"unknown parent action {action}", "validation")
        return {"ok": True}
