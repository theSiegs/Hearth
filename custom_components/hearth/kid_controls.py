"""The kids' controls rule: which Home Assistant entities a kid may act on, one rule for every screen.

Contract: docs/contracts/kid-controls.md. A deny list: a kid may act on any entity unless
- it is Hearth's own, or of a screen-time integration Hearth drives (reason `hearth`, `screen_time`);
- it, its device or its area carries the label `kid_blocked` (`kid_blocked`);
- it is a scene, group, script or automation that would act on a blocked entity (`blocked_member`), calls a Hearth or
  screen-time service (`blocked_action`), has a template in an action name or a target (`template`), or whose config
  can't be read (`unreadable`).
A script an adult labelled `kid_script` is signed off as a whole: its templated targets pass (unless they list
entities themselves: area_entities(), states.<domain> and the like) and `kid_blocked` on what it reaches is waived;
Hearth's and the screen-time integrations' entities and services, a templated action name, an unreadable config and a
loop still refuse it. An allowed script's answer lists `field_entities`, the fields whose value it uses as an entity,
for the surface to check per call.
Nothing is guessed from device classes or names. It fails closed: with the `kid_blocked` label missing or Hearth not
loaded, nothing is allowed (`not_ready`); an entity Home Assistant doesn't know is refused (`unknown`).

Surfaces ask `hearth.kid_may_control` (response only, any user) with the entity ids they would show, and ask again
when `hearth_kid_controls_changed` fires. Hearth enforces nothing here: Access Tiers, Mantel's panels and Hearth TV do.
Voice gets it inside hearth.voice_may (`refusal`), whose refusals by this rule are enforced (voice_may.py).

An unknown speaker (voice_may: nobody named, and Whereabouts says an adult could have spoken) gets the same rule read
for them (`unknown_speaker`): an entity (or one of a device) that carries `voice_everyday` passes as it is, a script's
insides unread, unless it is serious itself; and anything serious is refused (`serious`): locks, alarm panels, climate, water heaters, valves, garage, door and gate covers (or
a cover with no class), and in a script or automation a call voice_may counts high or one of those domains.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable
from typing import Any

import voluptuous as vol

from homeassistant.const import EVENT_STATE_CHANGED, Platform
from homeassistant.core import Event, HassJob, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.helpers.event import async_call_later

from .may import fold_aliases, with_core
from .const import DOMAIN
from .voice_may import SCREEN_TIME_DOMAINS, serious_action, serious_entity

_LOGGER = logging.getLogger(__name__)

SERVICE_KID_MAY_CONTROL = "kid_may_control"
EVENT_KID_CONTROLS_CHANGED = f"{DOMAIN}_kid_controls_changed"
LABEL = "kid_blocked"
# On a kid_blocked entity or device: everyday for an unknown speaker all the same (voice_may)
EVERYDAY_LABEL = "voice_everyday"
# On a script: an adult signed it off for kids as a whole (templated targets, kid_blocked members)
KID_SCRIPT_LABEL = "kid_script"
MAX_ENTITIES = 500
CHANGE_DELAY = 1.0

HEARTH, SCREEN_TIME, KID_BLOCKED = "hearth", "screen_time", "kid_blocked"
BLOCKED_MEMBER, BLOCKED_ACTION, TEMPLATE, UNREADABLE = "blocked_member", "blocked_action", "template", "unreadable"
UNKNOWN, NOT_READY, LOOP = "unknown", "not_ready", "loop"
# An unknown speaker's: needs a known adult
SERIOUS = "serious"

# Entities with a program behind them: allowed only when the program is read and every part of it passes
PROGRAM_DOMAINS = ("script", "automation")
# Entities whose state lists the entities they act on (a scene, a group): allowed only when every one passes
MEMBERS_ATTRIBUTE = "entity_id"
WATCHED_DOMAINS = frozenset({"scene", "group", *PROGRAM_DOMAINS})
# Template entities can run actions; the ones that only show a value can't
TEMPLATE_PLATFORM = "template"
READ_ONLY_DOMAINS = frozenset({"sensor", "binary_sensor", "weather", "image", "event", "update"})
# Services of the script domain that act on script entities rather than being a script
SCRIPT_SERVICES = frozenset({"turn_on", "turn_off", "toggle", "reload"})

_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
# Text in a template that could be an entity id (overlapping: states.light.kitchen gives light.kitchen too)
_ID_IN_TEXT = re.compile(r"(?=(?<![a-z0-9_])([a-z0-9_]+\.[a-z0-9_]+)(?![a-z0-9_]))")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A template that lists entities by itself: what it reaches can't be read from the script
_ENUMERATES = re.compile(
    r"\b(?:area_entities|device_entities|label_entities|floor_entities|integration_entities|expand|state_attr)\b"
    r"|\bstates\s*[.|\[]"
)
_ACTION = re.compile(r"^([a-z0-9_]+)\.[a-z0-9_]+$")
_DATA = f"{DOMAIN}_kid_controls"

SCHEMA = vol.All(
    # voice_may's word works too (may.py): entity_ids for entity_id
    fold_aliases({"entity_ids": "entity_id"}),
    vol.Schema(
        {
            vol.Required("entity_id"): vol.All(cv.ensure_list, vol.Length(min=1, max=MAX_ENTITIES), [cv.string]),
            vol.Optional("entity_ids"): vol.All(cv.ensure_list, vol.Length(min=1, max=MAX_ENTITIES), [cv.string]),
            vol.Optional("action"): cv.string,
        }
    ),
)


def blocked_domains() -> list[str]:
    """Service domains no kid may call: Hearth's own and the screen-time integrations it drives."""
    return sorted(SCREEN_TIME_DOMAINS)


def _domain_reason(domain: str) -> str | None:
    if domain == DOMAIN:
        return HEARTH
    if domain in SCREEN_TIME_DOMAINS:
        return SCREEN_TIME
    return None


class Rule:
    """One reading of the rule; verdicts are kept for the reading only (one service call)."""

    def __init__(self, hass: HomeAssistant, unknown_speaker: bool = False, signed: bool = False) -> None:
        self.hass = hass
        # Read for an unknown speaker: voice_everyday passes kid_blocked, and serious things are refused
        self.unknown_speaker = unknown_speaker
        # Reading a kid_script script: kid_blocked waived, templated targets passed (an adult signed it off)
        self.signed = signed
        self._signed_rule: Rule | None = None
        self.entities = er.async_get(hass)
        self.devices = dr.async_get(hass)
        self.areas = ar.async_get(hass)
        self.floors = fr.async_get(hass)
        self.labels = lr.async_get(hass)
        self.ready = bool(hass.config_entries.async_loaded_entries(DOMAIN)) and (
            self.labels.async_get_label(LABEL) is not None
        )
        self._seen: dict[str, str | None] = {}
        self._open: set[str] = set()

    def reason(self, entity_id: str) -> str | None:
        """Why a kid may not act on [entity_id], or None when they may."""
        if not self.ready:
            return NOT_READY
        if entity_id in self._seen:
            return self._seen[entity_id]
        if entity_id in self._open:
            # A scene or program that reaches itself again: refused rather than taken on trust
            return LOOP
        self._open.add(entity_id)
        try:
            found = self._reason(entity_id)
        finally:
            self._open.discard(entity_id)
        self._seen[entity_id] = found
        return found

    def _reason(self, entity_id: str) -> str | None:
        if not _ENTITY_ID.match(entity_id):
            return UNKNOWN
        domain = entity_id.split(".", 1)[0]
        if found := _domain_reason(domain):
            return found
        entry = self.entities.async_get(entity_id)
        state = self.hass.states.get(entity_id)
        if entry is None and state is None:
            return UNKNOWN
        signed_off = False
        if entry is not None:
            if found := _domain_reason(entry.platform):
                return found
            serious = self.unknown_speaker and serious_entity(domain, self._device_class(entry, state))
            if self.unknown_speaker and not serious and self._everyday(entry):
                # The owner marked it everyday: passed as it is, a script's or scene's insides unread
                return None
            if self._labelled(entry):
                return KID_BLOCKED
            # Signed off: a kid_blocked entity the script reaches passes as it is (a template switch's insides unread,
            # as voice_everyday); a program it reaches is still read
            signed_off = self.signed and domain not in PROGRAM_DOMAINS and self._marked(entry)
        if self.unknown_speaker and serious_entity(domain, self._device_class(entry, state)):
            return SERIOUS
        if domain == "script" and not self.signed and entry is not None and KID_SCRIPT_LABEL in entry.labels:
            return self._signed().reason(entity_id)
        if domain in PROGRAM_DOMAINS:
            return self._program(entity_id, domain)
        if (
            entry is not None
            and entry.platform == TEMPLATE_PLATFORM
            and domain not in READ_ONLY_DOMAINS
            and not signed_off
        ):
            return self._template(entity_id, entry)
        members = state.attributes.get(MEMBERS_ATTRIBUTE) if state is not None else None
        if isinstance(members, (list, tuple)):
            if any(self.reason(str(member)) for member in members if member != entity_id):
                return BLOCKED_MEMBER
        return None

    def _signed(self) -> Rule:
        if self._signed_rule is None:
            self._signed_rule = Rule(self.hass, self.unknown_speaker, signed=True)
        return self._signed_rule

    def _blocks(self, labels: Iterable[str]) -> bool:
        """Whether [labels] block a kid: kid_blocked, unless an adult signed off the script being read."""
        return not self.signed and LABEL in labels

    def _labelled(self, entry: er.RegistryEntry) -> bool:
        if self._blocks(entry.labels):
            return True
        device = self.devices.async_get(entry.device_id) if entry.device_id else None
        if device is not None and self._blocks(device.labels):
            return True
        area_id = entry.area_id or (device.area_id if device is not None else None)
        return self._area_labelled(area_id)

    def _marked(self, entry: er.RegistryEntry) -> bool:
        """Whether kid_blocked is on [entry], its device or its area, signed off or not."""
        device = self.devices.async_get(entry.device_id) if entry.device_id else None
        area_id = entry.area_id or (device.area_id if device is not None else None)
        area = self.areas.async_get_area(area_id) if area_id else None
        return any(LABEL in labels for labels in (
            entry.labels, device.labels if device is not None else (), area.labels if area is not None else ()
        ))

    def _everyday(self, entry: er.RegistryEntry) -> bool:
        if EVERYDAY_LABEL in entry.labels:
            return True
        device = self.devices.async_get(entry.device_id) if entry.device_id else None
        return device is not None and EVERYDAY_LABEL in device.labels

    @staticmethod
    def _device_class(entry: er.RegistryEntry | None, state: Any) -> str | None:
        found = state.attributes.get("device_class") if state is not None else None
        if found is None and entry is not None:
            found = entry.device_class or entry.original_device_class
        return found if isinstance(found, str) else None

    def _area_labelled(self, area_id: str | None) -> bool:
        area = self.areas.async_get_area(area_id) if area_id else None
        return area is not None and self._blocks(area.labels)

    def _raw(self, entity_id: str, domain: str) -> dict[str, Any] | None:
        component = self.hass.data.get(domain)
        program = component.get_entity(entity_id) if component is not None else None
        raw = getattr(program, "raw_config", None)
        return raw if isinstance(raw, dict) else None

    def _program(self, entity_id: str, domain: str) -> str | None:
        raw = self._raw(entity_id, domain)
        if raw is None:
            return UNREADABLE
        return self._judge(entity_id, raw, self._referenced(entity_id, domain))

    def field_entities(self, entity_id: str) -> list[str]:
        """A script's fields whose value it uses as an entity: an entity, device, area, floor, label or target
        selector, or a text field (or one with no selector) that a template in a target or action name uses. The
        surface checks a call's values for these itself."""
        raw = self._raw(entity_id, "script")
        fields = raw.get("fields") if raw is not None else None
        if not isinstance(fields, dict):
            return []
        found = _Found()
        found.walk({key: value for key, value in raw.items() if key != "fields"})
        used: set[str] = set()
        for text in found.target_templates + found.action_templates + found.value_templates():
            used |= _reach(text, found.variables)[0]
        names = []
        for name, spec in fields.items():
            selector = spec.get("selector") if isinstance(spec, dict) else None
            kind = next(iter(selector), None) if isinstance(selector, dict) and selector else None
            if kind in _ENTITY_SELECTORS or (kind in (None, "text") and name in used):
                names.append(str(name))
        return sorted(names)

    def _plain_fields(self, entity_id: str) -> set[str]:
        """A script's declared fields it doesn't use as an entity."""
        raw = self._raw(entity_id, "script")
        fields = raw.get("fields") if raw is not None else None
        if not isinstance(fields, dict):
            return set()
        return {str(name) for name in fields} - set(self.field_entities(entity_id))

    def _template(self, entity_id: str, entry: er.RegistryEntry) -> str | None:
        """A template entity can run actions like a script (a template switch's turn_on). Its actions are read from
        its helper's config entry; one made in YAML can't be read and is refused."""
        config_entry = (
            self.hass.config_entries.async_get_entry(entry.config_entry_id) if entry.config_entry_id else None
        )
        if config_entry is None:
            return UNREADABLE
        # Only the action parts: a template entity's state is always a template, and that's fine
        parts = {key: value for key, value in config_entry.options.items() if _has_action(value)}
        return self._judge(entity_id, parts, _EMPTY_REFERENCES)

    def _judge(self, entity_id: str, config: dict[str, Any], referenced: dict[str, list[str]]) -> str | None:
        found = _Found()
        for kind, ids in referenced.items():
            found.targets[kind].extend(ids)
        found.walk(config)
        strings, actions, targets = found.strings, found.actions, found.targets
        # A templated value for a script's field is a target unless an adult signed the script off and the called
        # script declares that field and doesn't use it as an entity (a number, a select)
        for (callee, field), texts in found.field_values.items():
            if not (self.signed and field in self._plain_fields(callee)):
                found.target_templates.extend(texts)
        # A template in an action name (or a key) could call anything; in a target it could reach anything, unless
        # an adult signed the script off and the template doesn't list entities by itself
        if found.action_templates:
            return TEMPLATE
        if found.target_templates and (
            not self.signed or any(_reach(text, found.variables)[1] for text in found.target_templates)
        ):
            return TEMPLATE
        # Entity ids written inside templates are judged like any other text naming an entity
        for text in found.templates:
            strings.extend(_ID_IN_TEXT.findall(text))
        for action in actions:
            if (match := _ACTION.match(action)) and _domain_reason(match.group(1)):
                return BLOCKED_ACTION
            if match and self.unknown_speaker and serious_action(*action.split(".", 1)):
                return SERIOUS
            if match and match.group(1) == "script" and action.split(".", 1)[1] not in SCRIPT_SERVICES:
                # script.<name> called as a service runs that script
                strings.append(action)
        members = self._members(targets, strings, found.scopes)
        if members is None or any(self.reason(member) for member in members if member != entity_id):
            return BLOCKED_MEMBER
        return None

    def _members(
        self,
        found: dict[str, list[str]],
        strings: list[str],
        scopes: dict[tuple[str, str], set[str | None]] | None = None,
    ) -> set[str] | None:
        """Every entity a program may act on or read: its targets (entities, devices, areas, floors, labels) and any
        text in it naming an entity that exists (a scene.apply's entities, data). None when it reaches a device,
        area or label marked kid_blocked. A device, area, floor or label that is only an entity domain's action's
        target (light.turn_off on an area) reaches only that domain's entities in it, as Home Assistant does."""
        scopes = scopes or {}
        entity_ids = set(found["entities"])
        for text in strings:
            if _ENTITY_ID.match(text) and (self.entities.async_get(text) or self.hass.states.get(text)):
                entity_ids.add(text)

        def scope(kind: str, target_id: str) -> frozenset[str] | None:
            domains = scopes.get((kind, target_id))
            return None if not domains or None in domains else frozenset(d for d in domains if d is not None)

        def add(into: dict[str, frozenset[str] | None], key: str, domains: frozenset[str] | None) -> None:
            if key in into:
                old = into[key]
                into[key] = None if old is None or domains is None else old | domains
            else:
                into[key] = domains

        def take(entries: Iterable[er.RegistryEntry], domains: frozenset[str] | None) -> None:
            entity_ids.update(e.entity_id for e in entries if domains is None or e.domain in domains)

        areas: dict[str, frozenset[str] | None] = {}
        devices: dict[str, frozenset[str] | None] = {}
        for area_id in found["areas"]:
            add(areas, area_id, scope("areas", area_id))
        for floor_id in found["floors"]:
            for area in ar.async_entries_for_floor(self.areas, floor_id):
                add(areas, area.id, scope("floors", floor_id))
        for device_id in found["devices"]:
            add(devices, device_id, scope("devices", device_id))
        for label_id in found["labels"]:
            if self._blocks((label_id,)):
                return None
            domains = scope("labels", label_id)
            take(er.async_entries_for_label(self.entities, label_id), domains)
            for device in dr.async_entries_for_label(self.devices, label_id):
                add(devices, device.id, domains)
            for area in ar.async_entries_for_label(self.areas, label_id):
                add(areas, area.id, domains)
        for area_id, domains in areas.items():
            if self._area_labelled(area_id):
                return None
            take(er.async_entries_for_area(self.entities, area_id), domains)
            for device in dr.async_entries_for_area(self.devices, area_id):
                add(devices, device.id, domains)
        for device_id, domains in devices.items():
            device = self.devices.async_get(device_id)
            if device is not None and self._blocks(device.labels):
                return None
            take(er.async_entries_for_device(self.entities, device_id), domains)
        return entity_ids

    def _referenced(self, entity_id: str, domain: str) -> dict[str, list[str]]:
        """What Home Assistant itself finds a script or automation references."""
        if domain == "script":
            from homeassistant.components import script as module

            suffix = "script"
        else:
            from homeassistant.components import automation as module

            suffix = "automation"
        return {kind: list(getattr(module, f"{kind}_in_{suffix}")(self.hass, entity_id)) for kind in _KINDS}


_KINDS = ("entities", "devices", "areas", "floors", "labels")
_EMPTY_REFERENCES: dict[str, list[str]] = {kind: [] for kind in _KINDS}
# Target keys in a config, by kind
_TARGET_KEYS = {
    "entity_id": "entities", "device_id": "devices", "area_id": "areas", "floor_id": "floors", "label_id": "labels"
}


def _has_action(value: Any) -> bool:
    if isinstance(value, dict):
        return any(key in ("action", "service") or _has_action(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return any(_has_action(item) for item in value)
    return False


# Keys whose value names the action itself: a template there refuses, signed off or not
_ACTION_KEYS = frozenset({"action", "service", "service_template", "event"})
# Keys whose value names what an action acts on: a template anywhere in them is a templated target
_TARGET_TEMPLATE_KEYS = frozenset({*_TARGET_KEYS, "scene"})
# Keys whose value as a whole must not be one template (it could hold any target): an action's target and data, a
# scene.apply's or group.set's entities
_WHOLE_KEYS = frozenset({"target", "data", "data_template", "entities"})
_ENTITY_SELECTORS = frozenset({"entity", "device", "area", "floor", "label", "target"})
# An action of one of these domains acts only on that domain's entities in an area, device, floor or label it targets
_ENTITY_DOMAINS = frozenset(platform.value for platform in Platform)


def _is_template(text: str) -> bool:
    return "{{" in text or "{%" in text


class _Found:
    """What a program's config holds: its text, actions and targets, and its templates by where they are."""

    def __init__(self) -> None:
        self.strings: list[str] = []
        self.actions: list[str] = []
        self.targets: dict[str, list[str]] = {kind: [] for kind in _KINDS}
        self.templates: list[str] = []
        # In an action name or a key: never passed
        self.action_templates: list[str] = []
        # In a target (or a call to a script, whose data may become its targets): passed only when signed off
        self.target_templates: list[str] = []
        # Every `variables` entry and repeat's for_each, by name: what a template may read through a name
        self.variables: dict[str, list[str]] = {}
        # (kind, id) of each device, area, floor and label: the entity domain of each action targeting it, None
        # where it is anything else (another action, a condition, a trigger)
        self.scopes: dict[tuple[str, str], set[str | None]] = {}
        # Templated values a call to script.<name> passes to one of its fields, by (script, field): a target only
        # when that script uses the field as one (judged with the script)
        self.field_values: dict[tuple[str, str], list[str]] = {}

    def value_templates(self) -> list[str]:
        return [text for texts in self.field_values.values() for text in texts]

    def walk(self, value: Any, where: list[str] | None = None, domain: str | None = None) -> None:
        if isinstance(value, dict):
            runs_script = _runs_script(value)
            step = _step_domain(value)
            here = step if step is not False else domain
            for key, item in value.items():
                if not isinstance(key, str):
                    continue
                self.strings.append(key)
                if _is_template(key):
                    self.templates.append(key)
                    self.action_templates.append(key)
                if key in ("action", "service") and isinstance(item, str):
                    self.actions.append(item)
                if (kind := _TARGET_KEYS.get(key)) is not None:
                    ids = item if isinstance(item, (list, tuple)) else [item]
                    # A templated id is no id: it's judged as a templated target, and by the ids written in it
                    self.targets[kind].extend(i for i in ids if isinstance(i, str) and not _is_template(i))
                    if kind != "entities":
                        for i in ids:
                            if isinstance(i, str) and not _is_template(i):
                                self.scopes.setdefault((kind, i), set()).add(here)
                if key == "variables" and isinstance(item, dict):
                    for name, part in item.items():
                        self.variables.setdefault(str(name), []).extend(_texts(part))
                if key == "for_each":
                    self.variables.setdefault("repeat", []).extend(_texts(item))
                callee = _callee(value) if runs_script else None
                if callee is not None and key == "data" and where is None and isinstance(item, dict):
                    for field, part in item.items():
                        self.strings.append(str(field))
                        if isinstance(field, str) and _is_template(field):
                            self.templates.append(field)
                            self.action_templates.append(field)
                        self.walk(part, self.field_values.setdefault((callee, str(field)), []), None)
                    continue
                inner = where
                if key in _ACTION_KEYS:
                    inner = self.action_templates
                elif key in _TARGET_TEMPLATE_KEYS or (runs_script and key in ("data", "variables")):
                    inner = self.target_templates if where is None else where
                elif key in _WHOLE_KEYS and where is None:
                    if isinstance(item, str) and _is_template(item):
                        self.target_templates.append(item)
                    elif key == "entities" and isinstance(item, (list, tuple)):
                        self.target_templates.extend(i for i in item if isinstance(i, str) and _is_template(i))
                # Only an action's target and data carry its domain down
                below = here if (step is False or key in ("target", "data")) else None
                self.walk(item, inner, below)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.walk(item, where, domain)
        elif isinstance(value, str):
            self.strings.append(value)
            if _is_template(value):
                self.templates.append(value)
                if where is not None:
                    where.append(value)


def _step_domain(step: dict[str, Any]) -> str | None | bool:
    """An action step's entity domain (light for light.turn_off), None for an action of any other domain, False for
    a dict that is no action step."""
    action = step.get("action", step.get("service"))
    if not isinstance(action, str):
        return False
    match = _ACTION.match(action)
    return match.group(1) if match and match.group(1) in _ENTITY_DOMAINS else None


def _callee(step: dict[str, Any]) -> str | None:
    """The script a script.<name> step runs, None for script.turn_on and the like."""
    action = step.get("action", step.get("service"))
    if not isinstance(action, str) or not (match := _ACTION.match(action)) or match.group(1) != "script":
        return None
    name = action.split(".", 1)[1]
    return None if name in SCRIPT_SERVICES else action


def _runs_script(step: dict[str, Any]) -> bool:
    """A step that runs a script (script.<name>, or script.turn_on): its data become that script's fields."""
    action = step.get("action", step.get("service"))
    return isinstance(action, str) and action.startswith("script.") and action != "script.reload"


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _texts(item)]
    return []


def _reach(text: str, variables: dict[str, list[str]]) -> tuple[set[str], bool]:
    """The names a template reads, through variables too, and whether any of it lists entities by itself."""
    names: set[str] = set()
    todo = [text]
    enumerates = False
    while todo:
        current = todo.pop()
        enumerates = enumerates or bool(_ENUMERATES.search(current))
        for name in _NAME.findall(current):
            if name in names:
                continue
            names.add(name)
            todo.extend(variables.get(name, ()))
    return names, enumerates


def decide(hass: HomeAssistant, entity_ids: Iterable[str], action: str | None = None) -> dict[str, Any]:
    """hearth.kid_may_control's answer for [entity_ids] (and [action], a service as domain.service)."""
    rule = Rule(hass)
    answer: dict[str, Any] = {
        "ready": rule.ready,
        "version": version(hass),
        "label": LABEL,
        "blocked_domains": blocked_domains(),
        "entities": {},
    }
    for entity_id in entity_ids:
        if (entity_id := str(entity_id).strip().lower()) in answer["entities"]:
            continue
        reason = rule.reason(entity_id)
        if reason == LOOP:
            reason = BLOCKED_MEMBER
        answer["entities"][entity_id] = verdict = {"allowed": reason is None, "reason": reason}
        if reason is None and entity_id.startswith("script."):
            verdict["field_entities"] = rule.field_entities(entity_id)
    if action is not None:
        answer["action"] = _action_verdict(rule, action)
    # The shared core (may.py): allowed when the action (if any) and every entity are; the first refusal's reason
    refusals = [answer["action"]] if action is not None else []
    refusals += list(answer["entities"].values())
    first = next((r for r in refusals if not r["allowed"]), None)
    answer["allowed"] = bool(rule.ready) and first is None
    answer["reason"] = (first or {}).get("reason") if rule.ready else NOT_READY
    answer["step_up"] = None
    answer["level"] = None
    answer["level_needed"] = None
    return with_core(answer, ready=bool(rule.ready))


def refusal(hass: HomeAssistant, action: str, entity_ids: Iterable[str], unknown_speaker: bool = False) -> str | None:
    """The rule's reason a kid (or, with [unknown_speaker], an unknown speaker) may not run [action] on [entity_ids]
    (the action first, then each entity), or None. For hearth.voice_may."""
    rule = Rule(hass, unknown_speaker)
    if (reason := _action_verdict(rule, action)["reason"]) is not None:
        return reason
    for entity_id in entity_ids:
        if (reason := rule.reason(str(entity_id).strip().lower())) is not None:
            return BLOCKED_MEMBER if reason == LOOP else reason
    return None


def _action_verdict(rule: Rule, action: str) -> dict[str, Any]:
    if not rule.ready:
        return {"allowed": False, "reason": NOT_READY}
    match = _ACTION.match(action.strip().lower())
    if match is None:
        return {"allowed": False, "reason": UNKNOWN}
    if found := _domain_reason(match.group(1)):
        return {"allowed": False, "reason": found}
    domain, service = action.strip().lower().split(".", 1)
    if rule.unknown_speaker and serious_action(domain, service):
        return {"allowed": False, "reason": SERIOUS}
    if domain == "script" and service not in SCRIPT_SERVICES:
        reason = rule.reason(f"script.{service}")
        verdict: dict[str, Any] = {"allowed": reason is None, "reason": BLOCKED_MEMBER if reason == LOOP else reason}
        if reason is None:
            verdict["field_entities"] = rule.field_entities(f"script.{service}")
        return verdict
    return {"allowed": True, "reason": None}


def version(hass: HomeAssistant) -> int:
    return int(hass.data.get(_DATA, {}).get("version", 0))


def _watch_changes(hass: HomeAssistant) -> None:
    """Fires hearth_kid_controls_changed {version} a second after anything the rule reads changes."""
    if _DATA in hass.data:
        return
    data: dict[str, Any] = {"version": int(time.time()), "timer": None}
    hass.data[_DATA] = data

    @callback
    def fire(_now: Any) -> None:
        data["timer"] = None
        data["version"] = max(data["version"] + 1, int(time.time()))
        hass.bus.async_fire(EVENT_KID_CONTROLS_CHANGED, {"version": data["version"]})

    job = HassJob(fire, "hearth kid controls changed", cancel_on_shutdown=True)

    @callback
    def changed(_event: Event | None = None) -> None:
        if data["timer"] is None:
            data["timer"] = async_call_later(hass, CHANGE_DELAY, job)

    @callback
    def state_matters(event_data: Any) -> bool:
        entity_id = str(event_data.get("entity_id", ""))
        if entity_id.split(".", 1)[0] not in WATCHED_DOMAINS:
            return False
        old, new = event_data.get("old_state"), event_data.get("new_state")
        if old is None or new is None:
            return True
        return old.attributes.get(MEMBERS_ATTRIBUTE) != new.attributes.get(MEMBERS_ATTRIBUTE)

    for event_type in (
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        dr.EVENT_DEVICE_REGISTRY_UPDATED,
        ar.EVENT_AREA_REGISTRY_UPDATED,
        lr.EVENT_LABEL_REGISTRY_UPDATED,
        fr.EVENT_FLOOR_REGISTRY_UPDATED,
    ):
        hass.bus.async_listen(event_type, changed)
    hass.bus.async_listen(EVENT_STATE_CHANGED, changed, event_filter=state_matters)


def async_register_service(hass: HomeAssistant) -> None:
    """hearth.kid_may_control (response only): any user, kids' logins and panels included; it only answers."""
    _watch_changes(hass)

    async def kid_may_control(call: ServiceCall) -> ServiceResponse:
        answer = decide(hass, call.data["entity_id"], call.data.get("action"))
        _LOGGER.debug("Hearth kid_may_control: %s", answer)
        return answer

    hass.services.async_register(
        DOMAIN, SERVICE_KID_MAY_CONTROL, kid_may_control, schema=SCHEMA, supports_response=SupportsResponse.ONLY
    )
