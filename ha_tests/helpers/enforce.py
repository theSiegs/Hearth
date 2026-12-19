"""Builders shared by the tests, moved from test_enforce.py (which re-exports them)."""


from datetime import datetime, timedelta

import pytest
import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events, async_fire_time_changed, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import enforce
from custom_components.hearth.const import DOMAIN
from custom_components.hearth.enforce import essential, hours_to_midnight
from helpers.init import _video_apps
from helpers.people import _household_with_sam
from helpers.sources import _option

FAMILY_LINK = "sensor.sam_family_link_daily_screen_time"
FAMILY_SAFETY = "sensor.sam_family_safety_account_info"


@pytest.fixture(autouse=True)
def settled(monkeypatch):
    """Tests don't wait out the minutes after a start in which nothing is let go."""
    monkeypatch.setattr(enforce, "SETTLE", timedelta(0))


async def _budget(hass: HomeAssistant, group: str, minutes: int) -> None:
    await hass.services.async_call(
        DOMAIN, "set_budget", {"person": "person.sam", "group": group, "minutes": minutes}, blocking=True
    )
    await hass.async_block_till_done()


async def _bonus(hass: HomeAssistant, group: str, minutes: int) -> None:
    await hass.services.async_call(
        DOMAIN, "add_bonus", {"person": "person.sam", "group": group, "minutes": minutes}, blocking=True
    )
    await hass.async_block_till_done()


async def _add_enforcer(hass: HomeAssistant, raw: dict) -> None:
    """An enforcer straight into the options (a typed-in Family Safety account id, which the form's entity picker
    doesn't take)."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    enforce_list = [e for e in entry.options.get("enforce", []) if e.get("person") != raw["person"]] + [raw]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "enforce": enforce_list})
    await hass.async_block_till_done()


def _family_link(hass: HomeAssistant):
    return async_mock_service(hass, "familylink", "pause_app"), async_mock_service(hass, "familylink", "resume_app")


def _older_family_safety(hass: HomeAssistant) -> tuple[list[ServiceCall], list[ServiceCall]]:
    """Family Safety before entity_id and until: account_id and duration_hours only."""
    locked: list[ServiceCall] = []
    unlocked: list[ServiceCall] = []

    async def lock(call: ServiceCall) -> None:
        locked.append(call)

    async def unlock(call: ServiceCall) -> None:
        unlocked.append(call)

    platform = vol.In(["Windows", "Xbox", "Mobile"])
    hass.services.async_register(
        "microsoft_family_safety",
        "lock_platform",
        lock,
        schema=vol.Schema(
            {vol.Required("account_id"): str, vol.Required("platform"): platform, vol.Optional("duration_hours"): int}
        ),
    )
    hass.services.async_register(
        "microsoft_family_safety",
        "unlock_platform",
        unlock,
        schema=vol.Schema({vol.Required("account_id"): str, vol.Required("platform"): platform}),
    )
    return locked, unlocked


def _family_safety_apps(hass: HomeAssistant):
    async_mock_service(hass, "microsoft_family_safety", "lock_platform")
    async_mock_service(hass, "microsoft_family_safety", "unlock_platform")
    return (
        async_mock_service(hass, "microsoft_family_safety", "pause_app"),
        async_mock_service(hass, "microsoft_family_safety", "resume_app"),
    )


NINTENDO_LIMIT = "number.sam_s_switch_max_screentime_today"
NINTENDO_SUSPEND = "switch.sam_s_switch_suspend_software"
NINTENDO_MODE = "select.sam_s_switch_restriction_mode"


def _nintendo_switch(hass: HomeAssistant, limit: str = "120", suspend: str = "off", mode: str = "daily") -> None:
    """A Switch as Nintendo Switch Parental Controls makes it: one device, its entities keyed by the device id."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    nintendo = MockConfigEntry(domain="nintendo_parental_controls")
    nintendo.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=nintendo.entry_id, identifiers={("nintendo_parental_controls", "abc123")}, name="Sam's Switch"
    )
    registry = er.async_get(hass)
    for entity_id, key, state in (
        (NINTENDO_LIMIT, "today_max_screentime", limit),
        (NINTENDO_SUSPEND, "suspend_software", suspend),
        (NINTENDO_MODE, "timer_mode", mode),
    ):
        domain, object_id = entity_id.split(".")
        registry.async_get_or_create(
            domain, "nintendo_parental_controls", f"abc123_{key}", device_id=device.id, suggested_object_id=object_id
        )
        hass.states.async_set(entity_id, state)


def _nintendo_services(hass: HomeAssistant):
    """After the household is set up: Hearth's number platform brings number.set_value of its own."""
    return (
        async_mock_service(hass, "number", "set_value"),
        async_mock_service(hass, "switch", "turn_on"),
        async_mock_service(hass, "switch", "turn_off"),
    )


async def _pause(hass: HomeAssistant, **data) -> None:
    await hass.services.async_call(DOMAIN, "pause", {"people": ["person.sam"], **data}, blocking=True)
    await hass.async_block_till_done()


async def _pause_end(hass: HomeAssistant, **data) -> None:
    await hass.services.async_call(DOMAIN, "pause_end", {"people": ["person.sam"], **data}, blocking=True)
    await hass.async_block_till_done()


FL_DAILY_LIMIT_SWITCH = "switch.sam_family_link_daily_limit"


async def _family_link_lock_setup(hass: HomeAssistant, hass_client_no_auth, switch: str):
    """Sam's Family Link child (42) with today's limit 120 and the child's Daily Limit switch in [switch]."""
    from homeassistant.helpers import entity_registry as er

    _family_link(hass)
    limits = async_mock_service(hass, "familylink", "set_daily_limit")
    turned_on = async_mock_service(hass, "switch", "turn_on")
    turned_off = async_mock_service(hass, "switch", "turn_off")
    er.async_get(hass).async_get_or_create(
        "switch", "familylink", "familylink_42_daily_limit", suggested_object_id="sam_family_link_daily_limit"
    )
    hass.states.async_set(FL_DAILY_LIMIT_SWITCH, switch, {"child_id": "42"})
    await _household_with_sam(hass, hass_client_no_auth)
    hass.states.async_set(
        FAMILY_LINK,
        "20",
        {"unit_of_measurement": "min", "child_id": "42", "apps": [{"package": "com.example.chat", "minutes": 20}]},
    )
    weekday = enforce.WEEKDAYS[dt_util.now().weekday()]
    hass.states.async_set(f"number.sam_family_link_{weekday}_limit", "120", {"child_id": "42"})
    await _option(hass, "add_source", {"entity_id": FAMILY_LINK, "person": "person.sam"})
    await _option(hass, "enforce", {"person": "person.sam", "family_link": FAMILY_LINK, "fl_backstop": False})
    return limits, turned_on, turned_off, weekday

