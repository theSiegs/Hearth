"""hearth.kid_may_control (kid_controls.py, docs/contracts/kid-controls.md): the kids' controls rule is a deny list.
Allowed: anything else, locks and garage doors included. Refused: Hearth's own and the screen-time integrations',
anything labelled kid_blocked on the entity, its device or its area, and scenes, groups, scripts and automations that
reach one (by target, device, area, floor, label, a script they run or a scene.apply's entities), call a blocked
service, have a template in an action name or a target or can't be read. A script labelled kid_script is signed off as
a whole. Fails closed without the label; any user may ask; changes are announced."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.hearth import kid_controls
from custom_components.hearth.const import DOMAIN
from helpers.init import _set_up

LABEL = kid_controls.LABEL


async def _ask(hass: HomeAssistant, entity_ids, action=None, context=None) -> dict:
    data = {"entity_id": entity_ids}
    if action is not None:
        data["action"] = action
    return await hass.services.async_call(
        DOMAIN, kid_controls.SERVICE_KID_MAY_CONTROL, data, blocking=True, return_response=True, context=context
    )


def _verdicts(answer: dict) -> dict[str, str | None]:
    return {entity_id: v["reason"] for entity_id, v in answer["entities"].items()}


async def _house(hass: HomeAssistant, *, label: bool = True) -> dict[str, str]:
    """Hearth, plus a house: a kitchen light, a lock, a garage door, a fireplace switch labelled kid_blocked, a heater
    device labelled kid_blocked, a workshop area labelled kid_blocked with a sauna in it, Hearth's and Family Link's
    own entities. Returns the device ids."""
    await _set_up(hass)
    if label:
        lr.async_get(hass).async_create("Kid blocked")
        assert lr.async_get(hass).async_get_label(LABEL) is not None
    entities, devices, areas = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
    other = MockConfigEntry(domain="demo")
    other.add_to_hass(hass)
    workshop = areas.async_create("Workshop")
    kitchen = areas.async_create("Kitchen")
    if label:
        areas.async_update(workshop.id, labels={LABEL})
    heater = devices.async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("demo", "heater")}, name="Heater"
    )
    if label:
        devices.async_update_device(heater.id, labels={LABEL})
    sauna = devices.async_get_or_create(config_entry_id=other.entry_id, identifiers={("demo", "sauna")}, name="Sauna")
    devices.async_update_device(sauna.id, area_id=workshop.id)
    lamp = devices.async_get_or_create(config_entry_id=other.entry_id, identifiers={("demo", "lamp")}, name="Lamp")
    devices.async_update_device(lamp.id, area_id=kitchen.id)

    def add(platform: str, domain: str, object_id: str, *, device=None, labels=(), area=None) -> str:
        entry = entities.async_get_or_create(
            domain, platform, object_id, suggested_object_id=object_id, device_id=device,
            config_entry=other if platform == "demo" else None,
        )
        if labels or area:
            entities.async_update_entity(entry.entity_id, labels=set(labels), area_id=area)
        hass.states.async_set(entry.entity_id, "off")
        return entry.entity_id

    add("demo", "light", "kitchen", device=lamp.id)
    add("demo", "lock", "front_door")
    add("demo", "cover", "garage_door")
    add("demo", "switch", "fireplace", labels=(LABEL,) if label else ())
    add("demo", "switch", "heater", device=heater.id)
    add("demo", "switch", "sauna", device=sauna.id)
    add("demo", "switch", "porch", area=workshop.id)
    add(DOMAIN, "switch", "sam_paused")
    add("familylink", "switch", "sam_tablet_locked")
    return {"heater": heater.id, "lamp": lamp.id, "workshop": workshop.id, "kitchen": kitchen.id}


async def test_without_the_label_nothing_is_allowed(hass: HomeAssistant) -> None:
    await _house(hass, label=False)
    answer = await _ask(hass, ["light.kitchen", "lock.front_door"], action="light.turn_on")
    assert answer["ready"] is False
    assert _verdicts(answer) == {"light.kitchen": "not_ready", "lock.front_door": "not_ready"}
    assert answer["action"] == {"allowed": False, "reason": "not_ready"}


async def test_a_deny_list_with_locks_and_garage_doors_allowed(hass: HomeAssistant) -> None:
    await _house(hass)
    answer = await _ask(
        hass,
        [
            "light.kitchen", "lock.front_door", "cover.garage_door", "switch.fireplace", "switch.heater",
            "switch.sauna", "switch.porch", "switch.sam_paused", "switch.sam_tablet_locked", "light.nowhere",
        ],
    )
    assert answer["ready"] is True and answer["label"] == LABEL
    assert set(answer["blocked_domains"]) >= {DOMAIN, "familylink"}
    assert _verdicts(answer) == {
        "light.kitchen": None,
        "lock.front_door": None,
        "cover.garage_door": None,
        # On the entity, its device, its device's area, its own area
        "switch.fireplace": "kid_blocked",
        "switch.heater": "kid_blocked",
        "switch.sauna": "kid_blocked",
        "switch.porch": "kid_blocked",
        "switch.sam_paused": "hearth",
        "switch.sam_tablet_locked": "screen_time",
        "light.nowhere": "unknown",
    }
    assert all(v["allowed"] is (v["reason"] is None) for v in answer["entities"].values())


async def test_scenes_and_groups_are_judged_by_their_members(hass: HomeAssistant) -> None:
    await _house(hass)
    hass.states.async_set("scene.movie", "unknown", {"entity_id": ["light.kitchen", "cover.garage_door"]})
    hass.states.async_set("scene.cosy", "unknown", {"entity_id": ["light.kitchen", "switch.fireplace"]})
    hass.states.async_set("light.downstairs", "on", {"entity_id": ["light.kitchen", "switch.sam_paused"]})
    hass.states.async_set("scene.hue_relax", "unknown", {})
    answer = await _ask(hass, ["scene.movie", "scene.cosy", "light.downstairs", "scene.hue_relax"])
    assert _verdicts(answer) == {
        "scene.movie": None,
        "scene.cosy": "blocked_member",
        "light.downstairs": "blocked_member",
        "scene.hue_relax": None,
    }


async def test_scripts_and_automations_are_read_and_judged_by_what_they_reach(hass: HomeAssistant) -> None:
    ids = await _house(hass)
    hass.states.async_set("scene.cosy", "unknown", {"entity_id": ["light.kitchen", "switch.fireplace"]})

    def run(*actions) -> dict:
        return {"sequence": list(actions)}

    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "lights": run({"action": "light.turn_on", "target": {"entity_id": "light.kitchen"}}),
                "fire": run({"action": "switch.turn_on", "target": {"entity_id": "switch.fireplace"}}),
                "limit": run({"action": "familylink.set_daily_limit", "data": {"child_id": "1", "daily_minutes": 9}}),
                "hearth": run({"action": "hearth.add_time", "data": {"minutes": 30}}),
                "templated": run({"action": "light.turn_on", "target": {"entity_id": "{{ 'light.kitchen' }}"}}),
                "heater_device": run({"action": "switch.turn_on", "target": {"device_id": ids["heater"]}}),
                "workshop_area": run({"action": "switch.turn_on", "target": {"area_id": ids["workshop"]}}),
                "kitchen_area": run({"action": "light.turn_on", "target": {"area_id": ids["kitchen"]}}),
                "by_label": run({"action": "switch.turn_off", "target": {"label_id": LABEL}}),
                "runs_fire": run({"action": "script.fire"}),
                "runs_cosy": run({"action": "scene.turn_on", "target": {"entity_id": "scene.cosy"}}),
                "applies": run({"action": "scene.apply", "data": {"entities": {"switch.fireplace": "on"}}}),
                "loops": run({"action": "script.loops"}),
            }
        },
    )
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": [
                {
                    "id": "dusk", "alias": "Dusk", "triggers": [{"trigger": "homeassistant", "event": "start"}],
                    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.kitchen"}}],
                },
                {
                    "id": "warm", "alias": "Warm", "triggers": [{"trigger": "homeassistant", "event": "start"}],
                    "actions": [{"action": "switch.turn_on", "target": {"entity_id": "switch.fireplace"}}],
                },
            ]
        },
    )
    await hass.async_block_till_done()
    names = [
        "lights", "fire", "limit", "hearth", "templated", "heater_device", "workshop_area", "kitchen_area",
        "by_label", "runs_fire", "runs_cosy", "applies", "loops",
    ]
    answer = await _ask(hass, [f"script.{n}" for n in names] + ["automation.dusk", "automation.warm"])
    assert _verdicts(answer) == {
        "script.lights": None,
        "script.fire": "blocked_member",
        "script.limit": "blocked_action",
        "script.hearth": "blocked_action",
        "script.templated": "template",
        "script.heater_device": "blocked_member",
        "script.workshop_area": "blocked_member",
        "script.kitchen_area": None,
        "script.by_label": "blocked_member",
        "script.runs_fire": "blocked_member",
        "script.runs_cosy": "blocked_member",
        "script.applies": "blocked_member",
        "script.loops": None,
        "automation.dusk": None,
        "automation.warm": "blocked_member",
    }
    # Calling a script by its own service is judged as the script
    assert (await _ask(hass, ["light.kitchen"], action="script.fire"))["action"] == {
        "allowed": False, "reason": "blocked_member"
    }
    assert (await _ask(hass, ["light.kitchen"], action="script.lights"))["action"] == {
        "allowed": True, "reason": None, "field_entities": []
    }


async def test_a_script_whose_config_cant_be_read_is_refused(hass: HomeAssistant) -> None:
    await _house(hass)
    # A script state with no script behind it (no config to read)
    hass.states.async_set("script.ghost", "off")
    assert _verdicts(await _ask(hass, ["script.ghost"])) == {"script.ghost": "unreadable"}


async def test_template_entities_are_judged_by_their_actions(hass: HomeAssistant) -> None:
    ids = await _house(hass)
    entities = er.async_get(hass)

    def template(object_id: str, domain: str, options: dict | None) -> str:
        entry = None
        if options is not None:
            entry = MockConfigEntry(domain="template", options={"name": object_id, **options})
            entry.add_to_hass(hass)
        made = entities.async_get_or_create(
            domain, "template", object_id, suggested_object_id=object_id, config_entry=entry
        )
        hass.states.async_set(made.entity_id, "off")
        return made.entity_id

    on = {"template_type": "switch", "value_template": "{{ is_state('light.kitchen', 'on') }}"}
    def turn_on(action: str, **step) -> dict:
        return {**on, "turn_on": [{"action": action, **step}]}

    template("lamp_wrapper", "switch", turn_on("light.turn_on", target={"entity_id": "light.kitchen"}))
    template("fire_wrapper", "switch", turn_on("switch.turn_on", target={"entity_id": "switch.fireplace"}))
    template("heater_wrapper", "switch", turn_on("switch.turn_on", target={"device_id": ids["heater"]}))
    template("templated_wrapper", "switch", turn_on("light.turn_on", data={"brightness": "{{ 3 }}"}))
    template("aimed_wrapper", "switch", turn_on("light.turn_on", target={"entity_id": "{{ 'light.kitchen' }}"}))
    template("yaml_wrapper", "switch", None)
    template("outside", "sensor", None)
    answer = await _ask(
        hass,
        [
            "switch.lamp_wrapper", "switch.fire_wrapper", "switch.heater_wrapper", "switch.templated_wrapper",
            "switch.aimed_wrapper",
            "switch.yaml_wrapper", "sensor.outside",
        ],
    )
    assert _verdicts(answer) == {
        "switch.lamp_wrapper": None,
        "switch.fire_wrapper": "blocked_member",
        "switch.heater_wrapper": "blocked_member",
        # A template in its data is fine; one in its target isn't
        "switch.templated_wrapper": None,
        "switch.aimed_wrapper": "template",
        "switch.yaml_wrapper": "unreadable",
        "sensor.outside": None,
    }


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("light.turn_on", None),
        ("lock.unlock", None),
        ("hearth.add_time", "hearth"),
        ("familylink.set_daily_limit", "screen_time"),
        ("microsoft_family_safety.block_app", "screen_time"),
        ("not an action", "unknown"),
    ],
)
async def test_the_action_is_judged_by_its_domain(hass: HomeAssistant, action, reason) -> None:
    await _house(hass)
    answer = await _ask(hass, ["light.kitchen"], action=action)
    assert answer["action"] == {"allowed": reason is None, "reason": reason}


async def test_any_user_may_ask_and_nothing_changes(hass: HomeAssistant, hass_read_only_user) -> None:
    await _house(hass)
    before = {s.entity_id: s.state for s in hass.states.async_all()}
    answer = await _ask(hass, ["light.kitchen"], context=Context(user_id=hass_read_only_user.id))
    assert answer["entities"]["light.kitchen"] == {"allowed": True, "reason": None}
    assert {s.entity_id: s.state for s in hass.states.async_all()} == before


async def test_a_change_is_announced_once_with_a_new_version(hass: HomeAssistant, monkeypatch) -> None:
    # A delay that only the test's own clock reaches: a busy machine's real second mustn't announce it early
    monkeypatch.setattr(kid_controls, "CHANGE_DELAY", 60.0)
    await _house(hass)
    events = async_capture_events(hass, kid_controls.EVENT_KID_CONTROLS_CHANGED)
    first = (await _ask(hass, ["light.kitchen"]))["version"]
    entities = er.async_get(hass)
    entities.async_update_entity("light.kitchen", labels={LABEL})
    entities.async_update_entity("lock.front_door", labels={LABEL})
    await hass.async_block_till_done()
    assert events == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert len(events) == 1 and events[0].data["version"] > first
    answer = await _ask(hass, ["light.kitchen"])
    assert answer["version"] == events[0].data["version"]
    assert _verdicts(answer) == {"light.kitchen": "kid_blocked"}
    # A scene's members changing is a change; its state alone isn't
    hass.states.async_set("scene.movie", "unknown", {"entity_id": ["light.kitchen"]})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert len(events) == 2
    hass.states.async_set("scene.movie", "2026-12-13T08:00:00", {"entity_id": ["light.kitchen"]})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert len(events) == 2


async def test_read_for_an_unknown_speaker_everyday_passes_and_serious_things_are_refused(hass: HomeAssistant) -> None:
    """voice_may's unknown speaker (T-170): kid_blocked still refuses unless the entity or its device is also
    voice_everyday; locks, the alarm, thermostats, water heaters, valves and garage, door and gate covers (or a cover
    with no class) are serious, and so is a script that reaches one or calls a high risk service."""
    ids = await _house(hass)
    labels, entities, devices = lr.async_get(hass), er.async_get(hass), dr.async_get(hass)
    labels.async_create("Voice everyday")
    other = hass.config_entries.async_entries("demo")[0]
    bed = devices.async_get_or_create(config_entry_id=other.entry_id, identifiers={("demo", "bed")}, name="Bed")
    devices.async_update_device(bed.id, labels={LABEL, kid_controls.EVERYDAY_LABEL})

    def add(domain: str, object_id: str, labels=(), attrs=None, device=None) -> str:
        entry = entities.async_get_or_create(
            domain, "demo", object_id, suggested_object_id=object_id, config_entry=other, device_id=device
        )
        entities.async_update_entity(entry.entity_id, labels=set(labels))
        hass.states.async_set(entry.entity_id, "off", attrs or {})
        return entry.entity_id

    add("switch", "floor", labels=(LABEL, kid_controls.EVERYDAY_LABEL))
    add("switch", "bed_motor", device=bed.id)
    add("cover", "blinds", attrs={"device_class": "shade"})
    add("cover", "gate", attrs={"device_class": "gate"})
    add("climate", "hall")
    add("water_heater", "tank")
    add("valve", "water_main")
    add("alarm_control_panel", "home")
    add("fan", "kitchen")
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "unlocks": {"sequence": [{"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}}]},
                "opens": {"sequence": [{"action": "homeassistant.turn_on", "target": {"entity_id": "cover.gate"}}]},
                "warms": {"sequence": [{"action": "climate.set_temperature", "data": {"temperature": 25}}]},
                "buys": {"sequence": [{"action": "shop.purchase", "data": {"item": "x"}}]},
                "restarts": {"sequence": [{"action": "homeassistant.restart"}]},
                "floor_on": {"sequence": [{"action": "switch.turn_on", "target": {"entity_id": "switch.floor"}}]},
                "fan_on": {"sequence": [{"action": "fan.turn_on", "target": {"entity_id": "fan.kitchen"}}]},
                "bed_preset": {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "{{ 'x.y' }}"}}]},
                "bed_save": {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "{{ 'x.y' }}"}}]},
            }
        },
    )
    await hass.async_block_till_done()
    # The bed's preset: kid_blocked and voice_everyday, a template inside; its save: kid_blocked only. A lock marked
    # everyday is still serious
    entities.async_update_entity("script.bed_preset", labels={LABEL, kid_controls.EVERYDAY_LABEL})
    entities.async_update_entity("script.bed_save", labels={LABEL})
    entities.async_update_entity("lock.front_door", labels={kid_controls.EVERYDAY_LABEL})
    want = {
        # Everyday
        "light.kitchen": None,
        "fan.kitchen": None,
        "cover.blinds": None,
        "switch.floor": None,
        "switch.bed_motor": None,
        "script.floor_on": None,
        "script.fan_on": None,
        "script.bed_preset": None,
        "script.bed_save": "kid_blocked",
        # kid_blocked and not everyday: as for a kid
        "switch.fireplace": "kid_blocked",
        "switch.heater": "kid_blocked",
        "switch.sam_paused": "hearth",
        # Serious
        "lock.front_door": "serious",
        "cover.garage_door": "serious",
        "cover.gate": "serious",
        "climate.hall": "serious",
        "water_heater.tank": "serious",
        "valve.water_main": "serious",
        "alarm_control_panel.home": "serious",
        "script.unlocks": "serious",
        "script.opens": "blocked_member",
        "script.warms": "serious",
        "script.buys": "serious",
        "script.restarts": "serious",
    }
    for entity_id, reason in want.items():
        assert kid_controls.refusal(hass, "homeassistant.turn_on", [entity_id], unknown_speaker=True) == reason, (
            entity_id
        )
    # The action alone: a lock's, a thermostat's, a purchase are serious; a cover's is judged by its cover
    for action, reason in (
        ("lock.unlock", "serious"), ("climate.set_temperature", "serious"), ("shop.buy_now", "serious"),
        ("cover.open_cover", None), ("fan.turn_on", None),
    ):
        assert kid_controls.refusal(hass, action, [], unknown_speaker=True) == reason, action
    # For a kid, nothing changes: voice_everyday doesn't pass kid_blocked, and locks and garage doors are allowed
    for entity_id, reason in (
        ("switch.floor", "kid_blocked"), ("switch.bed_motor", "kid_blocked"), ("lock.front_door", None),
        ("cover.garage_door", None), ("climate.hall", None), ("script.unlocks", None),
        ("script.bed_preset", "kid_blocked"),
    ):
        assert kid_controls.refusal(hass, "homeassistant.turn_on", [entity_id]) == reason, entity_id
    assert ids


async def test_templates_refuse_only_in_action_names_and_targets_and_kid_script_signs_a_script_off(
    hass: HomeAssistant,
) -> None:
    """The narrower template check (T-173): a template in a message or a condition is fine, one in an action name or a
    target refuses, and an entity id written in a template is judged. A script an adult labelled kid_script is signed
    off as a whole: its templated targets pass unless they list entities themselves, and kid_blocked on what it reaches
    is waived; Hearth's and the screen-time integrations' entities and services, a templated action name and kid_blocked
    on the script itself still refuse. An allowed script lists the fields it uses as entities (field_entities)."""
    ids = await _house(hass)
    lr.async_get(hass).async_create("Kid script")
    entities = er.async_get(hass)
    speaker = {"target": {"name": "Speaker", "required": True, "selector": {"entity": {"domain": "light"}}}}
    scripts = {
        # A template only in its data and conditions, a text field: allowed with or without the label
        "weather": {
            "fields": {"place": {"selector": {"text": {}}}},
            "sequence": [
                {"if": [{"condition": "template", "value_template": "{{ place != '' }}"}],
                 "then": [{"action": "notify.notify", "data": {"message": "Weather in {{ place }}"}}]},
            ],
        },
        "named_action": {"sequence": [{"action": "{{ 'light.turn_on' }}", "target": {"entity_id": "light.kitchen"}}]},
        "speaker": {"fields": speaker, "sequence": [
            {"action": "light.turn_on", "target": {"entity_id": "{{ target }}"}},
        ]},
        # A text field that becomes an area through a variable; a select field that only picks a value
        "room": {
            "fields": {"room": {"selector": {"text": {}}}, "level": {"selector": {"select": {"options": ["a", "b"]}}}},
            "sequence": [
                {"variables": {"where": "{{ room | lower }}", "bright": "{{ 255 if level == 'a' else 9 }}"}},
                {"action": "light.turn_on", "target": {"area_id": "{{ where }}"}, "data": {"brightness": "{{ bright }}"}},
            ],
        },
        "every_light": {"sequence": [
            {"variables": {"all": "{{ states.light | map(attribute='entity_id') | list }}"}},
            {"action": "light.turn_off", "target": {"entity_id": "{{ all }}"}},
        ]},
        "by_attribute": {"sequence": [
            {"action": "light.turn_off", "target": {"entity_id": "{{ state_attr('light.kitchen', 'entity_id') }}"}},
        ]},
        "whole_target": {"sequence": [{"action": "light.turn_on", "target": "{{ {'entity_id': 'light.kitchen'} }}"}]},
        # Good Night: lights, the fireplace (kid_blocked), the lock, a kid_blocked device and area
        "bedtime": {"sequence": [
            {"action": "light.turn_off", "target": {"entity_id": "light.kitchen", "area_id": ids["workshop"]}},
            {"action": "switch.turn_off", "target": {"entity_id": "switch.fireplace", "device_id": ids["heater"]}},
            {"action": "lock.lock", "target": {"entity_id": "lock.front_door"}},
        ]},
        "signed_hearth": {"sequence": [{"action": "hearth.add_time", "data": {"minutes": 30}}]},
        "signed_paused": {"sequence": [{"action": "switch.turn_on", "target": {"entity_id": "switch.sam_paused"}}]},
        "signed_hidden": {"sequence": [
            {"variables": {"which": "{{ 'switch.sam_paused' if true else 'light.kitchen' }}"}},
            {"action": "switch.turn_on", "target": {"entity_id": "{{ which }}"}},
        ]},
        "reads_fire": {"sequence": [{"action": "notify.notify", "data": {"message": "{{ states('switch.fireplace') }}"}}]},
        # Its data becomes another script's fields, and so its targets
        "calls_speaker": {"sequence": [{"action": "script.speaker", "data": {"target": "{{ 'light.kitchen' }}"}}]},
        "blocked_signed": {"sequence": [{"action": "light.turn_on", "target": {"entity_id": "light.kitchen"}}]},
    }
    assert await async_setup_component(hass, "script", {"script": scripts})
    await hass.async_block_till_done()
    names = list(scripts)
    unsigned = await _ask(hass, [f"script.{n}" for n in names] + ["light.kitchen"])
    assert _verdicts(unsigned) == {
        "script.weather": None,
        "script.named_action": "template",
        "script.speaker": "template",
        "script.room": "template",
        "script.every_light": "template",
        "script.by_attribute": "template",
        "script.whole_target": "template",
        "script.bedtime": "blocked_member",
        "script.signed_hearth": "blocked_action",
        "script.signed_paused": "blocked_member",
        "script.signed_hidden": "template",
        "script.reads_fire": "blocked_member",
        "script.calls_speaker": "template",
        "script.blocked_signed": None,
        "light.kitchen": None,
    }
    assert unsigned["entities"]["script.weather"]["field_entities"] == []
    assert "field_entities" not in unsigned["entities"]["light.kitchen"]
    assert "field_entities" not in unsigned["entities"]["script.speaker"]

    for name in names:
        entities.async_update_entity(f"script.{name}", labels={kid_controls.KID_SCRIPT_LABEL})
    entities.async_update_entity("script.blocked_signed", labels={kid_controls.KID_SCRIPT_LABEL, LABEL})
    signed = await _ask(hass, [f"script.{n}" for n in names])
    assert _verdicts(signed) == {
        "script.weather": None,
        "script.named_action": "template",
        "script.speaker": None,
        "script.room": None,
        "script.every_light": "template",
        "script.by_attribute": "template",
        "script.whole_target": None,
        "script.bedtime": None,
        "script.signed_hearth": "blocked_action",
        "script.signed_paused": "blocked_member",
        "script.signed_hidden": "blocked_member",
        "script.reads_fire": None,
        "script.calls_speaker": None,
        "script.blocked_signed": "kid_blocked",
    }
    fields = {n: v.get("field_entities") for n, v in signed["entities"].items() if v["allowed"]}
    assert fields == {
        "script.weather": [],
        "script.speaker": ["target"],
        "script.room": ["room"],
        "script.whole_target": [],
        "script.bedtime": [],
        "script.reads_fire": [],
        "script.calls_speaker": [],
    }
    # Its own service: judged as the script, with its fields
    assert (await _ask(hass, ["light.kitchen"], action="script.speaker"))["action"] == {
        "allowed": True, "reason": None, "field_entities": ["target"]
    }
    # The fireplace on its own is still kid_blocked; an unknown speaker still may not lock the door through it
    assert _verdicts(await _ask(hass, ["switch.fireplace"])) == {"switch.fireplace": "kid_blocked"}
    assert kid_controls.refusal(hass, "script.turn_on", ["script.bedtime"]) is None
    assert kid_controls.refusal(hass, "script.turn_on", ["script.bedtime"], unknown_speaker=True) == "serious"


async def test_an_area_targeted_by_an_entity_domains_action_reaches_only_that_domains_entities(
    hass: HomeAssistant,
) -> None:
    """light.turn_off on an area acts only on its lights, as Home Assistant does: Hearth's own TV switch in the same
    room doesn't refuse it, but a switch.turn_off or homeassistant.turn_off on that room, or a condition reading the
    room's device, still reaches it."""
    ids = await _house(hass)
    entities = er.async_get(hass)
    entities.async_update_entity("switch.sam_paused", area_id=ids["kitchen"])
    off = {"target": {"area_id": ids["kitchen"]}}
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "lights_off": {"sequence": [{"action": "light.turn_off", **off}]},
                "switches_off": {"sequence": [{"action": "switch.turn_off", **off}]},
                "all_off": {"sequence": [{"action": "homeassistant.turn_off", **off}]},
                "lights_then_switches": {"sequence": [
                    {"action": "light.turn_off", **off}, {"action": "switch.turn_off", **off},
                ]},
            }
        },
    )
    await hass.async_block_till_done()
    names = ["lights_off", "switches_off", "all_off", "lights_then_switches"]
    assert _verdicts(await _ask(hass, [f"script.{n}" for n in names])) == {
        "script.lights_off": None,
        "script.switches_off": "blocked_member",
        "script.all_off": "blocked_member",
        "script.lights_then_switches": "blocked_member",
    }


async def test_a_signed_script_passes_a_kid_blocked_template_switch_as_it_is(hass: HomeAssistant) -> None:
    """Good Night (2026-12-20): a kid_script turns off the gas fireplace and the floor heat, template switches made in
    YAML and labelled kid_blocked. Signed off, they pass as they are (their insides unread); unsigned, the label still
    refuses them; an unlabelled YAML template switch is still unreadable; a kid_blocked script it reaches is still
    read; a light.turn_off on a room with Hearth's TV in it reaches only its lights."""
    ids = await _house(hass)
    lr.async_get(hass).async_create("Kid script")
    # Home Assistant 2026.12 refuses an entity label that isn't in the label registry
    lr.async_get(hass).async_create("Voice everyday")
    entities = er.async_get(hass)
    entities.async_update_entity("switch.sam_paused", area_id=ids["kitchen"])

    def yaml_switch(object_id: str, labels=()) -> str:
        made = entities.async_get_or_create("switch", "template", object_id, suggested_object_id=object_id)
        entities.async_update_entity(made.entity_id, labels=set(labels))
        hass.states.async_set(made.entity_id, "on")
        return made.entity_id

    fire = yaml_switch("gas_fire", labels=(LABEL,))
    floor = yaml_switch("floor_heat", labels=(LABEL, "voice_everyday"))
    loose = yaml_switch("loose_wrapper")
    off = {"action": "switch.turn_off"}
    assert await async_setup_component(hass, "script", {"script": {
        "good_night": {"sequence": [
            {"action": "light.turn_off", "target": {"area_id": [ids["kitchen"]]}, "continue_on_error": True},
            {**off, "target": {"entity_id": [fire, floor]}},
            {"action": "lock.lock", "target": {"entity_id": "lock.front_door"}},
        ]},
        "loose": {"sequence": [{**off, "target": {"entity_id": loose}}]},
        "blocked_inner": {"sequence": [{"action": "hearth.add_time", "data": {"minutes": 5}}]},
        "calls_inner": {"sequence": [{"action": "script.blocked_inner"}]},
        "unsigned_night": {"sequence": [{**off, "target": {"entity_id": [fire]}}]},
    }})
    await hass.async_block_till_done()
    entities.async_update_entity("script.blocked_inner", labels={LABEL})
    for name in ("good_night", "loose", "calls_inner"):
        entities.async_update_entity(f"script.{name}", labels={"kid_script"})
    answer = await _ask(hass, ["script.good_night", "script.loose", "script.calls_inner", "script.unsigned_night", fire])
    assert _verdicts(answer) == {
        "script.good_night": None,
        "script.loose": "blocked_member",
        "script.calls_inner": "blocked_member",
        "script.unsigned_night": "blocked_member",
        fire: "kid_blocked",
    }
    assert answer["entities"]["script.good_night"]["field_entities"] == []


async def test_a_signed_script_passes_a_kid_blocked_script_it_runs_with_plain_values(hass: HomeAssistant) -> None:
    """The bed scripts (2026-12-20): a kid_script runs a kid_blocked script that runs another, passing a number it
    works out with state_attr. A templated value for a field the called script declares and doesn't use as an
    entity (a number, a select) is a value, not a target: signed off it passes. Unsigned it is still `template`;
    one for an entity field that lists entities, or for a field the script doesn't declare, is still `template`;
    a Hearth call in the nested script is still refused; the nested script itself is still kid_blocked."""
    await _house(hass)
    lr.async_get(hass).async_create("Kid script")
    entities = er.async_get(hass)
    hass.states.async_set("sensor.settings", "ok", {"timeout": 60})
    hass.states.async_set("input_text.left_state", "{}")
    expected = "{{ state_attr('sensor.settings', 'timeout') | float(60) }}"
    steps = {
        "flatten": "settle", "flatten_unsigned": "settle", "flatten_aimed": "settle_aimed",
        "flatten_undeclared": "settle_undeclared", "flatten_hearth": "settle_hearth",
    }
    assert await async_setup_component(hass, "script", {"script": {
        "wait_idle": {
            "fields": {
                "side": {"selector": {"select": {"options": ["left", "right"]}}},
                "expected_s": {"selector": {"number": {"min": -1, "max": 120}}},
            },
            "sequence": [
                {"variables": {"ent": "input_text.{{ side }}_state"}},
                {"action": "input_text.set_value", "target": {"entity_id": "{{ ent }}"}, "data": {"value": "x"}},
                {"delay": {"seconds": "{{ expected_s | float(0) }}"}},
            ],
        },
        "aim": {
            "fields": {"target": {"selector": {"entity": {}}}},
            "sequence": [{"action": "light.turn_on", "target": {"entity_id": "{{ target }}"}}],
        },
        "settle": {"sequence": [
            {"variables": {"expected": expected}},
            {"action": "script.wait_idle", "data": {"side": "left", "expected_s": "{{ expected }}"}},
        ]},
        "settle_aimed": {"sequence": [
            {"action": "script.aim", "data": {"target": "{{ label_entities('lamps') | first }}"}},
        ]},
        "settle_undeclared": {"sequence": [
            {"action": "script.wait_idle", "data": {"other": expected}},
        ]},
        "settle_hearth": {"sequence": [
            {"action": "script.wait_idle", "data": {"expected_s": expected}},
            {"action": "hearth.add_time", "data": {"minutes": 5}},
        ]},
        **{name: {"sequence": [{"action": f"script.{inner}"}]} for name, inner in steps.items()},
    }})
    await hass.async_block_till_done()
    for name in ("wait_idle", "aim", "settle", "settle_aimed", "settle_undeclared", "settle_hearth"):
        entities.async_update_entity(f"script.{name}", labels={LABEL})
    for name in steps:
        if name != "flatten_unsigned":
            entities.async_update_entity(f"script.{name}", labels={"kid_script"})
    answer = await _ask(hass, [f"script.{name}" for name in steps] + ["script.settle"])
    assert _verdicts(answer) == {
        "script.flatten": None,
        "script.flatten_unsigned": "blocked_member",
        "script.flatten_aimed": "blocked_member",
        "script.flatten_undeclared": "blocked_member",
        "script.flatten_hearth": "blocked_member",
        "script.settle": "kid_blocked",
    }
