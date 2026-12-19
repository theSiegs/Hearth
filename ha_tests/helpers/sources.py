"""Builders shared by the tests, moved from test_sources.py (which re-exports them)."""


from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.sources import Source, normalize, totals_reading
from helpers.init import TV_ID
from helpers.people import _household_with_sam

PHONE_SENSOR = "sensor.sam_phone_daily_screen_time"
SWITCH_SENSOR = "sensor.sam_switch_used_screen_time"
XBOX_SENSOR = "sensor.sam_now_playing"
ALEX_SWITCH = "sensor.alex_switch_game"


async def _option(hass: HomeAssistant, step: str, data: dict) -> None:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})
    assert result["type"] is FlowResultType.FORM, result
    result = await hass.config_entries.options.async_configure(result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


def _family_safety_child(hass: HomeAssistant, account: str = "123456") -> tuple[str, str, str]:
    """A Family Safety child as upstream's integration has it: Screen Time, Xbox Screen Time and Applications sensors
    on the child's account device (no `apps` attribute anywhere)."""
    fs_entry = MockConfigEntry(domain="microsoft_family_safety")
    fs_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=fs_entry.entry_id, identifiers={("microsoft_family_safety", account)}
    )
    registry = er.async_get(hass)
    found = [
        registry.async_get_or_create(
            "sensor",
            "microsoft_family_safety",
            f"{fs_entry.entry_id}_{account}_{key}",
            suggested_object_id=name,
            config_entry=fs_entry,
            device_id=device.id,
        ).entity_id
        for key, name in (("screentime", "sam_screen_time"), ("xbox_screentime", "sam_xbox_screen_time"), ("app_count", "sam_applications"))
    ]
    return found[0], found[1], found[2]


def _applications(racing_minutes: float) -> list[dict]:
    return [
        {"app_id": "x:xboxplt:1111", "app_name": "Racing Game", "blocked": False, "icon": "https://example.com/r.png", "usage_minutes": racing_minutes},
        {"app_id": "appx:Example.Paint", "app_name": "Paint", "blocked": False, "icon": None, "usage_minutes": 5.0},
        # A Windows Store app: x: but windowsplt, so never the Xbox's
        {"app_id": "x:windowsplt:2222", "app_name": "Calculator", "blocked": False, "icon": None, "usage_minutes": 0},
        {"app_id": "win32:notepad.exe", "app_name": "Notepad", "blocked": True, "icon": None, "usage_minutes": 0},
    ]


async def _minutes_pass(hass: HomeAssistant, freezer, minutes: int) -> None:
    for _ in range(minutes):
        freezer.tick(timedelta(minutes=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()


# A kid's phone both on Family Link and paired with Hearth (Glint): one device by its model

FL_MODEL = "EX-1000"


def _family_link_phone(
    hass: HomeAssistant, name: str, device_id: str, minutes: int, model: str | None = FL_MODEL
) -> str:
    """A Family Link device's Daily screen time sensor on its Home Assistant device (model [model])."""
    fl_entry = MockConfigEntry(domain="familylink")
    fl_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=fl_entry.entry_id, identifiers={("familylink", f"42_{device_id}")}, manufacturer="Google",
        model=model,
    )
    entity_id = er.async_get(hass).async_get_or_create(
        "sensor", "familylink", f"42_{device_id}_screen_time", suggested_object_id=f"{name}_daily_screen_time",
        config_entry=fl_entry, device_id=device.id,
    ).entity_id
    hass.states.async_set(
        entity_id, str(minutes), {"unit_of_measurement": "min", "child_id": "42", "device_id": device_id}
    )
    return entity_id


async def _sam_s_hearth_phone(hass: HomeAssistant, client, freezer, model: str = FL_MODEL) -> None:
    """Sam's phone paired with Hearth (its own name, not Family Link's), 20 minutes today."""
    from helpers.init import NONCE, PHONE_ID, _post
    from helpers.people import _today

    freezer.tick(timedelta(seconds=11))
    response = await client.post(
        "/api/hearth/pair",
        json={"device_id": PHONE_ID, "kind": "mobile", "name": "The phone", "model": model, "nonce": NONCE},
    )
    pairing_id = (await response.json())["pairing_id"]
    await hass.async_block_till_done()
    flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]
    await hass.config_entries.flow.async_configure(flow["flow_id"], {"person": "person.sam"})
    await hass.async_block_till_done()
    secret = (await (await client.get(f"/api/hearth/pair/{pairing_id}", headers={"X-Hearth-Nonce": NONCE})).json())[
        "secret"
    ]
    await _post(client, secret, body={"screen": "on", "day": _today(), "seconds_today": 0}, device_id=PHONE_ID)
    await _post(client, secret, body={"screen": "on", "day": _today(), "seconds_today": 1200}, device_id=PHONE_ID)
    await hass.async_block_till_done()

