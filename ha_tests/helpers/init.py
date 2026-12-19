"""Builders shared by the tests, moved from test_init.py (which re-exports them)."""


from datetime import timedelta
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.limits import STARTER_VIDEO_APPS

VIDEO_POOL = {"id": "video", "name": "Video", "apps": sorted(STARTER_VIDEO_APPS), "category": "video"}

TV_ID = "tv-0123456789abcdef"
PHONE_ID = "phone-0123456789abcd"
NONCE = "n" * 40
STATUS = {
    "screen": "on",
    "state": "playing",
    "app": "Example TV",
    "app_package": "com.example.tv",
    "media_title": "Episode 1",
    "profile": "Alex",
    "profile_id": "user:0",
    "kids_profile": False,
    "screen_time_up": False,
    "seconds_today": 600,
}


async def _set_up(hass: HomeAssistant):
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Home"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    # The built-in Video pool is retired; the tests' household keeps a Video pool of its own, as a household that
    # budgeted Video does after retire_video (the old starter list and Android's video apps)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "groups": [dict(VIDEO_POOL)]})
    await hass.async_block_till_done()
    return entry


async def _video_apps(hass: HomeAssistant, apps: list[str]) -> None:
    """Adds apps to the tests' own Video pool (as an adult would in its list)."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    groups = [
        {**g, "apps": [*g["apps"], *apps]} if g["id"] == "video" else g for g in entry.options.get("groups", [])
    ]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "groups": groups})
    await hass.async_block_till_done()


async def _pair(hass: HomeAssistant, client, device_id: str = TV_ID, kind: str = "tv", name: str = "Kitchen") -> str:
    """Pairs a device as an administrator would, and returns its secret."""
    response = await client.post(
        "/api/hearth/pair",
        json={
            "device_id": device_id,
            "kind": kind,
            "name": name,
            "model": "Example box",
            "version": "2026.10.85",
            "nonce": NONCE,
        },
    )
    assert response.status == 200
    started = await response.json()
    assert len(started["code"]) == 6
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "confirm"

    pending = await client.get(f"/api/hearth/pair/{started['pairing_id']}", headers={"X-Hearth-Nonce": NONCE})
    assert (await pending.json())["status"] == "pending"

    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "paired"
    await hass.async_block_till_done()

    approved = await client.get(f"/api/hearth/pair/{started['pairing_id']}", headers={"X-Hearth-Nonce": NONCE})
    body = await approved.json()
    assert body["status"] == "approved"
    assert body["device_id"] == device_id
    # Where Home Assistant answers, for a phone's own sign-in (none known in a test)
    assert set(body["urls"]) == {"internal", "external"}
    # A TV is nobody's
    assert body["person"] is None and body["role"] is None
    # Handed over once
    again = await client.get(f"/api/hearth/pair/{started['pairing_id']}", headers={"X-Hearth-Nonce": NONCE})
    assert again.status == 404
    return body["secret"]


async def _post(client, secret: str | None, body=STATUS, device_id: str = TV_ID):
    headers = {"X-Hearth-Secret": secret} if secret else {}
    return await client.post(f"/api/hearth/device/{device_id}/status", json=body, headers=headers)

