"""Settings each look reads apply live, without a reload (review item 4); any other change still reloads."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.hearth import live_options
from custom_components.hearth.backstop import CONF_FL_BACKSTOP_MARGIN
from custom_components.hearth.const import CONF_ROLES, DOMAIN
from custom_components.hearth.presence_rules import CONF_AWAY_MESSAGES_APPS
from helpers.init import _set_up


async def test_a_live_setting_applies_with_a_look_not_a_reload(hass: HomeAssistant) -> None:
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    entry = await _set_up(hass)
    hub = entry.runtime_data
    looks = []
    recompute = hub.household.recompute
    hub.household.recompute = lambda: (looks.append(1), recompute())
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_AWAY_MESSAGES_APPS: {"person.sam": ["com.example.chat"]}}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is hub and looks == [1]
    assert hub.household.away.added("person.sam") == ["com.example.chat"]
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_FL_BACKSTOP_MARGIN: 30})
    await hass.async_block_till_done()
    assert entry.runtime_data is hub and looks == [1, 1]
    assert hub.household.backstop.margin() == 30
    # A title alone: nothing to do
    hass.config_entries.async_update_entry(entry, title="Home")
    await hass.async_block_till_done()
    assert entry.runtime_data is hub and looks == [1, 1]


async def test_any_other_change_reloads(hass: HomeAssistant) -> None:
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    entry = await _set_up(hass)
    hub = entry.runtime_data
    # A live setting and a roles change together: a reload
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_FL_BACKSTOP_MARGIN: 45, CONF_ROLES: {"person.sam": "kid"}}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is not hub
    hub = entry.runtime_data
    # The entry's data (a device paired, say): a reload
    hass.config_entries.async_update_entry(entry, data={**entry.data, "marker": 1})
    await hass.async_block_till_done()
    assert entry.runtime_data is not hub
    assert hass.config_entries.async_loaded_entries(DOMAIN) == [entry]


def test_the_live_settings_are_only_ones_read_on_each_look() -> None:
    # Adding one here means: nothing made at setup reads it, and no entity or listener comes or goes with it
    assert live_options() == {
        "always_allowed", "always_allowed_bedtime", "ask_notify", "fl_backstop_margin", "app_groups", "youtube_band",
        "late_devices", "away_messages", "away_messages_apps", "suggest_push", "voice",
    }
