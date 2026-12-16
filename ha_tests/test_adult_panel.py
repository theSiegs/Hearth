"""Hearth's page for every adult (panel.py, weekly_ws.py, auth.ws_adults_only): an adult on Hearth's page who isn't an
administrator uses the page's everyday commands; the settings that wire Hearth to the house stay an administrator's;
a kid's login is refused everything."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized

from custom_components.hearth import panel
from custom_components.hearth.const import DOMAIN

from test_adult_offer import SAM, _household, _options, _ws_as

# Every command the page sends that any adult may use
EVERYDAY = (
    "hearth/config",
    "hearth/config/set",
    "hearth/apps/category",
    "hearth/budget",
    "hearth/parent_pin",
    "hearth/nintendo/bonus",
    "hearth/nintendo/bonus_cancel",
    "hearth/nintendo/apps",
    "hearth/nintendo/app_allowed",
    "hearth/nintendo/let_play",
    "hearth/schedule/get",
    "hearth/schedule/set",
    "hearth/schedule/copy",
    "hearth/schedule/undo",
    "hearth/schedule/today",
    "hearth/schedule/resume",
    "hearth/schedule/mode",
    "hearth/schedule/mode/remove",
    "hearth/schedule/bedtime",
    "hearth/schedule/sync",
    "hearth/schedule/sync/start",
    "hearth/schedule/sync/offer",
    "hearth/outside/answer",
)
# A parent's settings: any adult sets them. Each key of the page's settings is in this list or in ADMIN_KEYS.
PARENT_KEYS = {
    "groups",
    "group_apps",
    "outside_all",
    "inside_all",
    "app_groups",
    "catalog_pools",
    "away_messages",
    "away_messages_apps",
    "block_unsupported_browsers",
    "block_ai_companions",
    "always_allowed",
    "always_allowed_bedtime",
    "fl_backstop",
    "fl_backstop_margin",
    "titles",
    "school_days",
    "suggest_push",
    "ask_notify_off",
    "ask_deep_link",
    # A kid's YouTube band (youtube_band.py)
    "youtube_band",
    # A kid's devices kept open past bedtime every night (late_devices.py)
    "late_devices",
}


async def _people(hass: HomeAssistant):
    """Alex (an administrator), Jordan (an adult on Hearth's page, not an administrator) and Sam (a kid with a login)."""
    alex, jordan, _sent = await _household(hass)
    kid = await hass.auth.async_create_user("Sam", group_ids=["system-users"])
    hass.states.async_set(SAM, "home", {"friendly_name": "Sam", "user_id": kid.id})
    await _options(hass, roles={SAM: "kid", "person.alex": "adult", "person.jordan": "adult"})
    return alex, jordan, kid


async def _ask(ws, n: int, message: dict) -> dict:
    await ws.send_json({"id": n, **message})
    return await ws.receive_json()


def test_every_setting_is_a_parent_s_or_an_administrator_s() -> None:
    """A new setting has to be put on one side: nothing reaches a non-administrator by default."""
    keys = set(panel.OPTION_SCHEMAS)
    assert keys == panel.ADMIN_KEYS | PARENT_KEYS
    assert not panel.ADMIN_KEYS & PARENT_KEYS


async def test_the_page_is_in_every_adult_s_sidebar(hass: HomeAssistant) -> None:
    await _people(hass)
    hass.data.pop(f"{DOMAIN}_panel", None)
    hass.config.components.add("frontend")
    with (
        patch.object(panel.panel_custom, "async_register_panel", AsyncMock()) as register,
        patch.object(panel, "async_register_card"),
        patch.object(hass.http, "async_register_static_paths", AsyncMock()),
    ):
        await panel.async_register_panel(hass)
    assert register.call_args.kwargs["require_admin"] is False


async def test_a_kid_is_refused_every_command(hass: HomeAssistant) -> None:
    """Checked before the command runs, whatever it was given."""
    await _people(hass)
    kid = next(u for u in await hass.auth.async_get_users() if u.name == "Sam")
    handlers = hass.data[websocket_api.DOMAIN]
    for command in EVERYDAY:
        handler, _schema = handlers[command]
        connection = MagicMock(user=kid)
        result = handler(hass, connection, {"id": 1, "type": command})
        if hasattr(result, "__await__"):
            await result
        connection.send_error.assert_called_once()
        assert connection.send_error.call_args.args[1] == websocket_api.ERR_UNAUTHORIZED, command
        connection.send_result.assert_not_called()
    # An administrator's commands (Home Assistant's own check raises)
    # (hearth/panel_hello went with the panels, to Mantel)
    for command in ("hearth/client_settings/clear",):
        handler, _schema = handlers[command]
        connection = MagicMock(user=kid)
        with pytest.raises(Unauthorized):
            handler(hass, connection, {"id": 1, "type": command})
        connection.send_result.assert_not_called()


async def test_an_adult_who_isn_t_an_administrator_runs_the_page(hass: HomeAssistant, hass_ws_client) -> None:
    _alex, jordan, _kid = await _people(hass)
    ws = await _ws_as(hass, hass_ws_client, jordan)

    config = await _ask(ws, 1, {"type": "hearth/config"})
    assert config["success"], config
    assert config["result"]["admin"] is False
    assert set(config["result"]["admin_keys"]) == panel.ADMIN_KEYS
    assert "parent_pins" in config["result"] and not any(
        isinstance(v, str) and v.startswith("v2$") for v in config["result"]["parent_pins"]
    )

    assert (await _ask(ws, 2, {"type": "hearth/schedule/get"}))["success"]

    # A parent's setting
    answer = await _ask(ws, 3, {"type": "hearth/config/set", "key": "block_ai_companions", "value": False})
    assert answer["success"], answer
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN)[0].options["block_ai_companions"] is False

    # The house's wiring: an administrator's
    for n, (key, value) in enumerate(
        (("roles", {SAM: "adult"}), ("sources", []), ("push_server", None), ("voice_assistants", False)), start=4
    ):
        answer = await _ask(ws, n, {"type": "hearth/config/set", "key": key, "value": value})
        assert not answer["success"] and answer["error"]["code"] == "unauthorized", key
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN)[0].options["roles"][SAM] == "kid"

    # Their own Parent PIN, not someone else's
    answer = await _ask(ws, 10, {"type": "hearth/parent_pin", "person": "person.jordan", "pin": "4826"})
    assert answer["success"], answer
    answer = await _ask(ws, 11, {"type": "hearth/parent_pin", "person": "person.alex", "pin": "4826"})
    assert not answer["success"] and answer["error"]["code"] == "unauthorized"
    await hass.async_block_till_done()
    assert set(hass.config_entries.async_entries(DOMAIN)[0].options["parent_pins"]) == {"person.jordan"}

    # Still an administrator's: clearing a device's settings (placing a wall panel is Mantel's now)
    answer = await _ask(ws, 12, {"type": "hearth/client_settings/clear", "client": "glint"})
    assert not answer["success"] and answer["error"]["code"] == "unauthorized"


async def test_an_administrator_still_sets_everything(hass: HomeAssistant, hass_ws_client) -> None:
    alex, _jordan, _kid = await _people(hass)
    ws = await _ws_as(hass, hass_ws_client, alex)
    config = await _ask(ws, 1, {"type": "hearth/config"})
    assert config["result"]["admin"] is True
    answer = await _ask(ws, 2, {"type": "hearth/config/set", "key": "voice_assistants", "value": False})
    assert answer["success"], answer
    answer = await _ask(ws, 3, {"type": "hearth/parent_pin", "person": "person.jordan", "pin": "4826"})
    assert answer["success"], answer
