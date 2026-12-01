"""TV off means Xbox off (docs/home-assistant-integration.md, Counting, Only real play).

An Xbox left on with a game running keeps counting in Microsoft's Family Safety after the TV is switched off. Where an
Xbox has a TV signal (play_area.py: `{"xbox": <media_player>, "tv": <entity>}`, set with hearth.set_play_area), Hearth
turns the console off (`media_player.turn_off`) once it has been on with its TV set off for OFF_AFTER, which ends
Microsoft's count.

Careful by design, since a wrong call ends someone's game:

- Only an Xbox with a TV signal set. Never by room alone, and never from a Google TV puck (it reads off while the set
  shows the Xbox's input): play_area.tv_on answers None for those, and None never acts.
- The console must be on and its TV off at every look for OFF_AFTER: a look that finds the TV on, the signal unknown or
  unavailable, or the console off or unavailable starts the wait again. So a console just switched on while its TV's
  signal still lags gets the whole wait, and so does everything after a restart or a reload (the wait is kept in
  memory only, counted from Hearth's own looks).
- A call that failed, or a console still on after it, is tried again only after another whole wait.

Each time, the adults can see why: a logbook entry on the console, the action log's call (why: tv_off) and the
`hearth_xbox_turned_off` event. No phone notification: it happens most evenings.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant

from .activity import call_service
from .const import DOMAIN
from .play_area import OFF_STATES, tv_on, xbox_tvs

if TYPE_CHECKING:
    from .household import Household

_LOGGER = logging.getLogger(__name__)

# A console on with its TV off this long is turned off
OFF_AFTER = timedelta(minutes=5)
EVENT_XBOX_TURNED_OFF = "hearth_xbox_turned_off"
WHY = "tv_off"
# MediaPlayerEntityFeature.TURN_OFF: a console that can't be turned off is left alone
TURN_OFF = 256


class XboxOff:
    """Each Xbox with a TV signal, looked at every minute."""

    def __init__(self, hass: HomeAssistant, household: Household) -> None:
        self.hass = hass
        self.household = household
        # console -> the first of the looks in a row that found it on with its TV off
        self.since: dict[str, datetime] = {}

    def due(self, now: datetime) -> list[str]:
        """Takes a look; answers the consoles to turn off now."""
        options = self.household.options
        consoles = xbox_tvs(options)
        for console in list(self.since):
            if console not in consoles:
                del self.since[console]
        due = []
        for console in consoles:
            state = self.hass.states.get(console)
            on = state is not None and state.state not in OFF_STATES
            can = on and bool(int(state.attributes.get("supported_features") or 0) & TURN_OFF)
            if not can or tv_on(self.hass, options, console) is not False:
                self.since.pop(console, None)
                continue
            since = self.since.setdefault(console, now)
            if now - since >= OFF_AFTER:
                due.append(console)
        return due

    async def async_tick(self, now: datetime) -> list[str]:
        """Turns off the consoles that are due; answers the ones it turned off."""
        done = []
        for console in self.due(now):
            # Whatever comes of it, the next try waits a whole OFF_AFTER again
            self.since[console] = now
            try:
                await call_service(
                    self.hass, "media_player", "turn_off", {"entity_id": console}, blocking=True, why=WHY
                )
            except Exception as err:  # noqa: BLE001 - one console's failure isn't the others'
                _LOGGER.warning("Hearth couldn't turn off %s after its TV went off: %s", console, err)
                continue
            done.append(console)
            minutes = int(OFF_AFTER.total_seconds() // 60)
            state = self.hass.states.get(console)
            self.hass.bus.async_fire(
                "logbook_entry",
                {
                    "name": state.name if state else console,
                    "message": f"was turned off by Hearth: its TV had been off for {minutes} minutes",
                    "domain": DOMAIN,
                    "entity_id": console,
                },
            )
            self.hass.bus.async_fire(
                EVENT_XBOX_TURNED_OFF,
                {"entity_id": console, "tv": xbox_tvs(self.household.options).get(console, {}).get("tv"), "minutes": minutes},
            )
        return done
