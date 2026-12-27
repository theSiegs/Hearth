"""A person's devices as an adult's app can name them (docs/home-assistant-integration.md, Household summary): Hearth's
own TVs and phones, Family Link's devices, Family Safety's platforms and a Nintendo Switch, each with a stable id.

    hearth:<device_id>     a Hearth TV or phone        holds one group on that device alone (groups: true)
    fl:<FL device id>      a Family Link device        Family Link's app pauses are the child's, every device's
    fs:xbox, fs:windows    a Family Safety platform    Family Safety's app blocks are the account's (any platform
                                                       their Family Safety reports, held by Hearth or not)
    nintendo:<entity_id>   a Switch (Hearth's Nintendo enforcer entity)

The ids are what hearth.add_bonus and hearth.allow take as `device`, and what devices_today names.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from . import family_link as fl
from .const import CONF_KIND, CONF_MODEL, CONF_PERSON, KIND_TV
from .enforce import FAMILY_SAFETY, NINTENDO
from .sources import family_link_model

if TYPE_CHECKING:
    from .household import Household

HEARTH = "hearth"
VIA_FAMILY_LINK = "family_link"
VIA_FAMILY_SAFETY = "family_safety"
VIA_NINTENDO = "nintendo"


def targets_of(household: Household, person: str) -> list[dict[str, Any]]:
    """[{id, name, kind (tv | phone | xbox | windows | switch), via, groups}], Hearth's own first."""
    hass = household.hass
    found: list[dict[str, Any]] = []
    for device_id, device in sorted(household.hub.devices.items()):
        tv = device.get(CONF_KIND) == KIND_TV
        mine = person in household.device_profile_people(device_id).values() if tv else device.get(CONF_PERSON) == person
        if mine:
            found.append(
                {
                    "id": f"{HEARTH}:{device_id}",
                    "name": _shown(device.get("name") or device_id, tv),
                    "kind": "tv" if tv else "phone",
                    "via": HEARTH,
                    "groups": True,
                }
            )
    if (child := household.family_link_child(person)) is not None:
        fl_devices = fl.devices(hass, child)
        fl_models = [family_link_model(hass, s.entity_id) for s in fl_devices]
        for state, model in zip(fl_devices, fl_models):
            device_id = str(state.attributes.get("device_id"))
            found.append(
                {
                    "id": f"fl:{device_id}",
                    "name": state.attributes.get("device_name") or state.attributes.get("friendly_name") or device_id,
                    "kind": "phone",
                    "via": VIA_FAMILY_LINK,
                    "groups": False,
                }
            )
            # The same handset as a Hearth phone of theirs: the one of its model (when it's the only one of that model
            # on both sides), else by name. One device, shown once
            phones = [t for t in found if t["via"] == HEARTH and t["kind"] == "phone"]
            hub_devices = household.hub.devices
            alike = [
                t for t in phones
                if model and (hub_devices.get(t["id"].removeprefix(f"{HEARTH}:")) or {}).get(CONF_MODEL) == model
            ]
            twin = alike[0] if len(alike) == 1 and fl_models.count(model) == 1 else next(
                (t for t in phones if t["name"].casefold() == found[-1]["name"].casefold()), None
            )
            if twin is not None:
                found[-1]["same_as"] = twin["id"]
                twin.setdefault("also", []).append(found[-1]["id"])
    for enforcer in household.enforcement.enforcers:
        if enforcer.person != person:
            continue
        if enforcer.kind == FAMILY_SAFETY:
            from .native_sync import fs_platform_state

            for platform in ("Xbox", "Windows"):
                # A platform Hearth doesn't hold still takes extra time (Microsoft's, and its allowed hours moved)
                if platform in enforcer.platforms or fs_platform_state(hass, enforcer.entity_id, platform) is not None:
                    found.append(
                        {
                            "id": f"fs:{platform.lower()}",
                            "name": platform,
                            "kind": platform.lower(),
                            "via": VIA_FAMILY_SAFETY,
                            "groups": False,
                        }
                    )
        elif enforcer.kind == NINTENDO:
            found.append(
                {
                    "id": f"nintendo:{enforcer.entity_id}",
                    "name": _device_name(household, enforcer.entity_id) or "Switch",
                    "kind": "switch",
                    "via": VIA_NINTENDO,
                    "groups": False,
                }
            )
    for target in found:
        target["display_name"] = display_name(household, person, target)
    return found


def _hearth_device(devices: Any, household: Household, identifier: tuple[str, str]) -> Any:
    """A device of Hearth's entry by its identifier: async_get_device_by_identifier where Home Assistant has it
    (async_get_device with identifiers stops working in 2027.8), else async_get_device on an older one."""
    by_identifier = getattr(devices, "async_get_device_by_identifier", None)
    hub = getattr(household, "hub", None)
    entry_id = getattr(getattr(hub, "entry", None), "entry_id", None)
    if by_identifier is not None and entry_id:
        return by_identifier(identifier, entry_id)
    return devices.async_get_device(identifiers={identifier})


def display_name(household: Household, person: str, target: dict[str, Any]) -> str:
    """How a person reads a device's name (never a model id like "SM-X230" when a better one is known): the name a
    person gave its device in Home Assistant, else the name of the person's source counting it (Hearth's page), else
    its label."""
    from homeassistant.helpers import device_registry as dr

    from .const import DOMAIN

    hass = household.hass
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    via, _, rest = target["id"].partition(":")
    ha_devices: set[str] = set()
    if via == HEARTH:
        device = _hearth_device(devices, household, (DOMAIN, rest))
        if device is not None:
            ha_devices.add(device.id)
    elif via == "nintendo":
        entry = registry.async_get(rest)
        if entry is not None and entry.device_id:
            ha_devices.add(entry.device_id)
    elif via == "fl" and (child := household.family_link_child(person)) is not None:
        for state in fl.devices(hass, child):
            if str(state.attributes.get("device_id")) == rest:
                entry = registry.async_get(state.entity_id)
                if entry is not None and entry.device_id:
                    ha_devices.add(entry.device_id)
    for device_id in ha_devices:
        device = devices.async_get(device_id)
        if device is not None and device.name_by_user:
            return _shown(device.name_by_user, target.get("kind") == "tv")
    for source in household.sources:
        if source.person != person:
            continue
        state = hass.states.get(source.entity_id)
        if via == "fl" and state is not None and str(state.attributes.get("device_id")) == rest \
                and state.attributes.get("child_id") is not None:
            return source.name
        entry = registry.async_get(source.entity_id)
        if ha_devices and entry is not None and entry.device_id in ha_devices:
            return source.name
    return str(target.get("name") or target["id"])


# Who sets a device's own limit, as `left_by` says it
LEFT_BY_HEARTH = "hearth"
_LEFT_BY = {VIA_FAMILY_LINK: "google", VIA_FAMILY_SAFETY: "microsoft", VIA_NINTENDO: "nintendo"}


def with_time_left(household: Household, person: str, view: dict[str, Any]) -> list[dict[str, Any]]:
    """The person's targets (view["targets"]) each with the time actually left on it, worked out once for every
    surface (the panel, the TV, a phone app):

        left         minutes, the smaller of Hearth's and the device's own limit (null: neither limits it)
        left_by      hearth | google | microsoft | nintendo: whose limit that is (null with left null)
        left_pool    with left_by hearth, the pool that binds there (all, or games on an Xbox or Switch Hearth holds
                     to games)
        locked       nothing runs there now: a lock or pause of theirs, no time left, or the device's own limit or a
                     parent's own lock
        locked_kind  bedtime | school_time | pause | other (a lock), out (no time left), device_limit, parent_lock

    Hearth's limit on a device is All screen time's minutes left, and on an Xbox or Switch also each pool its enforcer
    holds there; extra time on that one device (device_extras) adds to it, or lifts it till its end. The device's own
    is Family Link's daily limit, Microsoft's allowance, or the Switch's own limit, from view["first_party"], unless
    that number is Hearth's own hold."""
    groups = {g["id"]: g for g in view.get("groups") or []}
    first = view.get("first_party") or {}
    extras = view.get("device_extras") or []
    lock = view.get("lock") or {}
    enforced: dict[str, tuple[str, ...]] = {}
    for enforcer in household.enforcement.enforcers:
        if enforcer.person != person:
            continue
        if enforcer.kind == FAMILY_SAFETY:
            for platform in ("xbox", "windows"):
                enforced[f"fs:{platform}"] = enforcer.groups_on(platform.capitalize())
        elif enforcer.kind == NINTENDO:
            enforced[f"nintendo:{enforcer.entity_id}"] = enforcer.groups
    out = []
    for target in view.get("targets") or []:
        tid = target["id"]
        # Hearth's: All, and the pools held on this device
        hearth: tuple[int, str] | None = None
        for gid in ("all", *(g for g in enforced.get(tid, ()) if g != "all")):
            left = (groups.get(gid) or {}).get("minutes_left")
            if left is not None and (hearth is None or max(0, left) < hearth[0]):
                hearth = (max(0, left), gid)
        for extra in extras:
            if extra.get("target") != tid or extra.get("group") not in (None, "all") or extra.get("kind") == "bedtime":
                continue
            if extra.get("kind") == "allow":
                hearth = None
                break
            if hearth is not None and extra.get("minutes_left"):
                hearth = (hearth[0] + extra["minutes_left"], hearth[1])
        # The device's own
        own, own_blocking, parent_lock = None, False, False
        via = target.get("via")
        row = _own_row(first, target)
        if row is not None and not row.get("held_by_hearth"):
            own = row.get("minutes_left")
            own_blocking = bool(row.get("blocking") or row.get("suspended"))
            parent_lock = bool(row.get("parent_lock"))
        left, by, pool = None, None, None
        if hearth is not None:
            left, by, pool = hearth[0], LEFT_BY_HEARTH, hearth[1]
        if own is not None and (left is None or max(0, own) < left):
            left, by, pool = max(0, own), _LEFT_BY.get(via), None
        # Bedtime lifted on this device only (a bedtime device extra, or a bonus given in bedtime): only bedtime's lock
        # is taken off here. Such a bonus lasts its minutes, not till midnight
        opened = [
            until for e in extras
            if e.get("target") == tid and (until := dt_util.parse_datetime(e.get("bedtime_until") or "")) is not None
            and until > dt_util.now()
        ]
        bedtime_here = bool(opened) or any(e.get("target") == tid and e.get("kind") == "bedtime" for e in extras)
        if opened and lock and left is not None:
            left = min(left, math.ceil((max(opened) - dt_util.now()).total_seconds() / 60))
        bedtime_only = bedtime_here and set(lock.get("kinds") or [lock.get("kind")]) <= {"bedtime"}
        if (view.get("locked") and not bedtime_only) or view.get("pause"):
            kind = lock.get("kind") or ("pause" if view.get("pause") else "other")
        elif parent_lock:
            kind = "parent_lock"
        elif left == 0:
            kind = "out" if by == LEFT_BY_HEARTH else "device_limit"
        elif own_blocking:
            kind = "device_limit"
        else:
            kind = None
        out.append(
            {
                **target, "left": left, "left_by": by, "left_pool": pool, "locked": kind is not None,
                "locked_kind": kind,
                # A bonus of All screen time here works in bedtime too (a client can't tell an older Hearth otherwise)
                "bonus_past_bedtime": True,
            }
        )
    return out


def _own_row(first: dict[str, Any], target: dict[str, Any]) -> dict[str, Any] | None:
    """The first-party row (native_sync.first_party) of a target: its Family Link device, Family Safety platform or
    Switch."""
    via, _, rest = target["id"].partition(":")
    if via == "fl":
        return next((r for r in first.get(VIA_FAMILY_LINK) or [] if str(r.get("device_id")) == rest), None)
    if via == "fs":
        return next((r for r in first.get(VIA_FAMILY_SAFETY) or [] if str(r.get("platform")).lower() == rest), None)
    if via == "nintendo":
        return next((r for r in first.get(VIA_NINTENDO) or [] if r.get("target") == target["id"]), None)
    return None


# A source's integration, for the kind of device it counts
_SOURCE_KINDS = {"xbox": "xbox", "nintendo_parental_controls": "switch", "mobile_app": "phone", "familylink": "phone"}


def kind_of_target(household: Household, target: str) -> str | None:
    """tv, phone, xbox, windows or switch for a target id (or a counted source:<id>), from what it is; None when Hearth
    can't tell (a sensor of another integration)."""
    via, _, rest = target.partition(":")
    if via == HEARTH:
        device = household.hub.devices.get(rest) or {}
        return "tv" if device.get(CONF_KIND) == KIND_TV else "phone"
    if via == "fl":
        return "phone"
    if via == "fs":
        return rest if rest in ("xbox", "windows") else None
    if via == "nintendo":
        return "switch"
    if via == "source":
        source = next((s for s in household.sources if s.id == rest), None)
        if source is None:
            return None
        if source.phone_app:
            return "phone"
        entry = er.async_get(household.hass).async_get(source.entity_id)
        return _SOURCE_KINDS.get(entry.platform) if entry is not None else None
    return None


def _shown(name: str, tv: bool) -> str:
    """A TV's name as shown: "Kitchen" is "Kitchen TV"; a name that says TV already stays."""
    if tv and "tv" not in name.casefold().replace("-", " ").split():
        return f"{name} TV"
    return name


def _device_name(household: Household, entity_id: str) -> str | None:
    from homeassistant.helpers import device_registry as dr

    entry = er.async_get(household.hass).async_get(entity_id)
    if entry is None or entry.device_id is None:
        return None
    device = dr.async_get(household.hass).async_get(entry.device_id)
    return (device.name_by_user or device.name) if device else None


def target_of_counted(household: Household, person: str, key: str) -> tuple[str, str]:
    """A counted device of the person's day (a Hearth device id, or source:<id>) as (target id, name): a Family Link
    device's own Daily screen time sensor is fl:<device>, a source on the Switch's device nintendo:<entity>, any other
    source source:<id>."""
    if key in household.hub.devices:
        device = household.hub.devices[key]
        return f"{HEARTH}:{key}", _shown(device.get("name") or key, device.get(CONF_KIND) == KIND_TV)
    source = next((s for s in household.sources if f"source:{s.id}" == key), None)
    if source is None:
        return key, key
    state = household.hass.states.get(source.entity_id)
    if state is not None and state.attributes.get("device_id") and state.attributes.get("child_id") is not None:
        return f"fl:{state.attributes['device_id']}", source.name
    registry = er.async_get(household.hass)
    entry = registry.async_get(source.entity_id)
    if entry is not None and entry.device_id:
        for enforcer in household.enforcement.enforcers:
            if enforcer.person == person and enforcer.kind == NINTENDO:
                other = registry.async_get(enforcer.entity_id)
                if other is not None and other.device_id == entry.device_id:
                    return f"nintendo:{enforcer.entity_id}", source.name
    return key, source.name
