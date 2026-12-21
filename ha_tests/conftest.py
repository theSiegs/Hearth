"""Tests for the Home Assistant integration (custom_components/hearth), with pytest-homeassistant-custom-component."""

from datetime import datetime, time
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import freezegun
import pytest
from aiohttp.web import Application

# The repository root, so custom_components.hearth imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEST_ZONE = ZoneInfo("US/Pacific")


def _midday() -> datetime:
    """Midday today on the tests' clock: pytest-homeassistant-custom-component runs Home Assistant on US/Pacific."""
    return datetime.combine(datetime.now(TEST_ZONE).date(), time(12), TEST_ZONE)


def pytest_configure(config):
    config.addinivalue_line("markers", "real_clock: run on the real clock, not the pinned midday (see midday_clock)")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    """A test that freezes the clock (freezer) without saying when starts at midday, not at the real now (see
    midday_clock). Before pytest_freezer's own hook, so its freezer picks the marker up."""
    midday = _midday()
    for item in items:
        if "freezer" in item.fixturenames and not _own_clock(item):
            item.add_marker(pytest.mark.freeze_time(midday))


def _own_clock(item) -> bool:
    return item.get_closest_marker("freeze_time") is not None or item.get_closest_marker("real_clock") is not None


@pytest.fixture
def midday_clock(request):
    """Every test starts at midday on its Home Assistant's clock, so the suite passes whatever time it runs: tests
    that start from the real now and move the clock on crossed midnight Pacific and failed, on CI as well, in the hours
    around it. The clock still runs (tick); a test with the freezer is frozen at midday instead (marker above). A test
    of a day change sets its own clock (freezer.move_to, a freeze_time marker) or opts out with real_clock."""
    if _own_clock(request.node) or "freezer" in request.fixturenames:
        yield
        return
    with freezegun.freeze_time(_midday(), tick=True):
        yield


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(midday_clock, enable_custom_integrations):
    """midday_clock first: Home Assistant (hass, which enable_custom_integrations sets up) starts on the pinned clock
    and stops before it lets go, or its timers fire at the jump back to the real time."""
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
