"""When another integration isn't there (shepherd/standards/integration-availability.md, docs/contracts/BOUNDARIES.md
"Consumes"): permission checks fail closed, everything else steps down quietly and comes back by itself.

Tests for both cases per provider, here or in the file named:
- Family Link: test_enforce.py (still loading: tried again in 30 s), test_bedtime_sync.py (not loaded yet waits),
  test_native_sync.py (unavailable at the start is no parent's change), test_always_allowed.py (failed write is
  Hearth's, doubling wait), test_bedtime_lift.py (no bonus service), test_native_limits.py (unknown values).
- Family Safety: test_fs_upstream.py (unavailable resolves nothing, unknown locks, less upstream), test_enforce.py
  (older Family Safety), test_native_sync.py (extra time unavailable is shown), test_asks.py (a failed answer is told),
  test_schedule.py and test_sites.py (older Family Safety without the site list).
- Nintendo: test_nintendo_panel.py (the page follows the installed integration), test_switch_play.py (unknown never
  lets a hold go), test_enforce.py (a failed hold keeps the limit it found).
- Mantel: test_mantel.py (nothing answers while Hearth isn't loaded, a failed check is an answer); here: not installed.
- Whereabouts: test_voice_may.py (no identity is the strictest role, a passed assure, the three tiers), test_act_as.py.
- Docket: test_voice_may.py::test_docket_s_lists.
- Glint: test_always_allowed.py; here: the doorbell with its companion app missing or failing.
- Xbox and TVs: test_real_play.py, test_play_area.py, test_tv_duck.py.
- ESPHome: test_bt_proxy.py. Calendars: test_schooldays.py. AI Task: test_categories.py.
- Labels: test_kid_controls.py::test_without_the_label_nothing_is_allowed, test_voice_may.py.
- Companion app: here: a phone without its notify service is skipped.
- With nothing installed at all: here.
"""

from __future__ import annotations

import logging
import pathlib
import re
from datetime import timedelta

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed, async_mock_service

from custom_components.hearth.const import DOMAIN
from custom_components.hearth.mantel import mantel_panel_logins
from test_glint_agent import ALEX_PHONE, _household as _glint_household
from helpers.init import _set_up

KNOWN_GAPS: set[str] = set()
BOUNDARIES = pathlib.Path(__file__).resolve().parent.parent / "docs" / "contracts" / "BOUNDARIES.md"


def test_every_consumes_row_says_both_cases() -> None:
    page = BOUNDARIES.read_text(encoding="utf-8")
    section = page[page.index("## Consumes") : page.index("## Must not touch")]
    rows = [line for line in section.splitlines() if line.startswith("| ") and not line.startswith("| ---")]
    header, *body = rows
    assert [c.strip() for c in header.strip("|").split("|")] == ["From", "What", "Owner", "Not installed", "Unavailable"]
    assert len(body) >= 10
    for row in body:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert len(cells) == 5 and all(cells), row
    # The known gaps still open; a fix takes its letter off the page and off this list
    assert set(re.findall(r"\*\*Known gap ([A-Z])\*\*", section)) == KNOWN_GAPS


async def test_with_nothing_installed_hearth_runs_quietly(hass: HomeAssistant, caplog: pytest.LogCaptureFixture) -> None:
    """No Family Link, Family Safety, Nintendo, Mantel, Whereabouts, companion app or calendar: set-up, the minute's
    recompute and the kids' controls all run, nothing logs an error, and a kid gets no controls."""
    hass.states.async_set("person.sam", "home", {"friendly_name": "Sam"})
    entry = await _set_up(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "roles": {"person.sam": "kid"}})
    await hass.async_block_till_done()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        entry.runtime_data.household.recompute()
        for minutes in (1, 2, 3):
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
            await hass.async_block_till_done()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR and "hearth" in r.name], caplog.text
    answer = await hass.services.async_call(
        DOMAIN, "kid_may_control", {"entity_id": ["light.den"], "action": "light.turn_on"}, blocking=True,
        return_response=True,
    )
    assert answer["ready"] is False and answer["action"] == {"allowed": False, "reason": "not_ready"}


async def test_mantel_not_installed_leaves_no_panel_logins(hass: HomeAssistant) -> None:
    await _set_up(hass)
    assert mantel_panel_logins(hass) == []


async def test_the_glint_doorbell_with_its_companion_app_missing_or_failing(
    hass: HomeAssistant, hass_client_no_auth
) -> None:
    await _glint_household(hass, hass_client_no_auth)
    agent = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.glint_agent
    agent.set_bell(ALEX_PHONE, "notify.mobile_app_alex_phone")
    # Not installed: nothing is sent, nothing raises; the request waits for Glint's own poll
    assert await agent.ring(ALEX_PHONE) is False

    async def fails(call) -> None:
        raise HomeAssistantError("phone gone")

    hass.services.async_register("notify", "mobile_app_alex_phone", fails)
    assert await agent.ring(ALEX_PHONE) is False
    # Back: it rings, with no restart
    hass.services.async_remove("notify", "mobile_app_alex_phone")
    rung = async_mock_service(hass, "notify", "mobile_app_alex_phone")
    assert await agent.ring(ALEX_PHONE) is True
    assert len(rung) == 1
