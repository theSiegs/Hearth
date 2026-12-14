"""Nintendo Switch Parental Controls in the fake household: the consoles, their players' minutes, the play timer
(daily or each day of the week), bedtime, extra playing time and the allow list, with Nintendo's and the installed
build's (ha/core-dev-next-playing, pynintendoparental 2.7.1) quirks as Hearth meets them through the
nintendo_parental_controls integration. The stub (testing/stubs/nintendo_parental_controls) reads `snapshot()` and
sends writes to `call()`; tests act as the parent in the Nintendo app, or as the console, through `parent()`.

What it keeps faithful (each one is something Hearth works around):
- Limits are per console, never per player. In "daily" mode one regulation is every day's, so writing today's limit
  writes every day; in "each_day_of_the_week" mode only today's weekday changes.
- Extra playing time (N minutes, or -1 = unlimited for the day) blocks every play-timer setter: the limit, the
  restriction mode, suspend, bedtime and update_daily_restrictions. The limit and suspend refuse with the library's
  raw error (not a Home Assistant error), update_daily_restrictions with a validation error.
- Extra time running into bedtime pushes the bedtime alarm back by as much; Nintendo clears extra time (and that push)
  at midnight.
- Minutes move only when the console uploads (parent("upload")), the console's and its players' together; a summary
  that isn't today's reads 0.
- update_daily_restrictions replaces a weekday's regulation: a limit left out means no limit, bedtimes left out mean
  no bedtime; it needs each-day mode.
- Bedtime: the alarm 16:00-23:59 (or 00:00 = off), the morning end 05:00-09:00 (or 00:00).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAILY, EACH_DAY = "daily", "each_day_of_the_week"
NO_LIMIT = -1
UNLIMITED = -1


class NintendoError(Exception):
    """A call the fake refused. [kind]: "ha" (HomeAssistantError), "validation" (ServiceValidationError) or "raw"
    (the library's own exception, which the installed build lets out)."""

    def __init__(self, message: str, kind: str = "ha", key: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.key = key


def minutes_of(value: str | None) -> int | None:
    if not value:
        return None
    parts = str(value).split(":")
    return int(parts[0]) * 60 + int(parts[1])


def hhmmss(minutes: int | None) -> str:
    if minutes is None:
        return "00:00:00"
    minutes %= 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


class Nintendo:
    def __init__(self, data: dict[str, Any], now) -> None:
        """[data]: the household's "nintendo" part (testing/fakes/household/data.py); [now]: a callable giving the
        local now (aware)."""
        self.data = data
        self.now = now
        # Knobs scenarios turn (POST /control/knob). playing_holdover: minutes a Playing sensor stays on after growth
        self.knobs = {"variant": "installed", "playing_holdover": 10, "alarms_visible": True}
        today = now().date().isoformat()
        for console in data["consoles"].values():
            if console.get("summary_date") is None and console.get("minutes"):
                console["summary_date"] = today  # the seed's minutes are today's

    # Reading

    def console(self, device_id: str) -> dict[str, Any]:
        console = self.data["consoles"].get(str(device_id))
        if console is None:
            raise NintendoError("The specified device is not a Nintendo device.", "validation", "invalid_device")
        return console

    def _today(self) -> tuple[datetime, str]:
        now = self.now()
        return now, WEEKDAYS[now.weekday()]

    def _regulation(self, console: dict[str, Any], weekday: str | None = None) -> dict[str, Any]:
        if console["timer_mode"] == DAILY:
            return console["daily"]
        return console["weekdays"][weekday or self._today()[1]]

    def _tick(self) -> None:
        """Midnight: Nintendo clears the day's extra time (and the bedtime push it made)."""
        today = self.now().date().isoformat()
        for console in self.data["consoles"].values():
            if console.get("extra") is not None and console.get("extra_date") != today:
                console["extra"] = None
                console["bedtime_push"] = 0
                console["extra_date"] = None

    def _played(self, console: dict[str, Any]) -> tuple[int, dict[str, int]]:
        today = self.now().date().isoformat()
        if console.get("summary_date") != today:
            return 0, {p["player_id"]: 0 for p in console["players"]}
        return int(console["minutes"]), {p["player_id"]: int(p["minutes"]) for p in console["players"]}

    def _alarm(self, console: dict[str, Any]) -> int | None:
        """Today's bedtime alarm in minutes, with extra time's push; None without bedtime."""
        reg = self._regulation(console)
        alarm = minutes_of(reg.get("bedtime_alarm"))
        if not alarm:
            return None
        return alarm + int(console.get("bedtime_push") or 0)

    def _view(self, device_id: str, console: dict[str, Any]) -> dict[str, Any]:
        now, _weekday = self._today()
        reg = self._regulation(console)
        played, players = self._played(console)
        limit = reg.get("limit")
        extra = console.get("extra")
        minute = now.hour * 60 + now.minute
        to_midnight = 1440 - minute
        alarm = self._alarm(console)
        horizon = to_midnight
        if alarm is not None and self.knobs["alarms_visible"] and minute < alarm:
            horizon = min(horizon, alarm - minute)
        if limit is None or extra == UNLIMITED:
            left = to_midnight
        else:
            left = max(0, min(int(limit) + int(extra or 0) - played, horizon))
        return {
            "device_id": device_id,
            "name": console["name"],
            "model": console.get("model", "Switch"),
            "available": console.get("available", True),
            "timer_mode": console["timer_mode"],
            "suspend": console["suspend"],
            "limit": NO_LIMIT if limit is None else int(limit),
            "played": played,
            "time_remaining": left,
            "time_extended": extra,
            "last_sync": console.get("last_sync"),
            "bedtime_alarm": hhmmss(alarm) if alarm else "00:00:00",
            "bedtime_end_time": reg.get("bedtime_end") and hhmmss(minutes_of(reg["bedtime_end"])) or "00:00:00",
            "players": [
                {"player_id": p["player_id"], "nickname": p["nickname"], "minutes": players[p["player_id"]]}
                for p in console["players"]
            ],
            "applications": [dict(a) for a in console["apps"]],
        }

    def snapshot(self) -> dict[str, Any]:
        self._tick()
        return {
            "consoles": {d: self._view(d, c) for d, c in self.data["consoles"].items()},
            "knobs": dict(self.knobs),
            "today": self.now().date().isoformat(),
        }

    # Writes (from the stub: entity writes and the domain's services)

    def call(self, service: str, body: dict[str, Any]) -> Any:
        handler = getattr(self, f"_svc_{service}", None)
        if handler is None:
            raise NintendoError(f"Nintendo stub has no service {service}", "validation")
        if service in self.data.get("fail_services", {}):
            message, kind = self.data["fail_services"].pop(service)
            raise NintendoError(message, kind)
        self._tick()
        console = self.console(body["device_id"])
        if not console.get("available", True):
            raise NintendoError("Nintendo didn't answer", "ha", "communication_error")
        return handler(console, body)

    def _no_extra(self, console: dict[str, Any]) -> None:
        """The library's refusal of a play-timer setting while extra time runs (a raw exception)."""
        extra = console.get("extra")
        if extra is not None and extra != 0:
            raise NintendoError(f"Extra playing time is active for the current day: {extra} minutes", "raw",
                                "ExtraPlayingTimeActiveError")

    def _svc_set_limit(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        """Max screentime today (number.set_value): today's regulation only; -1 = no limit."""
        self._no_extra(console)
        value = int(body["value"])
        if not NO_LIMIT <= value <= 360:
            raise NintendoError(f"Value {value} for the daily limit is out of range (-1 to 360)", "validation")
        self._regulation(console)["limit"] = None if value == NO_LIMIT else value

    def _svc_set_suspend(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        self._no_extra(console)
        console["suspend"] = bool(body["on"])

    def _svc_set_timer_mode(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        self._no_extra(console)
        mode = body["mode"]
        if mode not in (DAILY, EACH_DAY):
            raise NintendoError(f"Unknown restriction mode {mode}", "validation")
        if mode == EACH_DAY and console["timer_mode"] == DAILY:
            # Switching to each-day starts every weekday from the daily regulation
            console["weekdays"] = {d: dict(console["daily"]) for d in WEEKDAYS}
        console["timer_mode"] = mode

    def _check_bedtime(self, alarm: int | None, end: int | None) -> None:
        if alarm and not 16 * 60 <= alarm <= 23 * 60 + 59:
            raise NintendoError("The bedtime alarm must be between 16:00 and 23:59 (or 00:00 for none).",
                                "validation", "bedtime_out_of_range")
        if end and not 5 * 60 <= end <= 9 * 60:
            raise NintendoError("The bedtime end must be between 05:00 and 09:00 (or 00:00 for none).",
                                "validation", "bedtime_out_of_range")

    def _svc_set_bedtime(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        """A time entity: "alarm" or "end" of today's regulation. An end of 00:00 turns bedtime off."""
        self._no_extra(console)
        value = minutes_of(body["value"]) or None
        reg = self._regulation(console)
        if body["which"] == "alarm":
            self._check_bedtime(value, None)
            reg["bedtime_alarm"] = hhmmss(value)[:5] if value else None
        else:
            self._check_bedtime(None, value)
            reg["bedtime_end"] = hhmmss(value)[:5] if value else None
            if not value:
                reg["bedtime_alarm"] = None

    def _svc_add_bonus_time(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        minutes = int(body["bonus_time"])
        now, _ = self._today()
        minute = now.hour * 60 + now.minute
        alarm = self._alarm(console)
        end = minutes_of(self._regulation(console).get("bedtime_end"))
        if console.get("extra") == UNLIMITED:
            raise NintendoError("Nintendo made no change; play time can't be extended any more today.", "raw")
        if alarm is not None and (minute >= alarm or (end and minute < end)):
            raise NintendoError("Play time can't be extended past the set bedtime.", "raw")
        if console.get("refuse_extra"):
            raise NintendoError("Nintendo reported the request failed.", "raw")
        if minutes == UNLIMITED:
            console["extra"] = UNLIMITED
        else:
            console["extra"] = int(console.get("extra") or 0) + minutes
            view = self._view("", console)
            # Running into bedtime: Nintendo pushes the alarm back by the extra time
            if alarm is not None and view["limit"] != NO_LIMIT:
                played = view["played"]
                ends_at = minute + max(0, view["limit"] + console["extra"] - played)
                if ends_at > alarm:
                    console["bedtime_push"] = int(console.get("bedtime_push") or 0) + minutes
        console["extra_date"] = now.date().isoformat()

    def _svc_cancel_bonus_time(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        console["extra"] = None
        console["bedtime_push"] = 0
        console["extra_date"] = None

    def _svc_update_daily_restrictions(self, console: dict[str, Any], body: dict[str, Any]) -> None:
        extra = console.get("extra")
        if extra is not None and extra != 0:
            raise NintendoError(
                "Extra playing time is currently active. Please wait until it expires before updating daily "
                "restrictions.", "validation", "extra_playing_time_active")
        if console["timer_mode"] != EACH_DAY:
            raise NintendoError(
                "Daily restrictions can only be set when restriction mode is set to different for each day.",
                "validation", "requires_daily_restrictions")
        start, end = minutes_of(body.get("bedtime_start")), minutes_of(body.get("bedtime_end"))
        if (start is not None and start != 0 and not 16 * 60 <= start <= 23 * 60) or (
            end is not None and end != 0 and not 5 * 60 <= end <= 9 * 60
        ):
            raise NintendoError("The bedtime is out of range: start 16:00-23:00 (or 00:00), end 05:00-09:00.",
                                "validation", "bedtime_out_of_range")
        limit = body.get("max_play_time")
        console["weekdays"][body["day_of_week"]] = {
            "limit": int(limit) if limit is not None else None,
            "bedtime_alarm": hhmmss(start)[:5] if start else None,
            "bedtime_end": hhmmss(end)[:5] if end and start else None,
        }

    def _svc_list_applications(self, console: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        return {"applications": [
            {"application_id": a["application_id"], "name": a["name"], "allowed": bool(a.get("allowed")),
             "image": a.get("image")}
            for a in console["apps"]
        ]}

    def _svc_set_app_allowed(self, console: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        app_id = str(body["application_id"])
        app = next((a for a in console["apps"] if a["application_id"] == app_id), None)
        if app is None:
            raise NintendoError(
                f"No application with ID {app_id} was found on the Nintendo Switch. Use the list applications action "
                "to find application IDs.", "validation", "application_not_found")
        allowed = bool(body["allowed"])
        changed = bool(app.get("allowed")) != allowed
        app["allowed"] = allowed
        return {"application_id": app_id, "name": app["name"], "allowed": allowed, "changed": changed}

    # The parent in the Nintendo app, and the console (POST /control/nintendo_parental_controls/<action>)

    def parent(self, action: str, body: dict[str, Any]) -> Any:
        self._tick()
        if action == "fail_next":
            self.data.setdefault("fail_services", {})[body["service"]] = (body.get("error", "Nintendo failed"),
                                                                          body.get("kind", "ha"))
            return {"ok": True}
        console = self.console(body["device_id"])
        now = self.now()
        if action == "upload":
            # One upload: the console's and its players' minutes move together ({nickname or player id: minutes})
            today = now.date().isoformat()
            if console.get("summary_date") != today:
                console["summary_date"] = today
                console["minutes"] = 0
                for player in console["players"]:
                    player["minutes"] = 0
            added = 0
            for who, minutes in (body.get("players") or {}).items():
                player = next(p for p in console["players"] if who in (p["player_id"], p["nickname"]))
                player["minutes"] += int(minutes)
                added = max(added, int(minutes))
            console["minutes"] += added + int(body.get("console_extra", 0))
            console["last_sync"] = now.isoformat()
        elif action == "limit":
            # The parent changes today's limit in the Nintendo app (-1 = no limit); extra time doesn't stop them
            value = int(body["minutes"])
            self._regulation(console)["limit"] = None if value == NO_LIMIT else value
        elif action == "weekday":
            reg = console["daily"] if body["weekday"] == "daily" else console["weekdays"][body["weekday"]]
            for field in ("limit", "bedtime_alarm", "bedtime_end"):
                if field in body:
                    reg[field] = body[field]
        elif action == "extra":
            minutes = int(body["minutes"])
            console["extra"] = UNLIMITED if minutes == UNLIMITED else int(console.get("extra") or 0) + minutes
            console["extra_date"] = now.date().isoformat()
        elif action == "cancel_extra":
            self._svc_cancel_bonus_time(console, {})
        elif action == "timer_mode":
            console["extra"], saved = None, console.get("extra")
            self._svc_set_timer_mode(console, {"mode": body["mode"]})
            console["extra"] = saved
        elif action == "suspend":
            console["suspend"] = bool(body["on"])
        elif action == "available":
            console["available"] = bool(body["available"])
        elif action == "summary_date":
            console["summary_date"] = body.get("date")
        elif action == "app":
            app = next((a for a in console["apps"] if a["application_id"] == body["application_id"]), None)
            if app is None:
                app = {"application_id": body["application_id"], "name": body.get("name", body["application_id"]),
                       "allowed": False, "image": None}
                console["apps"].append(app)
            for field in ("name", "allowed", "image"):
                if field in body:
                    app[field] = body[field]
        elif action == "refuse_extra":
            console["refuse_extra"] = bool(body.get("on", True))
        else:
            raise NintendoError(f"unknown parent action {action}", "validation")
        return {"ok": True}
