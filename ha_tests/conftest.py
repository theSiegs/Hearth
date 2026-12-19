"""Tests for the Home Assistant integration (custom_components/hearth), with pytest-homeassistant-custom-component."""

from pathlib import Path
import sys

import pytest
from aiohttp.web import Application

# The repository root, so custom_components.hearth imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def raise_part_errors(monkeypatch):
    """A part of Household.recompute that fails raises in tests (it's logged and passed over in Home Assistant), so a
    bug there still fails the test. test_recompute_isolation.py turns it off."""
    from custom_components.hearth.household import Household

    monkeypatch.setattr(Household, "raise_part_errors", True)


@pytest.fixture
def aiohttp_client(aiohttp_client):
    """Home Assistant's router stays open after its test server starts, so an integration set up after a client
    connects (hass_ws_client opened first) can still add its views. pytest-homeassistant-custom-component's own
    aiohttp_client does this, but pytest-aiohttp registers a fixture of the same name, and which plugin wins depends
    on the order pip's entry points are listed in: on some CI runners pytest-aiohttp's won, Home Assistant's router
    froze when the WebSocket client started, and Hearth's views failed with "Cannot register a resource into frozen
    router" (every /api/hearth address then answered 404). Wrapping whichever one is in place makes it hold either
    way, as Home Assistant's own server.start() does."""

    async def go(param, *args, **kwargs):
        if isinstance(param, Application):
            param._router.freeze = lambda: None
        return await aiohttp_client(param, *args, **kwargs)

    return go


@pytest.fixture
def no_evening_hold(monkeypatch):
    """No evening cutoff (glance.hold_back holds a kid's suggestions from 21:00 to 6:00 when they have no bedtime), so
    a test that runs at night still sees them. Freezing the clock instead would stall Home Assistant's timers."""
    from custom_components.hearth import glance

    monkeypatch.setattr(glance, "CUTOFF_HOUR", 24)
    monkeypatch.setattr(glance, "MORNING_HOUR", 0)
    yield


@pytest.fixture(autouse=True)
def settled_sources(monkeypatch):
    """No wait for the sources after a start (household.STARTUP_SETTLE): a test sets one up in a moment. The tests of
    the wait itself set it back."""
    from datetime import timedelta

    from custom_components.hearth import household

    monkeypatch.setattr(household, "STARTUP_SETTLE", timedelta(0))
    yield
