"""Builders shared by the tests, moved from test_people.py (which re-exports them)."""


from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from helpers.init import NONCE, PHONE_ID, TV_ID, _pair, _post, _set_up

KID = "user:10"
SAM = "name:sam"
SAM_LABEL = "Sam · Kitchen (name:sam)"


def _today() -> str:
    return dt_util.now().date().isoformat()


def _tv_status(hearthtube_s: int = 0, game_s: int = 0, playing: str | None = None) -> dict:
    apps = {}
    if hearthtube_s:
        apps["com.thesiegs.hearthtube"] = hearthtube_s
    if game_s:
        apps["com.example.game"] = game_s
    return {
        "screen": "on",
        "state": "playing" if playing else "idle",
        "app": "HearthTube" if playing else None,
        "app_package": playing,
        "profile": "Sam",
        "profile_id": KID,
        "profile_ref": SAM,
        "kids_profile": True,
        "day": _today(),
        "seconds_today": hearthtube_s + game_s,
        "app_categories": {"com.example.game": "game"},
        "usage_today": {
            KID: {"profile_name": "Sam", "profile_ref": SAM, "seconds": hearthtube_s + game_s, "apps": apps},
            "user:0": {"profile_name": "Owner", "profile_ref": "name:owner", "seconds": 60, "apps": {"com.example.news": 60}},
        },
    }


async def _household_with_sam(hass: HomeAssistant, hass_client_no_auth):
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    assert (await _post(client, secret, body=_tv_status(hearthtube_s=600, game_s=300))).status == 200
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "people"})
    assert result["type"] is FlowResultType.FORM
    labels = [str(key) for key in result["data_schema"].schema]
    assert SAM_LABEL in labels and "Owner · Kitchen (name:owner)" in labels
    result = await hass.config_entries.options.async_configure(result["flow_id"], {SAM_LABEL: "person.sam"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    return client, secret

