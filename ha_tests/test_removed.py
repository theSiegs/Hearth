"""A removed household says so to its devices: 410 "removed", so a TV unpairs at once. An unload or a reload (a
restart, an options change, an update) never does: 503 "not_set_up" as before, or every TV would unpair."""

import asyncio

from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import api
from custom_components.hearth.const import DOMAIN
from helpers.init import TV_ID, _pair, _post, _set_up
from helpers.people import _household_with_sam
from test_wait import _version, _wait

HEADERS = {"X-Hearth-Secret": "any"}


async def _answer(response) -> tuple[int, dict]:
    return response.status, await response.json()


async def _hold(hass: HomeAssistant, client, secret: str, version: str) -> asyncio.Future:
    """A wait the household holds (the request has reached it)."""
    waits = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.waits
    held = asyncio.ensure_future(_wait(client, secret, version=version, timeout=30))
    for _ in range(100):
        if waits._waiting:
            break
        await asyncio.sleep(0.05)
    assert waits._waiting and not held.done()
    return held


async def test_a_removed_household_answers_removed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    assert (await _post(client, secret)).status == 200

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    gone = (410, {"error": "removed"})
    assert await _answer(await _post(client, secret)) == gone
    assert await _answer(await _wait(client, secret, version="0000000000000000")) == gone
    # Every route a paired device calls with its secret says the same
    base = f"/api/hearth/device/{TV_ID}"
    for path in ("events", "verify_pin", "notice", "ask", "switch_approval", "ticket", "end_grant", "todo_item"):
        assert await _answer(await client.post(f"{base}/{path}", json={}, headers=HEADERS)) == gone, path
    assert await _answer(await client.get(f"{base}/switch_approval/abc", headers=HEADERS)) == gone
    assert await _answer(await client.get(f"{base}/settings/household/x", headers=HEADERS)) == gone
    # Pairing isn't a paired device's: as with no household
    response = await client.post("/api/hearth/pair", json={"device_id": TV_ID, "name": "Kitchen", "nonce": "n" * 40})
    assert await _answer(response) == (404, {"error": "not_set_up"})
    response = await client.post("/api/hearth/pair/redeem", json={})
    assert await _answer(response) == (503, {"error": "not_set_up"})


async def test_an_unload_or_a_reload_never_answers_removed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    loading = (503, {"error": "not_set_up"})

    # Unloaded (a restart or an update under way)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await _answer(await _post(client, secret)) == loading
    # A device pairing just then is told to try again, not that there's no household
    response = await client.post("/api/hearth/pair", json={"device_id": "LabTV02", "name": "Den", "nonce": "p" * 40})
    assert await _answer(response) == loading
    assert await _answer(await _wait(client, secret, version="0000000000000000")) == loading
    assert not api.removed(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Reloaded (an options change)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert (await _post(client, secret)).status == 200
    assert not api.removed(hass)

    # Switched off by an administrator: still there
    from homeassistant.config_entries import ConfigEntryDisabler

    assert await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert await _answer(await _post(client, secret)) == loading
    assert await _answer(await _wait(client, secret, version="0000000000000000")) == loading


async def test_a_reload_ends_a_held_wait_as_not_changed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret = await _household_with_sam(hass, hass_client_no_auth)
    version = await _version(client, secret)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    # An unload alone: the held wait ends "not changed", never "removed"
    held = await _hold(hass, client, secret, version)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await _answer(await asyncio.wait_for(held, 10)) == (200, {"changed": False})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # And a reload
    version = await _version(client, secret)
    await hass.async_block_till_done()
    held = await _hold(hass, client, secret, version)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await _answer(await asyncio.wait_for(held, 10)) == (200, {"changed": False})
    assert not api.removed(hass)


async def test_a_removal_releases_a_held_wait(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret = await _household_with_sam(hass, hass_client_no_auth)
    version = await _version(client, secret)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]

    held = await _hold(hass, client, secret, version)

    assert await hass.config_entries.async_remove(entry.entry_id)
    # At once (well inside its 30 seconds), and it says why
    assert await _answer(await asyncio.wait_for(held, 5)) == (410, {"error": "removed"})


async def test_a_new_household_clears_it(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (await _post(client, secret)).status == 410

    # Set up again: the old TV isn't of this household (401, the slow way out), and a reload is a reload again
    again = await _set_up(hass)
    assert again.entry_id != entry.entry_id
    assert not api.removed(hass)
    assert await _answer(await _post(client, secret)) == (401, {"error": "not_paired"})
    assert await hass.config_entries.async_unload(again.entry_id)
    assert await _answer(await _post(client, secret)) == (503, {"error": "not_set_up"})
    assert await _answer(await _wait(client, secret, version="0000000000000000")) == (503, {"error": "not_set_up"})


async def test_a_household_that_is_there_but_not_loaded_is_never_removed(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    """The mark alone isn't enough: with any household entry left (not loaded yet, failed), devices stay paired."""
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (await _post(client, secret)).status == 410

    # A household entry that hasn't been set up (as one restored or failing would be)
    MockConfigEntry(domain=DOMAIN, title="Home", data={"name": "Home"}).add_to_hass(hass)
    assert await _answer(await _post(client, secret)) == (503, {"error": "not_set_up"})
    assert await _answer(await _wait(client, secret, version="0000000000000000")) == (503, {"error": "not_set_up"})


async def test_an_ignored_discovery_taken_back_removes_nothing(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    entry = await _set_up(hass)
    client = await hass_client_no_auth()
    secret = await _pair(hass, client)
    ignored = MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="panel_hello:abc")
    ignored.add_to_hass(hass)

    assert await hass.config_entries.async_remove(ignored.entry_id)
    await hass.async_block_till_done()
    assert not api.removed(hass)
    assert (await _post(client, secret)).status == 200
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await _answer(await _post(client, secret)) == (503, {"error": "not_set_up"})

    # And an ignored discovery left behind doesn't keep a removed household's TVs paired
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="panel_hello:def").add_to_hass(hass)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert await _answer(await _post(client, secret)) == (410, {"error": "removed"})
