"""Keeping Hearth and the parents' own apps (Family Link, Nintendo, Microsoft Family Safety) in step, both ways. See
docs/home-assistant-integration.md, Keeping the parents' apps in step.

- A parent's change in their app that lets a kid use what Hearth holds becomes a grant (grants.py; found by
  enforce.py, which knows what it holds).
- An adult ending a grant early from Hearth: where that maps to a write in the first-party app, it's made (a Family
  Link bonus reset, Family Safety extra time cancelled); a re-lock is simply Hearth's hold coming back.
"""

from __future__ import annotations

from datetime import timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .entry_tasks import entry_task
from . import grants as g
from .counting import ALL
from .device_extra import BEDTIME as EXTRA_BEDTIME, BONUS as EXTRA_BONUS
from .enforce import (
    DEVICES,
    FAMILY_LINK,
    FAMILY_SAFETY,
    FS_ALLOW_UNTIL,
    FS_FROM_HEARTH,
    FS_OWN_TOLERANCE,
    FS_HOLD_BONUS_OURS,
    FS_HOLD_OURS,
    FS_HOLD_PARENT,
    NINTENDO,
    QUIET_AFTER_CALL,
    RETRY,
    _utc as _when,
    fs_accepts,
    fs_account_of,
    fs_hold_state,
    refused_before_sent,
)
from .exceptions import end_of_day
from .activity import call_service

if TYPE_CHECKING:
    from .grants import Grant
    from .household import Household

_LOGGER = logging.getLogger(__name__)

FL_DOMAIN = "familylink"
FS_DOMAIN = "microsoft_family_safety"
# The platforms Family Safety can give extra time on (Windows only where the installed one takes it: fs_accepts)
FS_BONUS_PLATFORMS = ("Xbox", "Windows")
MINUTES_A_DAY = 24 * 60
# Family Safety extra time whose write failed is looked for this long (a few of its polls): one Microsoft applied
# anyway shows by then
POSSIBLY_GIVEN_WINDOW = timedelta(minutes=10)
# Family Link counts in whole minutes and is read once a minute or less: a bonus ending this close to a time ends then
REACH_SLACK = 2
REACH_SLACK_TIME = timedelta(minutes=REACH_SLACK)
# A running bonus is given again for a longer time only when that's at least this many minutes more, else when it ends
TOP_UP = 5
# A move of a Family Safety platform's allowed hours not seen put back is still Hearth's this long at most
MOVED_KEEP = timedelta(days=60)
# What a possibly given write that never answered says it failed with (cut off by a reload or a restart)
CUT_OFF = "cut off before an answer"
SET_INTERVALS = "set_screentime_intervals"
# Family Safety's day_of_week: 0 is Sunday
FS_WEEKDAYS = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")
# A parent's change became a grant (its view)
EVENT_PARENT_GRANT = "hearth_parent_grant"


class NativeSync:
    """Hearth's side of the two-way sync with the first-party parental control apps."""

    def __init__(self, hass: HomeAssistant, household: Household, entry_id: str) -> None:
        self.hass = hass
        # What Hearth itself added in the first-party apps is kept over a restart: forgotten, Hearth's own Family
        # Link bonus would look like a parent's (a grant), and an allow would be given extra time a second time
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"hearth.sync.{entry_id}")
        self.household = household
        # The entities whose change may be a parent's (a state change of one recomputes)
        self.watched: set[str] = set()
        # The Family Link bonus minutes Hearth added today, by person: {"day", "devices" {device id: minutes}}
        self.fl_added: dict[str, dict[str, Any]] = {}
        household.enforcement.on_applied = self.after_apply
        household.enforcement.fs_bonus_until = self.fs_bonus_until
        household.enforcement.fs_bonus_ends = self.fs_bonus_ends
        # Extra time Hearth gave in the first-party apps, by (person, why: allow:<id> or bonus:<when>)
        self._given: dict[tuple[str, str], dict[str, Any]] = {}
        # Family Safety allowed hours Hearth moved on a weekday's setting (no today_only: upstream's), to put back
        # itself after midnight: by <entity>|<platform>|<weekday> (async_windows_tick). Kept until put back or found
        # changed by a parent, over a restart and a missed midnight
        self.windows: dict[str, dict[str, Any]] = {}
        # Every end of a Family Safety platform's allowed hours Hearth moved for extra time, today and yesterday:
        # {person, platform, day, weekday, begin, end}, kept before the write. Bedtime sync reads them as Hearth's
        # own, whichever extra time moved it and after that extra time's record is gone (moved_windows)
        self.moved: list[dict[str, Any]] = []
        # Family Safety extra time whose write failed but may have been applied: {person, why, platform, until (what
        # Hearth asked for), error, at}; adopted as Hearth's own if it shows, dropped after POSSIBLY_GIVEN_WINDOW
        self.possibly_given: list[dict[str, Any]] = []
        # Family Link bonus minutes Hearth wrote down as its own before the add_time_bonus call (fl_added, and the
        # extra time's or the bedtime lift's record) whose answer isn't known yet: {person, device_id, minutes, base
        # (the device's bonus_minutes before), why, lift (a bedtime lift's), at, pending (the call is under way)}. One
        # whose call failed with anything but a refusal, or was cut off, is kept for POSSIBLY_GIVEN_WINDOW: confirmed
        # by the device's bonus rising by the minutes asked (then it's simply Hearth's), else taken out again
        self.fl_pending: list[dict[str, Any]] = []
        # Family Link bonuses of Hearth's given (the call answered) that the device may not show yet: {person,
        # device_id, minutes, base, at}; dropped once shown or after POSSIBLY_GIVEN_WINDOW (own_unshown)
        self.fl_unshown: list[dict[str, Any]] = []
        # Until when Hearth's latest Family Link bonus keeps each device open, by device id: {at, until}. A new bonus
        # replaces the one running (Family Link counts the latest from when it was given), so one that has to last
        # longer is given for all the minutes left, never for the minutes more
        self.fl_reach: dict[str, dict[str, str]] = {}
        # One retry of waiting Family Link extra time at a time (the minute tick and a hold let go): never given twice
        self._retrying = False
        # Nintendo extra playing time Hearth itself added today, by Switch (its Max screentime entity): {"day",
        # "minutes"}. Kept before the call: an extension up to this much is Hearth's own (cancelled before a hold, taken
        # back with its extra time); more than this is a parent's too
        self.sw_added: dict[str, dict[str, Any]] = {}
        household.enforcement.cancel_own_switch_extra = self.cancel_own_switch_extra
        household.enforcement.own_fl_bonus = self.own_bonus
        household.enforcement.own_fl_unshown = self.own_unshown

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        today = dt_util.now().date().isoformat()
        # Yesterday's too: own_bonus counts it on a device that still shows it after midnight
        yesterday = (dt_util.now().date() - timedelta(days=1)).isoformat()
        self.fl_added = {
            person: record
            for person, record in (stored.get("fl_added") or {}).items()
            if isinstance(record, dict) and record.get("day") in (today, yesterday)
        }
        given = {}
        for key, record in (stored.get("given") or {}).items():
            person, sep, why = key.partition("|")
            if sep and isinstance(record, dict) and record.get("day") == today:
                given[(person, why)] = record
        self._given = given
        self.windows = {
            str(key): record
            for key, record in (stored.get("windows") or {}).items()
            if isinstance(record, dict)
            and all(isinstance(record.get(f), int) for f in ("begin", "end", "target", "target_begin"))
            and all(isinstance(record.get(f), str) for f in ("person", "entity_id", "platform", "day"))
            and record.get("weekday") in FS_WEEKDAYS
        }
        self.moved = _recent_moves(stored.get("moved"))
        self.possibly_given = [
            entry
            for entry in stored.get("possibly_given") or []
            if isinstance(entry, dict)
            and all(isinstance(entry.get(f), str) for f in ("person", "why", "platform", "until", "at"))
        ]
        for entry in self.possibly_given:
            # A write under way when Home Assistant stopped or the entry reloaded: cut off, no answer
            if entry.pop("pending", None):
                entry["error"] = entry.get("error") or CUT_OFF
        self.fl_pending = [
            entry
            for entry in stored.get("fl_pending") or []
            if isinstance(entry, dict)
            and all(isinstance(entry.get(f), str) for f in ("person", "device_id", "at"))
            and isinstance(entry.get("minutes"), int)
        ]
        for entry in self.fl_pending:
            entry.pop("pending", None)
        self.fl_unshown = [
            entry
            for entry in stored.get("fl_unshown") or []
            if isinstance(entry, dict)
            and all(isinstance(entry.get(f), str) for f in ("person", "device_id", "at"))
            and isinstance(entry.get("minutes"), int)
        ]
        self.fl_reach = {
            str(device): entry
            for device, entry in (stored.get("fl_reach") or {}).items()
            if isinstance(entry, dict) and all(isinstance(entry.get(f), str) for f in ("at", "until"))
        }
        self.sw_added = {
            str(entity): record
            for entity, record in (stored.get("sw_added") or {}).items()
            if isinstance(record, dict) and record.get("day") == today and isinstance(record.get("minutes"), int)
        }

    def _data(self) -> dict[str, Any]:
        return {
            "fl_added": self.fl_added,
            "given": {f"{p}|{why}": r for (p, why), r in self._given.items()},
            "windows": self.windows,
            "moved": self.moved,
            "possibly_given": self.possibly_given,
            "sw_added": self.sw_added,
            "fl_pending": self.fl_pending,
            "fl_unshown": self.fl_unshown,
            "fl_reach": self.fl_reach,
        }

    def _save(self) -> None:
        self._store.async_delay_save(self._data, 2)

    async def async_flush(self) -> None:
        await self._store.async_save(self._data())

    def own_bonus(self) -> dict[str, float]:
        """The Family Link bonus minutes Hearth itself added today, by device id; and yesterday's on a device that
        still shows them past midnight (a bedtime lift's given late in the evening), never a parent's meanwhile."""
        from . import family_link as fl

        now = dt_util.now()
        today = now.date().isoformat()
        yesterday = (now.date() - timedelta(days=1)).isoformat()
        found: dict[str, float] = {}
        for person, record in self.fl_added.items():
            if record.get("day") == today:
                for device_id, minutes in record.get("devices", {}).items():
                    found[device_id] = found.get(device_id, 0) + minutes
            earlier = record if record.get("day") == yesterday else record.get("before") or {}
            if earlier.get("day") != yesterday or not earlier.get("devices"):
                continue
            child = self.household.family_link_child(person)
            for device in fl.devices(self.hass, child) if child else []:
                device_id = str(device.attributes.get("device_id"))
                minutes = earlier["devices"].get(device_id)
                if minutes and (_number(device.attributes.get("bonus_minutes")) or 0) >= minutes:
                    found[device_id] = found.get(device_id, 0) + minutes
        return found

    def own_unshown(self, person: str) -> dict[str, float]:
        """Hearth's own Family Link bonus minutes a device doesn't show yet, by device id: a call under way, or given
        since the device's last poll (its bonus_minutes not up by them yet). A hold starting meanwhile counts them in
        what the devices show (enforce.py lock_bonus), so they're never a parent's once they show."""
        from . import family_link as fl

        child = self.household.family_link_child(person)
        devices = {str(d.attributes.get("device_id")): d for d in (fl.devices(self.hass, child) if child else [])}
        found: dict[str, float] = {}
        for entry in [*self.fl_pending, *self.fl_unshown]:
            device = devices.get(entry["device_id"]) if entry["person"] == person else None
            if device is None:
                continue
            showing = _number(device.attributes.get("bonus_minutes"))
            minutes, base = int(entry["minutes"]), float(entry.get("base") or 0)
            sent = int(entry.get("sent") or minutes)
            if showing is not None and (showing >= base + minutes or (showing == sent and showing != base)):
                continue  # shown
            found[entry["device_id"]] = found.get(entry["device_id"], 0) + minutes
        return found

    @callback
    def note_own_bonus(self, person: str, device_id: str, minutes: int) -> None:
        """A Family Link bonus Hearth added on a device for another reason than extra time's mirror (a bedtime lift's,
        bedtime_lift.py): Hearth's own today, never read as a parent's."""
        today = dt_util.now().date().isoformat()
        mine = self.fl_added.setdefault(person, {"day": today, "devices": {}})
        if mine.get("day") != today:
            _new_day(mine, today)
        mine["devices"][device_id] = mine["devices"].get(device_id, 0) + minutes
        self._save()

    @callback
    def forget_own_bonus(self, person: str, device_id: str) -> None:
        """The day's bonus on a device was reset: none of it is Hearth's any more."""
        mine = self.fl_added.get(person, {})
        gone = mine.get("devices", {}).pop(device_id, None) is not None
        gone = (mine.get("before") or {}).get("devices", {}).pop(device_id, None) is not None or gone
        if gone:
            self._save()
        self._drop_fl_pending(person, device_id)

    @callback
    def begin_fl_bonus(
        self, person: str, device_id: str, minutes: int, base: float, why: str, record: dict[str, Any] | None = None,
        lift: bool = False, lift_until: str | None = None, sent: int | None = None,
    ) -> dict[str, Any]:
        """Before a Family Link add_time_bonus of Hearth's: its minutes are Hearth's own at once (fl_added, and
        [record]'s devices: the extra time's), so a bonus whose answer is lost or that's cut off (a reload cancels calls
        mid-flight) is still reset by take_back_bonus or device_ended, never a parent's grant in detect(), and a
        bedtime lift's ([lift]) is never read as a parent's by bedtime_lift._bonus_back. [base]: the device's
        bonus_minutes before the call. [sent]: the minutes the call asks for, when it replaces a bonus of Hearth's still
        running ([minutes]: what it adds to that one, own_part). Settled by fl_bonus_settled; the caller saves before the call."""
        day = record["day"] if record is not None else dt_util.now().date().isoformat()
        mine = self.fl_added.setdefault(person, {"day": day, "devices": {}})
        if mine.get("day") != day:
            _new_day(mine, day)
        mine["devices"][device_id] = mine["devices"].get(device_id, 0) + minutes
        if record is not None:
            record["devices"][device_id] = record["devices"].get(device_id, 0) + minutes
        entry = {
            "person": person, "device_id": device_id, "minutes": int(minutes), "sent": int(sent or minutes),
            "base": float(base or 0), "why": why,
            "lift": lift, "lift_until": lift_until, "at": dt_util.utcnow().isoformat(), "pending": True,
        }
        self.fl_pending.append(entry)
        return entry

    @callback
    def fl_bonus_settled(self, entry: dict[str, Any], err: BaseException | None) -> None:
        """A Family Link bonus kept by begin_fl_bonus: given (no [err]) it's simply Hearth's; refused before it went out
        it's taken out again; any other failure, or a call cut off, leaves it Hearth's while it's confirmed
        (async_pending_tick: the device's bonus rising by the minutes asked) for POSSIBLY_GIVEN_WINDOW, then it's taken
        out."""
        if err is None:
            self.fl_pending = [e for e in self.fl_pending if e is not entry]
            # Given: Hearth's until the device shows it (own_unshown), for a hold that starts meanwhile
            self.fl_unshown.append({k: entry[k] for k in ("person", "device_id", "minutes", "sent", "base", "at")})
            self._note_reach(entry["device_id"], int(entry["sent"]))
        elif refused_before_sent(err):
            self.fl_pending = [e for e in self.fl_pending if e is not entry]
            self._take_out_fl_bonus(entry)
        else:
            entry.pop("pending", None)
            entry["error"] = _scrub(str(err) or type(err).__name__)[:200]
        self._save()

    def _note_reach(self, device_id: str, minutes: float) -> None:
        now = dt_util.utcnow()
        self.fl_reach[device_id] = {"at": now.isoformat(), "until": (now + timedelta(minutes=minutes)).isoformat()}

    def own_part(self, device_id: str, minutes: int, left: float) -> int:
        """What a bonus of [minutes] adds to Hearth's own count of a device with [left] of a bonus running: it replaces
        that one, so Hearth's part of it isn't counted twice."""
        return max(1, minutes - int(min(left, self.own_bonus().get(device_id, 0))))

    def is_own_reach(self, device_id: str, showing: float) -> bool:
        """A bonus with [showing] minutes left ends when Hearth's latest one there does (a bonus counts down, so its
        minutes alone don't say whose it is)."""
        until = _when((self.fl_reach.get(device_id) or {}).get("until"))
        return until is not None and abs((until - dt_util.utcnow()).total_seconds() / 60 - showing) <= REACH_SLACK

    def device_extra_covers(self, person: str, device_id: str, minutes: float) -> bool:
        """Extra time on that one Family Link device (a bonus, or a bedtime lift) still runs, at least about [minutes]
        more: a bonus running there isn't over yet."""
        ends = dt_util.now() + timedelta(minutes=minutes - REACH_SLACK)
        return any(
            e.until >= ends and e.kind in (EXTRA_BONUS, EXTRA_BEDTIME)
            for e in self.household.device_extras.of(person, f"fl:{device_id}")
        )

    def _fl_due(self, person: str, device_id: str, want: int, left: float, first: bool) -> bool:
        """Whether a device that should stay open [want] more minutes needs a (new) bonus, with [left] of one running:
        none of Hearth's yet, one about to end, or one that ends too soon because more time was given since. One that's
        gone before its end was taken back by an adult in the Family Link app: not given again ([first]: this extra
        time was never given there, so it's new and is)."""
        reach = self.fl_reach.get(device_id) or {}
        until = _when(reach.get("until"))
        now = dt_util.utcnow()
        if not first and reach.get("stopped"):
            return False
        if until is None or until <= now or (first and left <= 0):
            return left < want
        if until + REACH_SLACK_TIME >= now + timedelta(minutes=want):
            return False
        if left <= 0:
            if not self._fl_unsettled(person, device_id) and until - now > REACH_SLACK_TIME:
                reach["stopped"] = "yes"
                self._save()
            return False
        return until - now <= timedelta(minutes=1) or (
            until + timedelta(minutes=TOP_UP) <= now + timedelta(minutes=want)
        )

    def _take_out_fl_bonus(self, entry: dict[str, Any]) -> None:
        """A Family Link bonus of Hearth's that wasn't given: its minutes come out of what Hearth counts as its own."""
        person, device_id, minutes = entry["person"], entry["device_id"], int(entry["minutes"])
        for devices in (
            self.fl_added.get(person, {}).get("devices"),
            (self._given.get((person, entry.get("why") or "")) or {}).get("devices") if not entry.get("lift") else None,
        ):
            if isinstance(devices, dict) and device_id in devices:
                devices[device_id] -= minutes
                if devices[device_id] <= 0:
                    devices.pop(device_id)
        if entry.get("lift"):
            self.household.bedtime_lift.forget_given(
                person, device_id, int(entry.get("sent") or minutes), entry.get("lift_until"), part=minutes
            )

    def _drop_fl_pending(self, person: str, device_id: str) -> None:
        """The device's bonus was reset: nothing of Hearth's there is left to confirm."""
        kept = [e for e in self.fl_pending if e.get("pending") or (e["person"], e["device_id"]) != (person, device_id)]
        if len(kept) != len(self.fl_pending):
            self.fl_pending = kept
            self._save()

    def _drop_shown_fl_bonuses(self) -> None:
        """Each minute: Hearth's given bonuses a device shows now, or that it never showed within
        POSSIBLY_GIVEN_WINDOW, are no longer waiting to show."""
        if not self.fl_unshown:
            return
        now = dt_util.utcnow()
        waiting = {
            p: self.own_unshown(p) for p in {e["person"] for e in self.fl_unshown}
        }
        kept = [
            e for e in self.fl_unshown
            if waiting[e["person"]].get(e["device_id"])
            and (at := _when(e.get("at"))) is not None and now - at < POSSIBLY_GIVEN_WINDOW
        ]
        if len(kept) != len(self.fl_unshown):
            self.fl_unshown = kept
            self._save()

    def _confirm_fl_bonuses(self) -> None:
        """Each minute: a Family Link bonus whose call failed after it may have gone out, or was cut off
        (fl_pending), is confirmed once the device's bonus shows it (risen by at least the minutes asked, or showing
        just those minutes: Family Link may show the latest bonus only), and stays Hearth's. Nothing shown within
        POSSIBLY_GIVEN_WINDOW: taken out, it wasn't given."""
        from . import family_link as fl

        unsure = [e for e in self.fl_pending if not e.get("pending")]
        if not unsure:
            return
        now = dt_util.utcnow()
        done: list[dict[str, Any]] = []
        for entry in unsure:
            child = self.household.family_link_child(entry["person"])
            device = next(
                (d for d in (fl.devices(self.hass, child) if child else []) if str(d.attributes.get("device_id")) == entry["device_id"]),
                None,
            )
            showing = _number(device.attributes.get("bonus_minutes")) if device is not None else None
            minutes, base = int(entry["minutes"]), float(entry.get("base") or 0)
            sent = int(entry.get("sent") or minutes)
            if showing is not None and (showing >= base + minutes or (showing == sent and showing != base)):
                _LOGGER.info(
                    "Family Link bonus of %s minutes on %s: given although its call failed (%s)",
                    minutes, device.entity_id, entry.get("error"),
                )
                self._note_reach(entry["device_id"], showing)
                done.append(entry)
                continue
            at = _when(entry.get("at"))
            if at is None or now - at >= POSSIBLY_GIVEN_WINDOW:
                _LOGGER.info(
                    "Family Link bonus of %s minutes: the call that failed at %s was not applied (not shown within %d "
                    "minutes)", minutes, _local(entry.get("at")), POSSIBLY_GIVEN_WINDOW.total_seconds() // 60,
                )
                self._take_out_fl_bonus(entry)
                done.append(entry)
        if done:
            self.fl_pending = [e for e in self.fl_pending if not any(e is d for d in done)]
            self._save()

    @callback
    def after_apply(self) -> None:
        """Enforcement just held or let go: what it holds now is watched (and a change already there is seen). Family
        Link extra time that waited for Hearth's own hold is tried again at once (a hold let go for bonus time)."""
        if self.detect():
            self.household.recompute()
        if any(isinstance(r.get(f), dict) for r in self._given.values() for f in ("fl_wait", "sw_wait", "fs_wait")):
            entry_task(self.hass, self.household.hub.entry.entry_id, self._retry_family_link(), "hearth extra time that waited")

    @callback
    def detect(self) -> bool:
        """A parent's changes in their own app become grants (before enforcement brings the holds in step); a grant
        from a Family Link bonus ends when the bonus is over."""
        from . import family_link as fl

        watch: set[str] = set()
        changed = False
        own = self.own_bonus()
        for spec in self.household.enforcement.parent_changes(own, watch):
            _LOGGER.debug("outside change for %s through %s: %s %s", spec["person"], spec["via"], spec["kind"], spec["value"])
            grant, new = self.household.grants.add(
                spec["person"],
                spec["via"],
                spec["kind"],
                spec["value"],
                spec["until"],
                spec["reason"],
                spec["end_with"],
                spec["ends_with"],
            )
            changed = changed or new
            if new:
                _LOGGER.info("%s: %s (%s), Hearth lets go of it", spec["person"], spec["reason"], spec["value"])
                self.household.enforcement.note(
                    f"{spec['via']}|{spec['person']}", parent_grant=grant.id, reason=spec["reason"]
                )
                self.hass.bus.async_fire(EVENT_PARENT_GRANT, grant.view())
                # A parent's change in their own app lifted one of Hearth's holds
                self.household.activity.hold(False, spec["person"], str(spec["value"]), "parent_grant", spec["via"])
        for grant in list(self.household.grants.grants.values()):
            if grant.ends_with != g.WHILE_BONUS:
                continue
            child = self.household.family_link_child(grant.person)
            if child is None:
                continue
            left = 0.0
            for device in fl.devices(self.hass, child):
                watch.add(device.entity_id)
                bonus = fl.bonus_left(self.hass, child, device, watch)
                # The parent's share of what's left: never more than what they gave (the device's bonus today less
                # Hearth's own), whichever part the kid used first
                mine = own.get(str(device.attributes.get("device_id")), 0)
                given = _number(device.attributes.get("bonus_minutes"))
                if given is None:  # an older Family Link: what's left less Hearth's, as before
                    left = max(left, bonus - mine)
                else:
                    left = max(left, min(bonus, max(0.0, given - mine)))
            if left <= 0:
                _LOGGER.info("%s: the Family Link bonus is over, Hearth holds again", grant.person)
                self.household.grants.end(grant.id)
                changed = True
        self.watched = watch
        return changed

    def _enforcer(self, person: str, kind: str):
        return next((e for e in self.household.enforcement.enforcers if e.person == person and e.kind == kind), None)

    def fs_bonus_until(self, person: str, platform: str):
        """When the latest extra time Hearth gave the person on a Family Safety platform today ends (None: none
        given): how Hearth tells its own extra time from a parent's where Family Safety doesn't say."""
        ends = self.fs_bonus_ends(person, platform)
        return max(ends) if ends else None

    def fs_bonus_ends(self, person: str, platform: str) -> list:
        """When each extra time Hearth gave the person on a Family Safety platform today ends: extra time in force
        ending at any of them is Hearth's (an approved request's ends sooner than the bonus mirrored with it, say)."""
        today = dt_util.now().date().isoformat()
        ends = [
            parsed
            for (p, _), record in self._given.items()
            if p == person and record.get("day") == today
            and (parsed := _when((record.get("until") or {}).get(platform))) is not None
        ]
        # A failed write that may yet show is Hearth's too while it's watched: never a parent's grant meanwhile
        ends += [
            parsed
            for entry in self.possibly_given
            if entry["person"] == person and entry["platform"] == platform and (parsed := _when(entry["until"]))
        ]
        return ends

    @callback
    def _possibly_given(self, person: str, why: str, platform: str, until, err: BaseException) -> None:
        self.possibly_given = [
            e for e in self.possibly_given if not (e["person"] == person and e["platform"] == platform)
        ]
        self.possibly_given.append(
            {
                "person": person,
                "why": why,
                "platform": platform,
                "until": dt_util.as_utc(until).isoformat(),
                "error": _scrub(str(err) or type(err).__name__)[:200],
                "at": dt_util.utcnow().isoformat(),
            }
        )
        self._save()

    @callback
    def _intend_given(self, person: str, why: str, platform: str, until) -> dict[str, Any]:
        """Before a Family Safety extra time write (add_time_bonus, a request's approval): possibly given from the
        start (pending while the call is under way), so a write that fails after it went out, or is cut off (a
        settings save reloads the entry and cancels calls mid-flight), is Hearth's own while watched and never a
        parent's grant. Settled by _given_settled; the caller saves it before the call."""
        entry = {
            "person": person,
            "why": why,
            "platform": platform,
            "until": dt_util.as_utc(until).isoformat(),
            "error": CUT_OFF,
            "at": dt_util.utcnow().isoformat(),
            "pending": True,
        }
        self.possibly_given.append(entry)
        return entry

    @callback
    def _given_settled(self, entry: dict[str, Any], err: BaseException | None, refused: bool | None = None) -> None:
        """The answer of a write kept by _intend_given: gone through ([err] None) or refused before it went out
        ([refused], else by the error's kind), it's no longer possibly given; any other failure or a cut-off call
        leaves it watched for POSSIBLY_GIVEN_WINDOW (async_pending_tick), one per person and platform as before."""
        if err is None or (refused if refused is not None else refused_before_sent(err)):
            self.possibly_given = [e for e in self.possibly_given if e is not entry]
        else:
            entry.pop("pending", None)
            entry["error"] = _scrub(str(err) or type(err).__name__)[:200]
            self.possibly_given = [
                e for e in self.possibly_given
                if e is entry or e.get("pending")
                or not (e["person"] == entry["person"] and e["platform"] == entry["platform"])
            ]
            if entry not in self.possibly_given:
                self.possibly_given.append(entry)
        self._save()

    async def fs_request_intend(self, person: str, request_id: str, platform: Any, until) -> list[dict[str, Any]]:
        """Before Hearth approves a Family Safety request (asks.py): the extra time it gives is possibly given from
        the start, on the request's platform (both when it doesn't say; none for a phone's), saved before the call.
        Settled by fs_request_settled."""
        given = str(platform or "").lower()
        named = {"xbox": "Xbox", "windows": "Windows"}.get(given)
        if given and named is None:
            return []
        key = (person, f"ask:{request_id}")
        # The approval's record, so extra time it gave that shows later is adopted as its own (_adopt)
        self._given.setdefault(key, {"day": dt_util.now().date().isoformat(), "devices": {}, "platforms": []})
        entries = [self._intend_given(person, key[1], each, until) for each in ((named,) if named else FS_BONUS_PLATFORMS)]
        await self._store.async_save(self._data())
        return entries

    @callback
    def fs_request_settled(
        self, entries: list[dict[str, Any]], err: BaseException | None, refused: bool | None = None
    ) -> None:
        for entry in entries:
            self._given_settled(entry, err, refused)

    @callback
    def fs_request_approved(
        self, person: str, request_id: str, platform: Any, until, err: BaseException | None = None
    ) -> None:
        """Hearth itself approved a Family Safety request (asks.py: approve_request with the minutes): the extra time
        Microsoft gives for it, ending about [until], is Hearth's own (fs_bonus_until), never a parent's grant, and
        Hearth's hold of that platform is let go while it lasts (_approved_on_platform), as a parent's approval in the
        Family Safety app would. With [err] (a failure no schema refused) the approval may have reached Microsoft all
        the same: watched as possibly given (async_pending_tick), and taken as approved only if it shows. The
        request's platform; both when it doesn't say (then only told apart, nothing let go); none for a phone's."""
        given = str(platform or "").lower()
        named = {"xbox": "Xbox", "windows": "Windows"}.get(given)
        if given and named is None:
            return  # Family Safety gives no extra time there (a phone's: Family Link holds it)
        key = (person, f"ask:{request_id}")
        record = self._given.setdefault(key, {"day": dt_util.now().date().isoformat(), "devices": {}, "platforms": []})
        for each in (named,) if named else FS_BONUS_PLATFORMS:
            if err is None:
                record.setdefault("until", {})[each] = dt_util.as_utc(until).isoformat()
            else:
                self._possibly_given(person, key[1], each, until, err)
        self._save()
        if err is None and named is not None:
            self._approved_on_platform(person, named, until)

    @callback
    def _approved_on_platform(self, person: str, platform: str, until) -> None:
        """A request Hearth approved gives extra time on one Family Safety platform until [until]: Hearth's own extra
        time on that device (device_extra.py), so its hold there is let go meanwhile and comes back after, and Hearth's
        page shows it. Nothing more is written to Family Safety: the approval itself is the extra time, and it replaced
        Hearth's lock there (one override per platform), so the platform isn't held any more (no unlock that could end
        the approved time; locked again once the extra time is over and the hold still wanted)."""
        from .device_extra import BONUS

        held = self.household.enforcement.held.get(f"{FAMILY_SAFETY}|{person}")
        if held is not None:
            held.items.discard(platform)
        now = dt_util.now()
        minutes = max(1, math.ceil((until - now).total_seconds() / 60))
        self.household.device_extras.add(
            person, f"fs:{platform.lower()}", FAMILY_SAFETY, BONUS, ALL, min(until, end_of_day(now)), minutes,
            reason="Family Safety request approved",
        )
        self.household.recompute()

    async def async_pending_tick(self) -> None:
        """Each minute while a Family Safety extra time write failed (self.possibly_given): extra time Family Safety
        now shows on that platform, ending when Hearth asked (within 2 minutes), was applied after all. It's adopted
        as Hearth's own: given for its reason (so it's Hearth's, never a parent's grant, and Hearth's cancel applies),
        and logged as a WARNING to hand the Family Safety maintainer. When its reason ended meanwhile, it's cancelled
        through cancel_time_bonus (which checks what's in force first), as any of Hearth's own. Nothing shows within
        POSSIBLY_GIVEN_WINDOW: dropped, the write wasn't applied. Hearth never sends a blind cancel.

        Also each minute: Family Link extra time that waited for a device in bedtime, School time or Hearth's own
        hold (_give_family_link) is given once the device is free, until the extra time's end."""
        await self._retry_family_link()
        # Family Link bonuses whose call failed or was cut off: confirmed by the device, or taken out
        self._confirm_fl_bonuses()
        self._drop_shown_fl_bonuses()
        if not self.possibly_given:
            return
        now = dt_util.utcnow()
        keep = []
        looked = list(self.possibly_given)
        for entry in looked:
            if entry.get("pending"):
                # Its call is still under way: settled by its answer (_given_settled)
                keep.append(entry)
                continue
            enforcer = self._enforcer(entry["person"], FAMILY_SAFETY)
            until = _when(entry["until"])
            shown = None
            if enforcer is not None and until is not None:
                mine = self.household.enforcement.fs_mine(enforcer, entry["platform"])
                mine["bonus_until"] = until
                state = fs_hold_state(self.hass, enforcer.entity_id, entry["platform"], mine=mine) or {}
                ends = _when(state.get("allow_until") or state.get("override_until"))
                if state.get("override") == FS_ALLOW_UNTIL and ends is not None and abs(ends - until) <= FS_OWN_TOLERANCE:
                    shown = (state, ends)
            if shown is not None:
                await self._adopt(entry, enforcer, *shown)
                continue
            at = _when(entry["at"])
            if at is None or now - at >= POSSIBLY_GIVEN_WINDOW:
                _LOGGER.info(
                    "Family Safety extra time on %s: the write that failed at %s (asked until %s) was not applied "
                    "(none shown within %d minutes)",
                    entry["platform"], _local(entry["at"]), _local(entry["until"]),
                    POSSIBLY_GIVEN_WINDOW.total_seconds() // 60,
                )
                continue
            keep.append(entry)
        done = [e for e in looked if not any(e is k for k in keep)]
        if done:
            # Only those adopted or dropped here go: any written, settled or failed while this ran stay as they are
            self.possibly_given = [e for e in self.possibly_given if not any(e is d for d in done)]
            self._save()

    async def _adopt(self, entry: dict[str, Any], enforcer, state: dict[str, Any], ends) -> None:
        platform = entry["platform"]
        approval = entry["why"].startswith("ask:")
        _LOGGER.warning(
            "Family Safety extra time on %s was applied although its write failed: %s asked for extra "
            "time until %s and failed at %s with \"%s\"; Microsoft showed extra time until %s at %s. A write Microsoft "
            "didn't confirm was applied anyway. Hearth takes it as its own",
            platform, "approve_request" if approval else "add_time_bonus", _local(entry["until"]), _local(entry["at"]),
            entry["error"], dt_util.as_local(ends).isoformat(), dt_util.now().isoformat(timespec="seconds"),
        )
        person = entry["person"]
        key = f"{FAMILY_SAFETY}|{person}"
        record = self._given.get((person, entry["why"]))
        if record is not None:
            if platform not in record["platforms"] and not approval:
                record["platforms"].append(platform)
            record.setdefault("until", {})[platform] = dt_util.as_utc(ends).isoformat()
            if approval:
                # A request Hearth approved after all: its extra time lets Hearth's hold there go while it lasts
                self._approved_on_platform(person, platform, ends)
            elif state.get("source") == FS_FROM_HEARTH:
                # Upstream's extra time replaced any lock (one override per platform): Hearth no longer holds it
                held = self.household.enforcement.held.get(key)
                if held is not None:
                    held.items.discard(platform)
            self.household.enforcement.note(
                key, extra_time={platform: dt_util.as_local(ends).isoformat()}, reason=entry["why"],
                adopted="applied although its write failed",
            )
            self._save()
            return
        # Its reason ended meanwhile: ended as Hearth's own extra time is
        try:
            await self.cancel_family_safety_bonus(enforcer.entity_id, platform)
            self.household.enforcement.note(key, extra_time_cancelled=[platform], adopted="applied although its write failed")
        except Exception as err:  # noqa: BLE001 - it ends when it was set to
            self.household.enforcement.note(key, error=f"Family Safety extra time left to end by itself: {err}"[:200])

    @callback
    def end_grant(self, grant: Grant) -> None:
        """The first-party write that ends a grant early, where there is one."""
        if grant.end_with in (g.END_RESET_BONUS, g.END_CANCEL_BONUS):
            entry_task(self.hass, self.household.hub.entry.entry_id, self._end_write(grant), "hearth grant end")

    async def _end_write(self, grant: Grant) -> None:
        enforcer = self._enforcer(grant.person, grant.via)
        key = f"{grant.via}|{grant.person}"
        try:
            if grant.end_with == g.END_RESET_BONUS:
                pressed = await self._reset_family_link_bonus(grant.person)
                self.household.enforcement.note(key, ended_grant=grant.id, bonus_reset=pressed)
            elif grant.end_with == g.END_CANCEL_BONUS and enforcer is not None:
                await self.cancel_family_safety_bonus(enforcer.entity_id, grant.value)
                self.household.enforcement.note(key, ended_grant=grant.id, cancelled_bonus=grant.value)
        except Exception as err:  # noqa: BLE001 - told on Hearth's page; Hearth's hold comes back regardless
            _LOGGER.warning("Hearth couldn't end %s's grant in the first-party app: %s", grant.person, err)
            self.household.enforcement.note(key, ended_grant=grant.id, error=str(err)[:200])

    async def _reset_family_link_bonus(self, person: str) -> list[str]:
        """Presses Family Link's Reset bonus button of each of the child's devices with a bonus; says which."""
        from . import family_link as fl

        child = self.household.family_link_child(person)
        if child is None:
            return []
        pressed = []
        for device in fl.devices(self.hass, child):
            if not (_number(device.attributes.get("bonus_minutes")) or 0) > 0:
                continue
            await self.reset_bonus(child, device)
            pressed.append(device.entity_id)
        return pressed

    async def reset_bonus(self, child: str, device: Any) -> None:
        """Ends the day's bonus time on one Family Link device: familylink.reset_bonus, else its Reset bonus button.
        Raises when there's neither."""
        from . import family_link as fl

        # What still has to be open there gets its own again (_fl_due)
        self.fl_reach.pop(str(device.attributes.get("device_id")), None)
        if self.hass.services.has_service(FL_DOMAIN, "reset_bonus"):
            await call_service(self.hass,
                FL_DOMAIN, "reset_bonus", {"entity_id": device.entity_id}, blocking=True
            )
            self.household.enforcement.refresh_soon(device.entity_id)
            return
        button = fl.reset_bonus_button(self.hass, child, str(device.attributes.get("device_id")), device.entity_id)
        if button is None:
            raise ValueError(f"Family Link can't reset the bonus of {device.entity_id} (update it)")
        await call_service(self.hass, "button", "press", {"entity_id": button}, blocking=True)
        self.household.enforcement.refresh_soon(device.entity_id)

    # Hearth -> the first-party apps: an adult's "all screen time" opens Google's and Microsoft's own limits too

    @callback
    def mirror_allows(self) -> None:
        """Each recompute: an allow of All screen time not yet passed on gets extra time in Family Link, Family Safety
        and on the Switch, until it ends or midnight, once per allow and person. An allow of another group the Switch is
        held for (Games) gets it on the Switch alone: it opens the whole console there."""
        now = dt_util.now()
        today = now.date().isoformat()
        self._given = {k: v for k, v in self._given.items() if v.get("day") == today}
        for allow in list(self.household.allows.allows.values()):
            if allow.group is None:
                continue
            for person, until in allow.until.items():
                switch_only = allow.group != ALL
                if switch_only and not any(allow.group in e.groups for e in self._switch_enforcers(person)):
                    continue
                key = (person, f"allow:{allow.id}")
                if key in self._given or until <= now or not self._mirrors(person):
                    continue
                self._given[key] = {"day": today, "devices": {}, "platforms": []}
                self._save()
                entry_task(
                    self.hass, self.household.hub.entry.entry_id,
                    self._give_time(person, min(until, end_of_day(now)), key, switch_only=switch_only),
                    "hearth first-party extra time",
                )

    @callback
    def mirror_bonus(self, person: str, had_none: bool = True) -> None:
        """Bonus time given (every grant: hearth.add_time, an approved ask, a chore): Google's and
        Microsoft's own limits get as much as today's time now has left, until midnight at most, wherever they would
        stop the kid sooner, so a phone never locks early (Hearth's own holds stay the real limit). A Switch's own
        limit gets as much as Hearth now lets the Switch run (its groups' time left: _give_nintendo), also when All
        screen time has no limit. [had_none] is kept for older callers and no longer matters."""
        day = self.household.days.get(person)
        state = day.limits.get(ALL) if day else None
        left = state.minutes_left if state else None
        everything = left is not None and left > 0
        switch_left = self._switch_left(person)
        if not self._mirrors(person) or not (everything or (switch_left is not None and switch_left > 0)):
            return
        now = dt_util.now()
        key = (person, f"bonus:{now.isoformat()}")
        self._given[key] = {"day": now.date().isoformat(), "devices": {}, "platforms": []}
        self._save()
        until = min(now + timedelta(minutes=left if everything else switch_left), end_of_day(now))
        entry_task(
            self.hass, self.household.hub.entry.entry_id,
            self._give_time(person, until, key, switch_only=not everything), "hearth first-party extra time",
        )

    @callback
    def take_back_bonus(self, person: str) -> bool:
        """An adult took back the extra time that gave All screen time back (hearth.remove_bonus): what Hearth gave for
        it in Family Link, Family Safety and on the Switch (the latest of today's, mirror_bonus) goes, as when extra
        time on one device ends early (a parent's own bonus there is kept). Says whether there was any."""
        today = dt_util.now().date().isoformat()
        keys = [k for k, v in self._given.items() if k[0] == person and k[1].startswith("bonus:") and v.get("day") == today]
        if not keys:
            return False
        record = self._given.pop(max(keys, key=lambda k: k[1]))
        self._save()
        if record["devices"] or record["platforms"] or record.get("cutoffs") or record.get("switches"):
            entry_task(self.hass, self.household.hub.entry.entry_id, self._take_back(person, record), "hearth extra time back")
        return True

    def _mirrors(self, person: str) -> bool:
        return any(
            e.person == person and e.kind in (FAMILY_LINK, FAMILY_SAFETY, NINTENDO)
            for e in self.household.enforcement.enforcers
        )

    def _switch_enforcers(self, person: str, only: str | None = None) -> list:
        return [
            e for e in self.household.enforcement.enforcers
            if e.person == person and e.kind == NINTENDO and (only is None or e.entity_id == only)
        ]

    def _switch_left(self, person: str, only: str | None = None) -> float | None:
        """How long Hearth lets the person's Switch run now: the fewest minutes left of the groups it's held for
        (None when none of them has a limit)."""
        day = self.household.days.get(person)
        if day is None:
            return None
        lefts = [
            state.minutes_left
            for group in {g for e in self._switch_enforcers(person, only) for g in e.groups}
            if (state := day.limits.get(group)) is not None and state.minutes_left is not None
        ]
        return min(lefts) if lefts else None

    async def _give_time(
        self, person: str, until, key: tuple[str, str], fl_device: str | None = None, platform: str | None = None,
        switch: str | None = None, switch_only: bool = False, bedtime: bool = False,
    ) -> None:
        """[fl_device], [platform] or [switch]: only that Family Link device, Family Safety platform or Switch (extra
        time on one device, device_extra.py); none: every one that would block ([switch_only]: the Switches alone).
        [bedtime]: a bedtime lift on that one device (device_extra.py): the Family Link device's bedtime opened, the
        platform's allowed hours moved, and nothing else."""
        now = dt_util.now()
        minutes = math.ceil((until - now).total_seconds() / 60)
        if minutes <= 0:
            return
        record = self._given[key]
        try:
            if platform is None and switch is None and not switch_only:
                waiting = await self._give_family_link(person, minutes, key[1], record, only=fl_device, bedtime=bedtime)
                if waiting:
                    record["fl_wait"] = {"until": dt_util.as_utc(until).isoformat(), "only": fl_device}
                    if bedtime:
                        record["fl_wait"]["bedtime"] = True
                else:
                    record.pop("fl_wait", None)
            if fl_device is None and switch is None and not switch_only:
                if await self._give_family_safety(person, until, minutes, key[1], record, only=platform, bedtime=bedtime):
                    record["fs_wait"] = {"until": dt_util.as_utc(until).isoformat(), "only": platform}
                else:
                    record.pop("fs_wait", None)
            if fl_device is None and platform is None and not bedtime:
                if await self._give_switches(person, until, key[1], record, only=switch):
                    record["sw_wait"] = {"until": dt_util.as_utc(until).isoformat(), "only": switch}
                else:
                    record.pop("sw_wait", None)
        finally:
            self._save()

    @callback
    def give_device(
        self, person: str, extra_id: str, until, fl_device: str | None, platform: str | None,
        switch: str | None = None, bedtime: bool = False, past_bedtime: bool = False,
    ) -> None:
        """Extra time on one Family Link device, Family Safety platform or Switch (hearth.add_bonus or hearth.allow with
        a device), until [until]; [bedtime]: bedtime lifted there (hearth.allow with bedtime);
        [past_bedtime]: a bonus given in bedtime, which opens the Family Link device past it."""
        key = (person, f"device:{extra_id}")
        self._given[key] = {"day": dt_util.now().date().isoformat(), "devices": {}, "platforms": []}
        if past_bedtime:
            self._given[key]["past_bedtime"] = True
        self._save()
        entry_task(
            self.hass, self.household.hub.entry.entry_id,
            self._give_time(person, until, key, fl_device, platform, switch, bedtime=bedtime),
            "hearth extra time on one device",
        )

    @callback
    def device_ended(self, person: str, extra_id: str) -> None:
        """Extra time on one device ended early: what Hearth gave for it in Family Link, Family Safety or on the Switch
        goes."""
        record = self._given.pop((person, f"device:{extra_id}"), None)
        self._save()
        if record and (record["devices"] or record["platforms"] or record.get("cutoffs") or record.get("switches")):
            entry_task(self.hass, self.household.hub.entry.entry_id, self._take_back(person, record), "hearth extra time on one device back")

    async def _give_family_link(
        self, person: str, minutes: int, why: str, record: dict[str, Any], only: str | None = None,
        bedtime: bool = False,
    ) -> bool:
        """A today-only Family Link bonus on each of the child's devices whose own daily limit would block within
        [minutes] (a device with no limit gets none). Says whether a device had to wait.

        A Family Link bonus opens the device whatever holds it: bedtime and School time included (bedtime_lift.py
        uses that on purpose), and Hearth's own hold of the devices (a daily limit of 0). Extra time never lifts
        those, so a device in bedtime or School time, or every device while Hearth holds them, waits: given later
        (async_pending_tick) once free. An older Hearth's day-off bonus at 00:05 once opened every phone in the middle
        of the night.

        [bedtime]: a bedtime lift on the one device [only] (device_extra.py): its bonus is what opens bedtime there, so
        it's given once the device is in bedtime (Family Link's own, or Hearth's Sleep hold of the devices), for the
        lift's minutes but never more than All screen time has left; it waits while School time, a pause or daily
        time running out holds the device (a lift lifts bedtime, nothing else).

        A bonus on the one device [only] given in bedtime ([record]'s past_bedtime) opens it past bedtime for all its
        minutes, daily time or not; School time and a pause still hold it. Both are looked at each minute until their
        end: more daily time, or a bonus reset with another extra time, gives the device the rest (_fl_due)."""
        from . import family_link as fl
        from .enforce import WHY_BUDGET, WHY_SCHEDULE
        from .pause import pause_of

        child = self.household.family_link_child(person)
        if child is None:
            return False
        if not self.hass.services.has_service(FL_DOMAIN, "add_time_bonus"):
            return True  # Family Link not there (yet): waits, given once it is, until the extra time's end
        held = self.household.enforcement.held.get(f"{FAMILY_LINK}|{person}")
        hearth_holds = bool(held and DEVICES in held.items)
        why_held = self.household.enforcement._why.get(f"{FAMILY_LINK}|{person}", {}).get(DEVICES)
        # Daily time alone holds the devices: extra time on one device may go past it
        budget_hold = hearth_holds and why_held == WHY_BUDGET and self.household.schedule_lock(person) in (None, "bedtime")
        past = only is not None and bool(record.get("past_bedtime"))
        # While bedtime is lifted for the person, a bonus never runs past the lift's end: it would open bedtime then
        lifted = self.household.bedtime_lift.until(person) if not (bedtime or past) else None
        if lifted is not None:
            minutes = min(minutes, math.ceil((lifted - dt_util.now()).total_seconds() / 60))
        added: dict[str, int] = {}
        error = None
        waiting = False
        for device in fl.devices(self.hass, child):
            info = fl.device_limit(self.hass, child, device)
            if only is not None and info["device_id"] != only:
                continue
            left = info["minutes_left"]
            running = fl.bonus_left(self.hass, child, device)
            if bedtime or past:
                sleep_hold = hearth_holds and why_held == WHY_SCHEDULE
                cap = None if past else self._all_left(person)
                # In a bedtime a person's own lift opened meanwhile too: the device goes on when that one ends
                in_bed = (
                    device.attributes.get("bedtime_active")
                    or sleep_hold
                    or self.household.bedtime_lift.until(person) is not None
                )
                waiting = True  # looked at again each minute, until its end
                if (
                    device.attributes.get("school_time_active")
                    or pause_of(self.hass, person) is not None
                    or (hearth_holds and not sleep_hold and not (past and budget_hold))
                    or (bedtime and not in_bed)
                    or (cap is not None and cap < 1)
                ):
                    continue
                bonus = max(1, min(1440, minutes, *([math.floor(cap)] if cap is not None else [])))
                if not self._fl_due(
                    person, info["device_id"], bonus, running, first=not record["devices"].get(info["device_id"])
                ):
                    continue
            elif left is None or left >= minutes:
                waiting = waiting or lifted is not None  # looked at again once bedtime isn't lifted
                continue
            elif lifted is not None and running >= minutes - REACH_SLACK:
                waiting = True  # the lift's own bonus keeps it open
                continue
            elif (
                (hearth_holds and not (only is not None and budget_hold))
                or device.attributes.get("bedtime_active")
                or device.attributes.get("school_time_active")
            ):
                waiting = True
                continue
            else:
                # A bonus running is replaced by the new one, which then lasts all the minutes
                bonus = max(1, min(1440, minutes - (0 if running > 0 else max(0, left))))
            if self._fl_unsettled(person, info["device_id"]):
                # A bonus of Hearth's there failed unsure or doesn't show yet: never a second one on top; tried again
                # once it's confirmed (then the device's minutes cover it) or taken out
                waiting = True
                continue
            # Hearth's own before the call (saved): one whose answer is lost or that's cut off is still reset when the
            # extra time is taken back, never a parent's grant (begin_fl_bonus)
            intent = self.begin_fl_bonus(
                person, info["device_id"], self.own_part(info["device_id"], bonus, running),
                _number(device.attributes.get("bonus_minutes")) or 0, why, record, sent=bonus,
            )
            await self._store.async_save(self._data())
            try:
                await call_service(self.hass,
                    FL_DOMAIN, "add_time_bonus", {"entity_id": device.entity_id, "bonus_minutes": bonus}, blocking=True
                )
            except BaseException as err:  # a reload cutting the call off (CancelledError) too
                self.fl_bonus_settled(intent, err)
                if not isinstance(err, Exception):
                    raise
                # Shown on Hearth's page; Hearth's own holds are let go anyway
                _LOGGER.warning("Hearth couldn't add Family Link bonus time on %s: %s", device.entity_id, err)
                error = str(err)[:200]
                # Tried again (a schema's refusal never would pass): one that may have gone out only after it's settled
                waiting = waiting or not isinstance(err, (vol.Invalid, ServiceValidationError))
                continue
            self.fl_bonus_settled(intent, None)
            self.household.enforcement.refresh_soon(device.entity_id)
            added[info["device"]] = bonus
        if added or error:
            self.household.enforcement.note(f"{FAMILY_LINK}|{person}", bonus_added=added, reason=why, error=error)
        return waiting

    def _fl_unsettled(self, person: str, device_id: str) -> bool:
        """A Family Link bonus of Hearth's on the device whose call is under way, failed unsure (fl_pending), or went
        through but the device doesn't show yet (fl_unshown)."""
        return any(
            e.get("person") == person and e.get("device_id") == device_id for e in (*self.fl_pending, *self.fl_unshown)
        )

    async def _retry_family_link(self) -> None:
        """Family Link extra time that waited (_give_family_link): given now to the devices that are free, the rest
        wait on, until the extra time's end (then dropped)."""
        if self._retrying:
            return
        self._retrying = True
        try:
            await self._retry_waiting()
        finally:
            self._retrying = False

    async def _retry_waiting(self) -> None:
        now = dt_util.now()
        today = now.date().isoformat()
        for key, record in list(self._given.items()):
            for field in ("fl_wait", "sw_wait", "fs_wait"):
                wait = record.get(field)
                if not isinstance(wait, dict):
                    continue
                until = _when(wait.get("until"))
                if record.get("day") != today or until is None or until <= now:
                    record.pop(field, None)
                    self._save()
                    continue
                minutes = math.ceil((until - now).total_seconds() / 60)
                try:
                    if field == "fl_wait":
                        waiting = await self._give_family_link(
                            key[0], minutes, key[1], record, only=wait.get("only"), bedtime=bool(wait.get("bedtime"))
                        )
                    elif field == "fs_wait":
                        waiting = await self._give_family_safety(
                            key[0], until, minutes, key[1], record, only=wait.get("only"), retry=True
                        )
                    else:
                        waiting = await self._give_switches(key[0], until, key[1], record, only=wait.get("only"))
                except Exception as err:  # noqa: BLE001 - tried again next minute
                    _LOGGER.warning("Hearth couldn't give extra time that waited (tried again next minute): %s", err)
                    continue
                if self._given.get(key) is not record:
                    break  # taken back meanwhile
                if not waiting:
                    record.pop(field, None)
                self._save()

    def _all_left(self, person: str) -> float | None:
        day = self.household.days.get(person)
        state = day.limits.get(ALL) if day else None
        return state.minutes_left if state else None

    # The Switch: Nintendo's extra playing time where its own limit would stop the kid sooner than Hearth

    def _switch_held(self, entity_id: str) -> bool:
        """Hearth holds the Switch now (for anyone sharing it), or is changing its hold."""
        from .enforce import SWITCH

        enforcement = self.household.enforcement
        return enforcement.switch_hold(entity_id) is not None or enforcement.switch_quiet(entity_id) or any(
            key.startswith(f"{NINTENDO}|") and held.entity_id == entity_id and SWITCH in held.items
            for key, held in enforcement.held.items()
        )

    def _switch_row(self, person: str, entity_id: str) -> dict[str, Any] | None:
        from .nintendo import switches

        return next((r for r in switches(self.household, person) if r["target"] == f"nintendo:{entity_id}"), None)

    def _switch_can_cancel(self, row: dict[str, Any]) -> bool:
        from .nintendo import CANCEL_BONUS, CANCEL_BUTTON
        from .enforce import NINTENDO_DOMAIN

        return self.hass.services.has_service(NINTENDO_DOMAIN, CANCEL_BONUS) or bool(row["entities"].get(CANCEL_BUTTON))

    def _sw_mine(self, entity_id: str) -> int:
        record = self.sw_added.get(entity_id)
        return int(record["minutes"]) if record and record.get("day") == dt_util.now().date().isoformat() else 0

    async def _give_switches(
        self, person: str, until, why: str, record: dict[str, Any], only: str | None = None
    ) -> bool:
        """Nintendo's extra playing time (add_bonus_time) on each Switch Hearth holds for the person ([only]: that one)
        whose own limit would stop it before Hearth does: as much as the limit falls short, Nintendo's 5 minutes at
        least, the installed integration's most at most. Says whether a Switch had to wait.

        Extra playing time opens the Switch whatever holds it, and while it runs the Switch refuses a new limit (so
        Hearth couldn't hold it): it's given only where Hearth can cancel it again (cancel_bonus_time, or the Cancel
        extra playing time button), and waits while Hearth holds the Switch (a pause, Sleep, another kid on a shared
        one). Hearth cancels its own before it holds the Switch again (cancel_own_switch_extra). Nintendo moves the
        Switch's bedtime alarm for extra time that runs into it, so it never runs past the alarm, and waits while the
        Switch is in its bedtime. Kept as Hearth's before the call (sw_added): a parent's on top is theirs."""
        from . import nintendo
        from .enforce import NINTENDO_DOMAIN

        if not self.hass.services.has_service(NINTENDO_DOMAIN, nintendo.ADD_BONUS):
            return False
        caps = nintendo.capabilities(self.hass)
        now = dt_util.now()
        today = now.date().isoformat()
        waiting = False
        for enforcer in self._switch_enforcers(person, only):
            entity_id = enforcer.entity_id
            row = self._switch_row(person, entity_id)
            if row is None or row["limit_minutes"] is None or not caps["add_bonus"]:
                continue  # no limit of its own: nothing stops it
            minutes = math.ceil((until - now).total_seconds() / 60)
            if not why.startswith(("allow:", "device:")):
                # Bonus time: as long as Hearth lets the Switch run now
                hearth = self._switch_left(person, entity_id)
                if hearth is not None:
                    minutes = min(minutes, math.ceil(hearth))
            bed = _switch_to_bedtime(self.hass, row, now)
            if bed == 0:
                waiting = True
                continue
            if bed is not None:
                minutes = min(minutes, bed)
            left = row["minutes_left"]
            if left is None or minutes <= 0 or left >= minutes:
                continue
            if self._switch_held(entity_id):
                waiting = True
                continue
            key = enforcer.key
            if not self._switch_can_cancel(row):
                self.household.enforcement.note(
                    key, error="No Nintendo extra time given: the Nintendo integration can't cancel it (update it)"
                )
                continue
            bonus = max(nintendo.BONUS_MIN, minutes - max(0, left))
            if caps["bonus_max"] is not None:
                bonus = min(bonus, caps["bonus_max"])
            if bed is not None and bonus > bed:
                continue  # Nintendo's least would run into the Switch's bedtime
            data = {"device_id": row["device_id"], "bonus_time": bonus}
            # Hearth's before the call: one whose answer was lost is still Hearth's
            given = record.setdefault("switches", {})
            given[entity_id] = given.get(entity_id, 0) + bonus
            record["sw_until"] = dt_util.as_utc(until).isoformat()
            mine = self.sw_added.get(entity_id)
            if mine is None or mine.get("day") != today:
                mine = self.sw_added[entity_id] = {"day": today, "minutes": 0}
            mine["minutes"] += bonus
            await self._store.async_save(self._data())
            try:
                await call_service(
                    self.hass, NINTENDO_DOMAIN, nintendo.ADD_BONUS, data, blocking=True, person=person, why=why,
                )
            except (vol.Invalid, ServiceValidationError) as err:
                # Refused: never applied
                given[entity_id] -= bonus
                if not given[entity_id]:
                    given.pop(entity_id)
                mine["minutes"] -= bonus
                self._save()
                self.household.enforcement.note(key, error=f"Nintendo extra time not given: {err}"[:200], reason=why)
                continue
            except Exception as err:  # noqa: BLE001 - shown; it may have been applied all the same
                self.household.enforcement.note(key, error=f"Nintendo extra time not given: {err}"[:200], reason=why)
                continue
            self.household.enforcement.refresh_soon(entity_id)
            self.household.enforcement.note(key, extra_time={row["name"]: bonus}, reason=why)
            if self._switch_held(entity_id):
                # Held meanwhile: Hearth's own extra time mustn't open it
                await self.cancel_own_switch_extra(entity_id)
        return waiting

    async def cancel_own_switch_extra(self, entity_id: str) -> bool:
        """Before Hearth holds a Switch whose extra playing time is running (enforce.py): when that extra time is
        Hearth's own (no more than it added today), it's cancelled, and the extra time it was for waits to be given
        again once the hold is let go. False when it's a parent's (theirs stays: the hold waits) or can't be
        cancelled."""
        mine = self._sw_mine(entity_id)
        extended = self._switch_extended_minutes(entity_id)
        if mine <= 0 or not extended or extended < 0 or extended > mine:
            return False
        person = next((e.person for e in self.household.enforcement.enforcers if e.entity_id == entity_id), None)
        row = self._switch_row(person, entity_id) if person else None
        if row is None:
            return False
        try:
            await self._cancel_switch(row)
        except Exception as err:  # noqa: BLE001 - the hold says it's waiting
            _LOGGER.info("Hearth couldn't cancel its own Nintendo extra time on %s: %s", entity_id, err)
            return False
        self.sw_added.pop(entity_id, None)
        now = dt_util.now()
        for (p, _why), record in self._given.items():
            if entity_id in (record.get("switches") or {}):
                record["switches"].pop(entity_id)
                until = _when(record.get("sw_until"))
                if until is not None and until > now:
                    record["sw_wait"] = {"until": record["sw_until"], "only": entity_id}
        self._save()
        return True

    def _switch_extended_minutes(self, entity_id: str) -> float | None:
        """The Switch's extra playing time today as its sensor says (-1: unlimited; 0: none), None unread."""
        from .nintendo import EXTRA

        extended = self.household.enforcement._switch_entity(entity_id, "sensor", EXTRA)
        state = self.hass.states.get(extended) if extended else None
        if state is None:
            return None
        if state.state in ("unknown", "unavailable", ""):
            return 0.0  # the integration shows no extra playing time as unavailable
        return _number(state.state)

    async def _cancel_switch(self, row: dict[str, Any]) -> None:
        from .nintendo import CANCEL_BONUS, CANCEL_BUTTON
        from .enforce import NINTENDO_DOMAIN

        if self.hass.services.has_service(NINTENDO_DOMAIN, CANCEL_BONUS):
            await call_service(self.hass, NINTENDO_DOMAIN, CANCEL_BONUS, {"device_id": row["device_id"]}, blocking=True)
        elif button := row["entities"].get(CANCEL_BUTTON):
            await call_service(self.hass, "button", "press", {"entity_id": button}, blocking=True)
        else:
            raise ValueError("The Nintendo integration can't cancel extra playing time (update it)")
        self.household.enforcement.refresh_soon(row["entities"].get("today_max_screentime"))

    async def _take_back_switches(self, person: str, record: dict[str, Any]) -> None:
        """The extra time ended early: Hearth's own extra playing time on each Switch it gave some on is cancelled,
        unless a parent's came on top (the Switch shows more than Hearth added today) or another of Hearth's extra
        times still needs it."""
        now = dt_util.now()
        for entity_id in list(record.get("switches") or {}):
            enforcer = next((e for e in self._switch_enforcers(person, entity_id)), None)
            key = enforcer.key if enforcer else f"{NINTENDO}|{person}|{entity_id}"
            others = [
                r for r in self._given.values()
                if r is not record and entity_id in (r.get("switches") or {})
                and (_when(r.get("sw_until")) or now) > now
            ]
            if others:
                continue
            extended = self._switch_extended_minutes(entity_id)
            if extended is not None and (extended < 0 or extended > self._sw_mine(entity_id)):
                self.household.enforcement.note(key, extra_time_kept=[entity_id])
                continue
            row = self._switch_row(person, entity_id)
            try:
                if row is None:
                    raise ValueError(f"{entity_id} isn't found")
                await self._cancel_switch(row)
            except Exception as err:  # noqa: BLE001 - it lapses at midnight; Hearth's hold stays the real limit
                self.household.enforcement.note(key, error=f"Nintendo extra time left to lapse at midnight: {err}"[:200])
                continue
            self.sw_added.pop(entity_id, None)
            self._save()
            self.household.enforcement.note(key, extra_time_cancelled=[entity_id])

    async def _give_family_safety(
        self, person: str, until, minutes: int, why: str, record: dict[str, Any], only: str | None = None,
        bedtime: bool = False, retry: bool = False,
    ) -> bool:
        """Family Safety extra time (its experimental add_time_bonus) on the enforcer's platforms (Xbox, and Windows
        where the installed Family Safety takes it) whose allowance would block within [minutes]; [only]: that one
        platform, held by Hearth or not. Extra time replaces Hearth's own lock there; when Family Safety lets go of
        that lock for good (fs_hold_released), Hearth no longer holds the platform. A failure says Family Safety's
        extra time is unavailable. Says whether a platform waits: tried again each minute ([retry]: only the extra time,
        never on a platform given it already) while Family Safety's add_time_bonus isn't there or its call failed (one
        that may have gone out once it's no longer possibly given), until the extra time's end; a schema's refusal
        isn't tried again. Extra time that runs past the platform's
        allowed hours today moves today's end of them too (_fs_move_cutoff): Microsoft's extra time doesn't lift them.
        [bedtime]: a bedtime lift on that platform: only its allowed hours are moved (its daily allowance still
        counts)."""
        enforcer = self._enforcer(person, FAMILY_SAFETY)
        if enforcer is None:
            return False
        given: dict[str, Any] = {}
        moved: dict[str, str] = {}
        error = None
        waiting = False
        bonus = self.hass.services.has_service(FS_DOMAIN, "add_time_bonus")
        for platform in (only,) if only is not None else enforcer.platforms:
            # Family Safety gives extra time on the Xbox and (a newer one) on Windows, never on Mobile
            if platform not in FS_BONUS_PLATFORMS:
                continue
            if retry and platform in record["platforms"]:
                continue
            try:
                if not retry and (
                    end := await self._fs_move_cutoff(person, enforcer.entity_id, platform, until, record, why)
                ):
                    moved[platform] = end
            except Exception as err:  # noqa: BLE001 - its extra time, and the other platform's, still go on
                _LOGGER.info("Family Safety's allowed hours on %s for %s not moved: %s", platform, person, err)
                error = f"Family Safety's allowed hours not moved: {err}"[:200]
            if bedtime:
                continue
            if not bonus or self._fs_unsettled(person, platform):
                waiting = True  # not there (yet), or a write of Hearth's there still possibly given
                continue
            if not self._fs_would_block(enforcer, platform, minutes):
                continue
            data = {
                **_fs_target(enforcer.entity_id),
                "platform": platform,
                "until": dt_util.as_local(until).replace(tzinfo=None, microsecond=0).isoformat(),
            }
            # Extra time replaces Hearth's own lock (Family Safety puts it back when the time ends), never a parent's
            hold = self.household.enforcement.fs_state(enforcer, platform)
            if hold and hold.get("hold") in (FS_HOLD_OURS, FS_HOLD_BONUS_OURS):
                data["replace_lock"] = True
            if platform != "Xbox" and not fs_accepts(self.hass, "add_time_bonus", data):
                # A Family Safety without Windows extra time (upstream's is Xbox only): skipped quietly
                _LOGGER.debug("Family Safety gives no extra time on %s; skipped for %s", platform, person)
                continue
            # Possibly given before the call, saved: a write cut off (a reload) or failing after it went out may be in
            # force all the same, and is Hearth's own while watched (async_pending_tick), never cancelled blind
            intent = self._intend_given(person, why, platform, until)
            await self._store.async_save(self._data())
            try:
                response = await call_service(self.hass,
                    FS_DOMAIN,
                    "add_time_bonus",
                    data,
                    blocking=True,
                    return_response=self.household.enforcement._responds(FS_DOMAIN, "add_time_bonus"),
                    person=person,
                    why=why,
                )
            except BaseException as err:  # a reload cutting the call off (CancelledError) too
                # Refused before it went out (a schema, no such action): not given. Anything else stays possibly given
                self._given_settled(intent, err)
                if not isinstance(err, Exception):
                    raise
                # Provider errors are plain Exceptions too: the next platform goes on
                _LOGGER.info("Family Safety extra time on %s for %s unavailable: %s", platform, person, err)
                error = f"Family Safety extra time unavailable: {err}"[:200]
                waiting = waiting or not isinstance(err, (vol.Invalid, ServiceValidationError))
                continue
            self._given_settled(intent, None)
            self.household.enforcement.refresh_soon(enforcer.entity_id)
            given[platform] = (
                response.get("applied_until") or response.get("until") if isinstance(response, dict) else None
            )
            if platform not in record["platforms"]:
                record["platforms"].append(platform)
            # When it ends, as Family Safety took it: Hearth's own extra time, not a parent's (fs_derived_hold)
            ends = _when(given[platform]) or until
            record.setdefault("until", {})[platform] = dt_util.as_utc(ends).isoformat()
            if fs_hold_released(response):
                held = self.household.enforcement.held.get(f"{FAMILY_SAFETY}|{person}")
                if held is not None:
                    held.items.discard(platform)
        if given or moved or error:
            self.household.enforcement.note(
                f"{FAMILY_SAFETY}|{person}", extra_time=given, allowed_until=moved, reason=why, error=error
            )
        return waiting

    def _cutoff_elsewhere(self, person: str, platform: str, record: dict[str, Any]) -> dict[str, Any] | None:
        """Another extra time of the person's today that moved the platform's allowed hours (its kept window)."""
        return next(
            (
                r["cutoffs"][platform]
                for (p, _), r in self._given.items()
                if p == person and r is not record and platform in (r.get("cutoffs") or {})
            ),
            None,
        )

    def _fs_unsettled(self, person: str, platform: str) -> bool:
        """A Family Safety extra time write of Hearth's on the platform still possibly given (under way or watched)."""
        return any(e.get("person") == person and e.get("platform") == platform for e in self.possibly_given)

    async def _fs_move_cutoff(
        self, person: str, entity_id: str, platform: str, until, record: dict[str, Any], why: str | None = None
    ) -> str | None:
        """Extra time that runs past the end of the platform's allowed hours today moves that end to cover it. Allowed
        hours go by half hours, so the end is rounded up to the next one. Only a day with one allowed window (two
        would be merged into one); the Xbox's goes through the Xbox Family Settings sign-in.

        A Family Safety that takes today_only (set_screentime_intervals) puts the day back itself at midnight. One that
        doesn't (upstream's) gets this weekday's setting (day_of_week), and Hearth puts the window back itself after
        midnight (self.windows, async_windows_tick): recorded before the write, so a restart or a missed midnight still
        knows it. Not on Windows while Family Safety keeps a saved schedule (its account lock, or limits off without
        the app's switch): it writes every change of a day into that restore point too, so Hearth's window would come
        back with it for good (fs_saved_schedule).

        The window from before any extra time moved it is kept in [record] to be put back when the extra time ends
        early (_put_back_cutoffs). The new end ("HH:MM"), or None."""
        window = fs_allowed_window(self.hass, entity_id, platform)
        if window is None:
            return None
        begin, end = window
        now = dt_util.now()
        local = dt_util.as_local(until)
        if local.date() != now.date():
            wanted = MINUTES_A_DAY  # until midnight
        else:
            wanted = local.hour * 60 + local.minute + (1 if local.second or local.microsecond else 0)
        wanted = min(MINUTES_A_DAY, math.ceil(wanted / 30) * 30)
        if wanted <= end:
            return None
        weekday = None
        data = _fs_window_data(entity_id, platform, begin, wanted)
        if not fs_accepts(self.hass, SET_INTERVALS, data):
            weekday = fs_weekday(now)
            data = _fs_window_data(entity_id, platform, begin, wanted, weekday)
            if not fs_accepts(self.hass, SET_INTERVALS, data):
                _LOGGER.debug("Family Safety can't move today's allowed hours on %s; skipped for %s", platform, person)
                return None
            if platform == "Windows" and fs_saved_schedule(self.hass, entity_id):
                raise HomeAssistantError(
                    "Family Safety keeps a saved schedule (its account lock or limits off), which would keep the change"
                )
        before = self._cutoff_elsewhere(person, platform, record) or {"begin": begin, "end": end}
        # Known as Hearth's before the write, and for the rest of the day: a second extra time moves the end again,
        # and one that ended early may leave it (a put back that failed, or another extra time still needs it)
        self.moved = _recent_moves(self.moved)
        self.moved.append(
            {"person": person, "platform": platform, "day": now.date().isoformat(), "weekday": fs_weekday(now),
             "begin": int(begin), "end": int(wanted)}
        )
        await self._store.async_save(self._data())
        key = was = None
        if weekday is not None:
            key, was = await self._window_begin(person, entity_id, platform, weekday, before, begin, wanted)
        try:
            await call_service(self.hass, FS_DOMAIN, SET_INTERVALS, data, blocking=True, person=person, why=why)
        except Exception:
            if was is not None:
                # The earlier move is still what's there: its record stands (a first move's stays unwritten:
                # Hearth's only if it's found to have landed after all)
                self.windows[key] = was
                self._save()
            raise
        if key is not None:
            self.windows[key]["written_at"] = dt_util.utcnow().isoformat()
        self.household.enforcement.refresh_soon(entity_id)
        cut = {"begin": before["begin"], "end": before["end"], "set": wanted}
        if weekday is not None:
            cut["weekday"] = weekday
        record.setdefault("cutoffs", {})[platform] = cut
        self._save()
        return _hhmm(wanted)

    def cutoff_today(self, person: str, platform: str) -> dict[str, Any] | None:
        """Read only, for bedtime sync: extra time of the person's today that moved the platform's allowed hours ({begin,
        end, set}), or None."""
        today = dt_util.now().date().isoformat()
        return next(
            (
                r["cutoffs"][platform]
                for (p, _), r in self._given.items()
                if p == person and r.get("day") == today and platform in (r.get("cutoffs") or {})
            ),
            None,
        )

    def settle_moves(self, person: str, platform: str, weekday: str, reading: Any, now: Any) -> None:
        """Bedtime sync read [weekday]'s allowed hours on a later day than a move of it: a move that doesn't show there
        any more is settled (put back, by Microsoft's today_only or by Hearth), and forgotten after yesterday."""
        if reading is None:
            return
        today = now.date().isoformat()
        changed = False
        for move in self.moved:
            if (
                move["person"] == person and move["platform"] == platform and move["weekday"] == weekday
                and move["day"] < today and not move.get("settled")
                and (_hhmm(move["begin"]), _hhmm(move["end"])) != tuple(reading)
            ):
                move["settled"] = True
                changed = True
        if changed:
            self._save()

    def moved_windows(self, person: str, platform: str) -> list[dict[str, Any]]:
        """Read only, for bedtime sync: the allowed hours of the person's platform that Hearth itself wrote for extra
        time today and yesterday ({day, weekday, begin, end}), every one of them, also once the extra time is over."""
        return [m for m in _recent_moves(self.moved) if m["person"] == person and m["platform"] == platform]

    async def async_set_window_today(self, person: str, entity_id: str, platform: str, begin: int, end: int) -> str:
        """Bedtime sync's today write of a platform's allowed hours (begin, end minutes; 1440 midnight): today only on a
        Family Safety that takes today_only, else this weekday's setting, recorded in self.windows to be put back after
        midnight (async_windows_tick), as _fs_move_cutoff does. Not on Windows while Family Safety keeps a saved
        schedule (raises). "today_only" or "weekday"."""
        data = _fs_window_data(entity_id, platform, begin, end)
        if fs_accepts(self.hass, SET_INTERVALS, data):
            await call_service(self.hass, FS_DOMAIN, SET_INTERVALS, data, blocking=True, person=person, why="bedtime_sync")
            self.household.enforcement.refresh_soon(entity_id)
            return "today_only"
        weekday = fs_weekday(dt_util.now())
        data = _fs_window_data(entity_id, platform, begin, end, weekday)
        if not fs_accepts(self.hass, SET_INTERVALS, data):
            raise vol.Invalid("Family Safety takes no allowed hours for this day")
        if platform == "Windows" and fs_saved_schedule(self.hass, entity_id):
            raise HomeAssistantError(
                "Family Safety keeps a saved schedule (its account lock or limits off), which would keep the change"
            )
        now_window = fs_allowed_window(self.hass, entity_id, platform) or (begin, end)
        key, was = await self._window_begin(
            person, entity_id, platform, weekday, {"begin": now_window[0], "end": now_window[1]}, begin, end
        )
        try:
            await call_service(self.hass, FS_DOMAIN, SET_INTERVALS, data, blocking=True, person=person, why="bedtime_sync")
        except Exception:
            if was is not None:
                self.windows[key] = was
            else:
                self.windows.pop(key, None)
            self._save()
            raise
        self.windows[key]["written_at"] = dt_util.utcnow().isoformat()
        self._save()
        self.household.enforcement.refresh_soon(entity_id)
        return "weekday"

    async def _window_begin(
        self, person: str, entity_id: str, platform: str, weekday: str, before: dict[str, Any], begin: int, wanted: int
    ) -> tuple[str, dict[str, Any] | None]:
        """Hearth's moved window, kept before its write (saved at once: a write whose answer was lost is still known
        as Hearth's). A window of this weekday Hearth moved and hasn't put back yet keeps what it was before (never
        Hearth's own as what to put back). (key, the record it replaced)."""
        key = f"{entity_id}|{platform}|{weekday}"
        was = self.windows.get(key)
        self.windows[key] = {
            "person": person,
            "entity_id": entity_id,
            "platform": platform,
            "weekday": weekday,
            "day": dt_util.now().date().isoformat(),
            "begin": int(was["begin"] if was else before["begin"]),
            "end": int(was["end"] if was else before["end"]),
            "target": int(wanted),
            "target_begin": int(begin),
            "written_at": None,
            "seen": None,
        }
        await self._store.async_save(self._data())
        return key, (dict(was) if was else None)

    async def _put_back_cutoffs(
        self, person: str, entity_id: str, record: dict[str, Any]
    ) -> tuple[list[str], str | None]:
        """Extra time that moved a platform's allowed hours today ended early: the window from before is put back,
        while it still reads Hearth's (a parent's change since stays) and no other extra time of the person's still
        moves it; as it was moved (today only, or the weekday's setting, whose record then goes). ([platforms put
        back], error)."""
        back: list[str] = []
        error = None
        for platform, cut in (record.get("cutoffs") or {}).items():
            if self._cutoff_elsewhere(person, platform, record) is not None:
                continue
            window = fs_allowed_window(self.hass, entity_id, platform)
            if window is None or window[1] != cut["set"]:
                continue
            weekday = cut.get("weekday")
            try:
                await call_service(self.hass,
                    FS_DOMAIN,
                    SET_INTERVALS,
                    _fs_window_data(entity_id, platform, cut["begin"], cut["end"], weekday),
                    blocking=True,
                    person=person,
                    why="extra_time_back",
                )
                back.append(platform)
                self.household.enforcement.refresh_soon(entity_id)
            except Exception as err:  # noqa: BLE001 - provider errors are plain Exceptions too; put back at midnight anyway
                error = f"Family Safety's allowed hours left until midnight: {err}"[:200]
                continue
            key = f"{entity_id}|{platform}|{weekday}"
            if weekday is not None and (kept := self.windows.get(key)) is not None:
                if (kept["begin"], kept["end"]) == (cut["begin"], cut["end"]):
                    self.windows.pop(key)
                else:
                    kept.update(target=cut["end"], target_begin=cut["begin"], written_at=dt_util.utcnow().isoformat())
                self._save()
        return back, error

    # Allowed hours Hearth moved on a weekday's setting go back after midnight

    async def async_windows_tick(self) -> None:
        """Each minute while Hearth has moved allowed hours (self.windows): today's are watched (whether they still
        read Hearth's window, so a parent's change is known after midnight too); a record from an earlier day is put
        back once Home Assistant has settled after a start. Put back only while the weekday still reads Hearth's
        window; read from the Windows weekday's own Start and End entities, or the Xbox's allowed hours when today is
        that weekday again, else as last seen (nothing seen: Hearth's, which it wrote). Windows waits while Family
        Safety keeps a saved schedule (it would write the window into it and back over the lock); a failed write is
        tried again after a while."""
        if not self.windows:
            return
        now = dt_util.now()
        today = now.date().isoformat()
        changed = False
        for key, record in list(self.windows.items()):
            reading = fs_weekday_window(self.hass, record["entity_id"], record["platform"], record["weekday"], now)
            hearths = (record["target_begin"], record["target"])
            if record["day"] == today:
                if reading == hearths and record.get("written_at") is None:
                    record["written_at"] = dt_util.utcnow().isoformat()  # it did land
                    changed = True
                if reading is not None and record.get("written_at") is not None:
                    seen = "hearth" if reading == hearths else None if _just(record["written_at"]) else "other"
                    if seen is not None and seen != record.get("seen"):
                        record["seen"] = seen
                        changed = True
                continue
            if not self.household.enforcement._may_let_go():
                continue
            if record["platform"] == "Windows" and fs_saved_schedule(self.hass, record["entity_id"]):
                continue
            if _when(record.get("failed_at")) and dt_util.utcnow() - _when(record["failed_at"]) < RETRY:
                continue
            if reading is not None:
                ours = reading == hearths
            else:
                # Can't be read now: as last seen; never seen, Hearth's if its write went through
                ours = record.get("seen") == "hearth" or (
                    record.get("seen") is None and record.get("written_at") is not None
                )
            if not ours:
                # A parent's change since (or Hearth's write never landed): it stays
                self.windows.pop(key)
                changed = True
                continue
            if not self.hass.services.has_service(FS_DOMAIN, SET_INTERVALS):
                continue
            data = _fs_window_data(record["entity_id"], record["platform"], record["begin"], record["end"], record["weekday"])
            note_key = f"{FAMILY_SAFETY}|{record['person']}"
            try:
                await call_service(
                    self.hass, FS_DOMAIN, SET_INTERVALS, data, blocking=True, person=record["person"],
                    why="allowed_hours_back",
                )
            except Exception as err:  # noqa: BLE001 - provider errors are plain Exceptions too (a timeout, a client error)
                _LOGGER.info("Family Safety's allowed hours on %s not put back yet: %s", record["platform"], err)
                record["failed_at"] = dt_util.utcnow().isoformat()
                self.household.enforcement.note(
                    note_key, error=f"Family Safety's allowed hours not put back yet: {err}"[:200]
                )
                changed = True
                continue
            self.windows.pop(key)
            changed = True
            self.household.enforcement.refresh_soon(record["entity_id"])
            self.household.enforcement.note(
                note_key, allowed_hours_back=[record["platform"]], weekday=record["weekday"]
            )
        if changed:
            self._save()

    def _fs_would_block(self, enforcer, platform: str, minutes: int) -> bool:
        """Microsoft's own allowance would stop the platform within [minutes] (not a lock of Hearth's)."""
        state = fs_platform_state(self.hass, enforcer.entity_id, platform)
        if state is None:
            return False
        allowance, used = _number(state.get("allowance_minutes")), _number(state.get("used_minutes"))
        hold = (self.household.enforcement.fs_state(enforcer, platform) or {}).get("hold")
        if hold in (FS_HOLD_OURS, FS_HOLD_BONUS_OURS) or (allowance is not None and used is not None):
            # Hearth's own lock reads as 0 left: the allowance itself decides
            return allowance is not None and used is not None and allowance - used < minutes
        left = _number(state.get("remaining_minutes"))
        return left is not None and left < minutes

    @callback
    def allow_ended(self) -> None:
        """An allow of All screen time ended early (hearth.allow_end): the extra time Hearth gave for it in Family
        Link (reset_bonus, only where no parent's bonus came on top), Family Safety (cancel_time_bonus) and on the
        Switch (cancel_bonus_time, only where no parent's extra playing time came on top) goes."""
        for key, record in list(self._given.items()):
            person, why = key
            if not why.startswith("allow:"):
                continue
            allow = self.household.allows.allows.get(why.removeprefix("allow:"))
            if allow is not None and person in allow.until:
                continue
            del self._given[key]
            self._save()
            if record["devices"] or record["platforms"] or record.get("cutoffs") or record.get("switches"):
                entry_task(self.hass, self.household.hub.entry.entry_id, self._take_back(person, record), "hearth first-party extra time back")

    async def _take_back(self, person: str, record: dict[str, Any]) -> None:
        from . import family_link as fl

        child = self.household.family_link_child(person)
        reset: list[str] = []
        kept: list[str] = []
        error = None
        for device in fl.devices(self.hass, child) if child and record["devices"] else []:
            device_id = str(device.attributes.get("device_id"))
            given = record["devices"].get(device_id)
            if not given:
                continue
            mine = self.fl_added.get(person, {}).get("devices", {})
            if (_number(device.attributes.get("bonus_minutes")) or 0) > mine.get(device_id, 0):
                kept.append(device.entity_id)  # a parent's bonus too: resetting would end theirs
                continue
            try:
                await self.reset_bonus(child, device)
                reset.append(device.entity_id)
                mine.pop(device_id, None)
                self.household.bedtime_lift.was_reset(person, device_id)
            except Exception as err:  # noqa: BLE001 - it lapses at midnight
                error = f"Family Link bonus left to lapse at midnight: {err}"[:200]
        if reset:
            self._save()
        if reset or kept or error:
            self.household.enforcement.note(f"{FAMILY_LINK}|{person}", bonus_reset=reset, bonus_kept=kept, error=error)
        if record.get("switches"):
            await self._take_back_switches(person, record)
        enforcer = self._enforcer(person, FAMILY_SAFETY)
        if enforcer is None:
            return
        if record.get("cutoffs"):
            back, error = await self._put_back_cutoffs(person, enforcer.entity_id, record)
            if back or error:
                self.household.enforcement.note(f"{FAMILY_SAFETY}|{person}", allowed_hours_back=back, error=error)
        if not record["platforms"]:
            return
        cancelled: list[str] = []
        kept: list[str] = []
        error = None
        for platform in record["platforms"]:
            # Only Hearth's own extra time is cancelled: a parent's extra time or lock that came since (the hold
            # reads parent) is theirs, and a cancel would end it
            mine = self.household.enforcement.fs_mine(enforcer, platform)
            # This extra time's own end (it's no longer among today's given ones)
            mine["bonus_until"] = _when((record.get("until") or {}).get(platform)) or mine["bonus_until"]
            hold = fs_hold_state(self.hass, enforcer.entity_id, platform, mine=mine)
            if hold and hold.get("hold") == FS_HOLD_PARENT:
                kept.append(platform)
                continue
            try:
                await self.cancel_family_safety_bonus(enforcer.entity_id, platform)
                cancelled.append(platform)
            except Exception as err:  # noqa: BLE001 - shown; it ends when it was set to
                error = str(err)[:200]
                # Still in force until its end: kept known as Hearth's, or a later hold would read it as a parent's
                if (until := (record.get("until") or {}).get(platform)) is not None:
                    self._given[(person, f"uncancelled:{platform}:{until}")] = {
                        "day": dt_util.now().date().isoformat(), "devices": {}, "platforms": [platform],
                        "until": {platform: until},
                    }
                    self._save()
        self.household.enforcement.note(
            f"{FAMILY_SAFETY}|{person}", extra_time_cancelled=cancelled, extra_time_kept=kept, error=error
        )

    async def cancel_family_safety_bonus(self, entity_id: str, platform: str) -> None:
        """Family Safety's cancel_time_bonus on one platform; raises when this Family Safety can't (none, or none for
        that platform: upstream's cancels Xbox extra time only)."""
        data = {**_fs_target(entity_id), "platform": platform}
        if not self.hass.services.has_service(FS_DOMAIN, "cancel_time_bonus"):
            raise ValueError("Family Safety can't cancel extra time (update it)")
        if not fs_accepts(self.hass, "cancel_time_bonus", data):
            raise ValueError(f"Family Safety can't cancel extra time on {platform} (update it)")
        await call_service(self.hass, FS_DOMAIN, "cancel_time_bonus", data, blocking=True, why="cancel_extra_time")
        self.household.enforcement.refresh_soon(entity_id)

    # What the first-party apps say now (Hearth's page, the household summary, explain)

    def first_party(self, person: str) -> dict[str, Any]:
        """Google's own daily limit per Family Link device, Microsoft's allowance per Family Safety platform and each
        Switch's own limit and play today (nintendo.py), as their entities say now (only those there). blocking: the device's or platform's own limit stops it now,
        not a hold of Hearth's; parent_lock: a parent's own Family Safety lock."""
        from . import family_link as fl
        from .enforce import DEVICES, FS_BLOCK_UNTIL, FS_HOLD_PARENT

        found: dict[str, Any] = {}
        child = self.household.family_link_child(person)
        if child is not None:
            held = self.household.enforcement.held.get(f"{FAMILY_LINK}|{person}")
            hearth_holds = bool(held and DEVICES in held.items)
            rows = []
            for device in fl.devices(self.hass, child):
                row = fl.device_limit(self.hass, child, device)
                row.pop("remaining_entity", None)
                row["bonus_left"] = fl.bonus_left(self.hass, child, device)
                row["held_by_hearth"] = hearth_holds
                out = row["reached"] or row["minutes_left"] == 0
                row["blocking"] = bool(out and row["bonus_left"] <= 0 and not hearth_holds)
                rows.append(row)
            if rows:
                found[FAMILY_LINK] = rows
        enforcer = self._enforcer(person, FAMILY_SAFETY)
        if enforcer is not None:
            held = self.household.enforcement.held.get(enforcer.key)
            rows = []
            for platform in ("Windows", "Xbox"):
                state = fs_platform_state(self.hass, enforcer.entity_id, platform)
                if state is None:
                    continue
                allowed = state.get("state") if state["entity_id"].startswith("binary_sensor.") else None
                # Who holds it: Family Safety's own hold attributes, else told from what Hearth asked for
                who = self.household.enforcement.fs_state(enforcer, platform) or {}
                hold = who.get("hold")
                parent_lock = hold == FS_HOLD_PARENT and who.get("override") == FS_BLOCK_UNTIL
                rows.append(
                    {
                        "platform": platform,
                        "entity_id": state["entity_id"],
                        "minutes_left": _int(state.get("remaining_minutes")),
                        "allowance_minutes": _int(state.get("allowance_minutes")),
                        "used_minutes": _int(state.get("used_minutes")),
                        "allowed_now": None if allowed is None else allowed == "on",
                        "reason": state.get("reason"),
                        "hold": hold,
                        # attributes (Family Safety says), hearth (told from Hearth's own record) or None
                        "hold_from": who.get("source"),
                        "override_until": who.get("override_until") or state.get("override_until"),
                        "allow_until": who.get("allow_until") or state.get("allow_until"),
                        "held_by_hearth": bool(held and platform in held.items),
                        "parent_lock": parent_lock,
                        # Microsoft's own allowance or hours stop it, not a lock of anyone's
                        "blocking": allowed == "off" and hold in (None, "none") and not (held and platform in held.items),
                    }
                )
            if rows:
                found[FAMILY_SAFETY] = rows
        from .nintendo import switches

        if rows := switches(self.household, person):
            found[NINTENDO] = rows
        return found

    def app_limits_reached(self, person: str, packages: set[str], midnight: str) -> list[dict[str, Any]]:
        """For hearth.explain: Family Link's own app limits (a parent's, not Hearth's pauses) that an app of these has
        used up today on a device of the person's. Hearth's allows and bonuses don't raise them, so the device keeps
        the app closed whatever Hearth says."""
        from . import family_link as fl

        child = self.household.family_link_child(person)
        if child is None or not packages:
            return []
        found: list[dict[str, Any]] = []
        for limit in fl.app_limits(self.hass, child):
            package = limit.get("package")
            if package not in packages:
                continue
            minutes = _int(limit.get("limit_minutes"))
            if minutes is None or minutes < 0:  # -1 follows the device's limit, -2 unlimited
                continue
            for device, used in fl.app_minutes_today(self.hass, child, package):
                if used >= minutes:
                    found.append(
                        {
                            "kind": "app_limit",
                            "by": limit["entity_id"],
                            "app": package,
                            "device": device,
                            "limit_minutes": minutes,
                            "used_minutes": round(used, 1),
                            "until": midnight,
                            # The Hearth service that takes a parent's app limit off (app_limits.py)
                            "fix": "hearth.clear_app_limit",
                        }
                    )
        return found

    def open_by_bonus(self, person: str) -> list[dict[str, Any]]:
        """For hearth.explain: the person's Family Link devices with bonus time left, which opens a device whatever
        holds it (_give_family_link): {kind, by, device_id, device, minutes_left, given_by: hearth or parent}."""
        from . import family_link as fl

        child = self.household.family_link_child(person)
        if child is None:
            return []
        own = self.own_bonus()
        found = []
        for device in fl.devices(self.hass, child):
            left = fl.bonus_left(self.hass, child, device)
            if left <= 0:
                continue
            device_id = str(device.attributes.get("device_id"))
            shown = _number(device.attributes.get("bonus_minutes")) or left
            found.append(
                {
                    "kind": "family_link_bonus",
                    "by": device.entity_id,
                    "device_id": device_id,
                    "device": device.attributes.get("device_name")
                    or device.attributes.get("friendly_name")
                    or device_id,
                    "minutes_left": int(left),
                    "given_by": "hearth" if own.get(device_id, 0) >= shown else "parent",
                }
            )
        return found

    def blocked_by(self, person: str, midnight: str, groups: set[str] | None = None) -> list[dict[str, Any]]:
        """For hearth.explain: the first-party limits that stop the person now on a device of theirs (device_limit:
        Google's daily limit on a Family Link device, Microsoft's allowance on a platform, a Switch's own limit) and a
        parent's own Family Safety lock (parent_lock), so explain says what the device does. A Switch's only where
        what's explained is among [groups] it's held for (All screen time, Games), or with no [groups]."""
        found: list[dict[str, Any]] = []
        first = self.first_party(person)
        for row in first.get(FAMILY_LINK, []):
            if row["blocking"]:
                found.append(
                    {"kind": "device_limit", "by": row["entity_id"], "device": row["device"], "until": midnight}
                )
        for row in first.get(FAMILY_SAFETY, []):
            if row["parent_lock"]:
                found.append(
                    {
                        "kind": "parent_lock",
                        "by": row["entity_id"],
                        "platform": row["platform"],
                        "until": row["override_until"],
                    }
                )
            elif row["blocking"]:
                found.append(
                    {"kind": "device_limit", "by": row["entity_id"], "platform": row["platform"], "until": None}
                )
        covers = {g for e in self._switch_enforcers(person) for g in e.groups}
        # An app or group of its own (Games) is the Switch's only when the Switch is held for it; All screen time is
        asked = (groups - {ALL}) or groups if groups is not None else None
        for row in first.get(NINTENDO, []):
            if row["blocking"] and (asked is None or not covers or asked & covers):
                found.append(
                    {
                        "kind": "device_limit",
                        "by": row["entities"].get("today_max_screentime") or row["device_id"],
                        "device": row["name"],
                        "until": midnight,
                    }
                )
        return found


def fs_platform_state(
    hass: HomeAssistant, entity_id: str, platform: str, domains: tuple[str, ...] = ("binary_sensor", "sensor")
) -> dict[str, Any] | None:
    """A Family Safety platform today, from a newer Family Safety: its Allowed Now sensor's attributes (reason,
    remaining_minutes, allowance_minutes, used_minutes, hold...) with its state, else its Time Remaining sensor's.
    None when there's neither."""
    account = fs_account_of(hass, entity_id)
    if account is None:
        return None
    for domain in domains:
        for state in hass.states.async_all(domain):
            attrs = state.attributes
            if str(attrs.get("user_id")) != account or "allowance_minutes" not in attrs:
                continue
            if domain == "sensor" and not state.entity_id.endswith("_time_remaining"):
                continue
            named = attrs.get("platform") or ("Xbox" if "xbox" in state.entity_id else "Windows")
            if str(named).lower() != platform.lower():
                continue
            found = {**attrs, "state": state.state, "entity_id": state.entity_id}
            if domain == "sensor":
                found["remaining_minutes"] = _number(state.state)
            elif "remaining_minutes" not in found:
                # Upstream's Allowed Now leaves the minutes left to the Time Remaining sensor
                found["remaining_minutes"] = (fs_platform_state(hass, entity_id, platform, ("sensor",)) or {}).get(
                    "remaining_minutes"
                )
            return found
    return None


def fs_allowed_window(hass: HomeAssistant, entity_id: str, platform: str) -> tuple[int, int] | None:
    """Today's allowed hours of a Family Safety platform as (begin, end) in minutes from midnight (an end of 1440 is
    midnight), from its Time Remaining sensor's allowed_ranges; None unless there's exactly one window."""
    account = fs_account_of(hass, entity_id)
    if account is None:
        return None
    for state in hass.states.async_all("sensor"):
        attrs = state.attributes
        if str(attrs.get("user_id")) != account or not state.entity_id.endswith("_time_remaining"):
            continue
        named = attrs.get("platform") or ("Xbox" if "xbox" in state.entity_id else "Windows")
        if str(named).lower() != platform.lower():
            continue
        ranges = attrs.get("allowed_ranges")
        if not isinstance(ranges, list) or len(ranges) != 1 or not isinstance(ranges[0], dict):
            return None
        begin, end = _clock(ranges[0].get("begin")), _clock(ranges[0].get("end"))
        if begin is None or end is None:
            return None
        if end <= begin:
            end = MINUTES_A_DAY  # an end of 00:00 is midnight
        return begin, end
    return None


def _fs_window_data(
    entity_id: str, platform: str, begin: int, end: int, weekday: str | None = None
) -> dict[str, Any]:
    """set_screentime_intervals' data: today only (a Family Safety that takes today_only), or the setting of
    [weekday] (upstream's: day_of_week, 0 is Sunday)."""
    day: dict[str, Any] = {"today_only": True} if weekday is None else {"day_of_week": FS_WEEKDAYS.index(weekday)}
    return {
        **_fs_target(entity_id),
        "platform": platform,
        **day,
        "start_hour": begin // 60,
        "start_minute": begin % 60,
        "end_hour": end // 60,
        "end_minute": end % 60,
    }


def _new_day(mine: dict[str, Any], day: str) -> None:
    """A person's fl_added record starts a new day: the day before is kept as "before" (own_bonus counts it on a
    device that still shows it after midnight)."""
    before = {"day": mine.get("day"), "devices": dict(mine.get("devices") or {})}
    mine.clear()
    mine.update({"day": day, "devices": {}, "before": before})


def _recent_moves(moved: Any) -> list[dict[str, Any]]:
    """The moved allowed hours (NativeSync.moved), well-formed ones only: today's and yesterday's, and older ones whose
    weekday hasn't been seen back since (settled: bedtime sync read something else there on a later day), so a move
    that was never put back is never taken for a parent's change, however old (MOVED_KEEP at most)."""
    today = dt_util.now().date()
    since = (today - timedelta(days=1)).isoformat()
    oldest = (today - MOVED_KEEP).isoformat()
    return [
        m
        for m in moved or []
        if isinstance(m, dict)
        and all(isinstance(m.get(f), str) for f in ("person", "platform", "day"))
        and all(isinstance(m.get(f), int) for f in ("begin", "end"))
        and m.get("weekday") in FS_WEEKDAYS
        and (m["day"] >= since or (not m.get("settled") and m["day"] >= oldest))
    ]


def fs_weekday(when) -> str:
    """Family Safety's name of a local day's weekday ("monday"...)."""
    return FS_WEEKDAYS[(dt_util.as_local(when).weekday() + 1) % 7]


def fs_saved_schedule(hass: HomeAssistant, entity_id: str) -> bool:
    """Family Safety keeps a saved schedule of the child's now (has_saved_policy on its account Lock or Screen Time
    Limits switch): its account lock, or limits turned off through its web fallback. While it does, every change of a
    Windows day is written into that restore point too, and the unlock writes the restore point back."""
    account = fs_account_of(hass, entity_id)
    if account is None:
        return False
    return any(
        state.attributes.get("has_saved_policy") is True and str(state.attributes.get("user_id")) == account
        for state in hass.states.async_all("switch")
    )


def fs_weekday_window(hass: HomeAssistant, entity_id: str, platform: str, weekday: str, now=None) -> tuple[int, int] | None:
    """A weekday's allowed hours of a Family Safety platform as (begin, end) minutes (1440: midnight): today's from
    its Time Remaining sensor (fs_allowed_window); another day's on Windows from the integration's Start and End
    entities of that weekday (unique id <entry>_<account>_interval_<weekday>_start/_end; an end of 23:59 is midnight).
    None when it can't be read (the Xbox on another day)."""
    if weekday == fs_weekday(now or dt_util.now()):
        return fs_allowed_window(hass, entity_id, platform)
    if platform != "Windows":
        return None
    account = fs_account_of(hass, entity_id)
    if account is None:
        return None
    found: dict[str, int | None] = {}
    for entry in er.async_get(hass).entities.values():
        if entry.domain != "time" or entry.platform != FS_DOMAIN:
            continue
        for end in ("start", "end"):
            if str(entry.unique_id).endswith(f"_{account}_interval_{weekday}_{end}"):
                state = hass.states.get(entry.entity_id)
                found[end] = _clock(state.state) if state else None
    begin, end = found.get("start"), found.get("end")
    if begin is None or end is None:
        return None
    if end >= MINUTES_A_DAY - 1 or end <= begin:
        end = MINUTES_A_DAY  # 23:59 (how the integration shows midnight) or 00:00
    return begin, end


def fs_policy_windows(
    hass: HomeAssistant, entity_id: str, platform: str, weekday: str
) -> list[tuple[int, int]] | None:
    """A weekday's allowed hours of a platform from the child's Screen Time Policy sensor (bedtime sync): Windows'
    <weekday>_allowed_intervals (48 half hours), the Xbox's xbox_<weekday>_allowed_intervals ([{begin, end}]), as
    [(begin, end)] minutes (1440: midnight). [] when nothing is allowed; None when the sensor doesn't say."""
    account = fs_account_of(hass, entity_id)
    if account is None:
        return None
    key = f"xbox_{weekday}_allowed_intervals" if platform == "Xbox" else f"{weekday}_allowed_intervals"
    for state in hass.states.async_all("sensor"):
        attrs = state.attributes
        if str(attrs.get("user_id")) != account or key not in attrs:
            continue
        value = attrs.get(key)
        if not isinstance(value, list):
            return None
        out: list[tuple[int, int]] = []
        if platform != "Xbox":
            if len(value) != 48:
                return None
            start = None
            for n, allowed in enumerate([*value, False]):
                if allowed and start is None:
                    start = n
                elif not allowed and start is not None:
                    out.append((start * 30, n * 30))
                    start = None
            return out
        for item in value:
            if not isinstance(item, dict):
                return None
            begin, end = _clock(item.get("begin")), _clock(item.get("end"))
            if begin is None or end is None:
                return None
            out.append((begin, MINUTES_A_DAY if end <= begin or end >= MINUTES_A_DAY - 1 else end))
        return out
    return None


def _local(value: Any) -> str:
    when = _when(value)
    return dt_util.as_local(when).isoformat(timespec="seconds") if when is not None else str(value)


def _scrub(text: str) -> str:
    """An error as logged: long numbers (account ids, xuids) left out."""
    import re

    return re.sub(r"\d{6,}", "<id>", text)


def _just(written_at: Any) -> bool:
    """Written this soon: Family Safety may not show it yet."""
    written = _when(written_at)
    return written is not None and dt_util.utcnow() - written < QUIET_AFTER_CALL


def _clock(value: Any) -> int | None:
    """ "22:00:00" or "22:00" as minutes from midnight."""
    try:
        hours, minutes = str(value).split(":")[:2]
        return int(hours) * 60 + int(minutes)
    except (TypeError, ValueError):
        return None


def _switch_to_bedtime(hass: HomeAssistant, row: dict[str, Any], now) -> int | None:
    """Minutes until the Switch's bedtime alarm tonight (nintendo.switches row); 0 while it's in its bedtime (past the
    alarm, or before its morning end); None without a bedtime."""
    from .nintendo import BEDTIME_END

    alarm = _clock(row.get("bedtime")) if row.get("bedtime") else None
    if alarm is None:
        return None
    local = dt_util.as_local(now)
    minute = local.hour * 60 + local.minute
    end_entity = row["entities"].get(BEDTIME_END)
    end_state = hass.states.get(end_entity) if end_entity else None
    end = _clock(end_state.state) if end_state is not None else None
    if minute >= alarm or (end is not None and minute < end):
        return 0
    return alarm - minute


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fs_hold_released(response: Any) -> bool:
    """Family Safety's add_time_bonus answer says the lock Hearth held there is gone for good (Hearth no longer holds
    the platform). A Family Safety that keeps holds answers hold_kept: true when it keeps the lock to put back after
    the extra time, false when it doesn't. Upstream's answers {added, until, replaced_lock}: extra time that replaced
    a lock ended it. No answer, or neither field: as before, Hearth keeps holding the platform."""
    if not isinstance(response, dict):
        return False
    if "hold_kept" in response:
        return response["hold_kept"] is False
    return response.get("replaced_lock") is True


def _fs_target(entity_id: str) -> dict[str, Any]:
    return {"entity_id": entity_id} if "." in entity_id else {"account_id": entity_id}


def _int(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None
