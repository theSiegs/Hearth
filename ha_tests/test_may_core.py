"""The "may I" answers' shared core, their aliases and hearth.assurance_table (may.py, docs/contracts/may.md)."""

from __future__ import annotations

import pytest
import voluptuous as vol

from homeassistant.core import HomeAssistant

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.may import CONTRACT, CORE, ROWS, STEP_UPS
from helpers.init import _set_up


async def _call(hass: HomeAssistant, service: str, data: dict) -> dict:
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


async def _household(hass: HomeAssistant) -> None:
    from homeassistant.helpers import label_registry as lr

    hass.states.async_set("person.alex", "home", {"friendly_name": "Alex"})
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    entry = await _set_up(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "roles": {"person.alex": "adult", "person.sam": "kid"}}
    )
    await hass.async_block_till_done()
    lr.async_get(hass).async_create("Kid blocked")
    hass.states.async_set("light.kitchen", "off")
    await hass.async_block_till_done()


async def test_all_three_answers_carry_the_core(hass: HomeAssistant) -> None:
    await _household(hass)
    voice = await _call(hass, "voice_may", {"action": "light.turn_on", "person": "person.alex", "confidence": 0.95})
    act = await _call(hass, "may_act_as", {"action": "media_player.play_media", "target": "person.sam", "via": "voice"})
    kid = await _call(hass, "kid_may_control", {"entity_id": ["light.kitchen"], "action": "light.turn_on"})
    for answer in (voice, act, kid):
        assert set(CORE) <= set(answer), set(CORE) - set(answer)
        assert answer["contract"] == CONTRACT and answer["ready"] is True
        assert answer["step_up"] in (*STEP_UPS, None)
    assert kid["allowed"] is True and kid["reason"] is None
    # The old fields are all still there
    assert {"role", "risk", "would_allow", "enforced"} <= set(voice)
    assert {"act_as", "step_up_accepts", "actor_role"} <= set(act)
    assert {"version", "entities", "action"} <= set(kid)


async def test_kid_may_control_s_core_is_its_first_refusal(hass: HomeAssistant) -> None:
    await _household(hass)
    kid = await _call(hass, "kid_may_control", {"entity_id": ["light.kitchen"], "action": "hearth.add_time"})
    assert kid["allowed"] is False and kid["reason"] == kid["action"]["reason"] is not None
    kid = await _call(hass, "kid_may_control", {"entity_id": ["light.kitchen", "switch.hearth_x"]})
    assert kid["allowed"] is (all(e["allowed"] for e in kid["entities"].values()))


async def test_the_aliases_work_and_never_disagree(hass: HomeAssistant) -> None:
    await _household(hass)
    by_alias = await _call(hass, "voice_may", {"action": "light.turn_on", "actor": "person.alex",
                                               "actor_source": "voice_id", "confidence": 0.95})
    by_name = await _call(hass, "voice_may", {"action": "light.turn_on", "person": "person.alex",
                                              "source": "voice_id", "confidence": 0.95})
    assert (by_alias["role"], by_alias["level"]) == (by_name["role"], by_name["level"]) == ("adult", 2)
    with pytest.raises(vol.Invalid):
        await _call(hass, "voice_may", {"action": "light.turn_on", "person": "person.alex", "actor": "person.sam"})
    kid = await _call(hass, "kid_may_control", {"entity_ids": ["light.kitchen"]})
    assert list(kid["entities"]) == ["light.kitchen"]


async def test_the_assurance_table(hass: HomeAssistant) -> None:
    await _household(hass)
    table = await _call(hass, "assurance_table", {})
    assert table["contract"] == CONTRACT
    assert [level["level"] for level in table["levels"]] == [0, 1, 2, 3]
    assert table["floors"] == {"low": 0.5, "medium": 0.55, "high": 0.65}
    assert table["step_ups"] == list(STEP_UPS)
    assert [row["id"] for row in table["rows"]] == [row["id"] for row in ROWS]
    kids_limits = next(row for row in table["rows"] if row["id"] == "kids_limits")
    assert kids_limits["kid"] == "approval" and "assure" in kids_limits["by"]
    security = next(row for row in table["rows"] if row["id"] == "security_system")
    assert "assure" not in security["by"]
