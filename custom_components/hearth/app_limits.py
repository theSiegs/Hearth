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
"""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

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


def async_register_services(hass, loaded_household) -> None:
    """hearth.clear_app_limit (adults only, like Hearth's other services)."""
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
