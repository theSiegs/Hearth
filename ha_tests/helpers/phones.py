"""Builders shared by the tests, moved from test_phones.py (which re-exports them)."""


from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.phones import deep_link, page_link
from test_asks import _ask
from test_parent_pin import _adults
from helpers.people import _household_with_sam


def _companion_app(hass: HomeAssistant, name: str, os_name: str, user_id: str | None = None) -> str:
    """A mobile_app registration and its device tracker; the tracker's entity id."""
    entry = MockConfigEntry(
        domain="mobile_app",
        title=name,
        data={"device_name": name, "os_name": os_name, "user_id": user_id, "webhook_id": f"hook-{name}"},
    )
    entry.add_to_hass(hass)
    tracker = er.async_get(hass).async_get_or_create(
        "device_tracker", "mobile_app", f"tracker-{name}", config_entry=entry, suggested_object_id=name.replace(" ", "_")
    )
    return tracker.entity_id


async def _options(hass: HomeAssistant, **changes) -> None:
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, **changes})
    await hass.async_block_till_done()


async def _two_adults(hass: HomeAssistant, hass_client_no_auth):
    """Sam is a kid; Alex (an Android phone they're tracked by) and Jordan (an iPhone their user registered) adults."""
    client, secret = await _household_with_sam(hass, hass_client_no_auth)
    alex_tracker = _companion_app(hass, "Alex Phone", "Android")
    _companion_app(hass, "Jordan iPhone", "iOS", user_id="jordan-user")
    hass.states.async_set("person.alex", "home", {"friendly_name": "Alex", "device_trackers": [alex_tracker]})
    hass.states.async_set("person.jordan", "home", {"friendly_name": "Jordan", "user_id": "jordan-user"})
    await _adults(hass, "person.alex", "person.jordan")
    alex = async_mock_service(hass, "notify", "mobile_app_alex_phone")
    jordan = async_mock_service(hass, "notify", "mobile_app_jordan_iphone")
    return client, secret, alex, jordan

