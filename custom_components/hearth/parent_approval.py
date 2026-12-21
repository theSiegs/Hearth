"""A parent's OK on their phone instead of the Parent PIN, asked by the integration for a paired TV.

A TV signed in to Home Assistant as a user who isn't an administrator can't listen for the phones' answers itself
(mobile_app_notification_action), so it asks the integration, as for a switch (switch_approval.py, whose requests
these are with their own action ids, tag, event and wording):

- POST /api/hearth/device/<id>/parent_approval {"purpose": "pin" | "join", "profile_id"?} asks every adult whose phones
  get requests (Hearth's page; phones.py phones), each on their own companion apps: never a phone that isn't an
  adult's. "pin": someone at the TV wants past the Parent PIN (in the profile in front, when given); "join": the TV
  asks to join the household's TVs. Hearth words the notification; the TV sends no text of its own.
- GET .../parent_approval/<request id>?timeout=<s> and DELETE, as a switch's.

Only an adult's answer counts (switch_approval.py), the first one decides, and the hearth_parent_approval event says
who. Only the TV that asked can read or withdraw a request; a newer one of the TV's withdraws its waiting one.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

from .phones import phones
from .switch_approval import SwitchApprovalError, SwitchApprovals, SwitchRequest

_LOGGER = logging.getLogger(__name__)

ACTION_PREFIX = "HEARTH_PARENT_OK_"
TAG_PREFIX = "hearth-parent-ok-"
EVENT_PARENT_APPROVAL = "hearth_parent_approval"
PIN = "pin"
JOIN = "join"
PURPOSES = (PIN, JOIN)


class ParentApprovals(SwitchApprovals):
    action_prefix = ACTION_PREFIX
    tag_prefix = TAG_PREFIX
    event = EVENT_PARENT_APPROVAL
    what = "parent approval"

    def adult_phones(self) -> list[str]:
        """Every adult's own companion apps that get requests (never the chosen phone that isn't an adult's)."""
        return [p.service for p in phones(self.hass, self.hub.entry.options) if p.person and p.domain == "notify"]

    async def ask_parent(self, device_id: str, purpose: str, profile_id: str | None) -> SwitchRequest:
        if purpose not in PURPOSES:
            raise SwitchApprovalError("bad_request")
        services = self.adult_phones()
        if not services:
            raise SwitchApprovalError("no_phone")
        person = self.hub.household.profile_person(device_id, profile_id) if profile_id else None
        await self._withdraw_waiting(device_id)
        request = SwitchRequest(
            secrets.token_hex(16), device_id, profile_id or "", person or "", services, purpose=purpose
        )
        tv = self.tv_name(device_id)
        title, message = self.wording(purpose, tv, self.hub.household.person_name(person) if person else None)
        await self._send(request, title, message)
        self._persistent(request, title, tv)
        self._start(request)
        _LOGGER.info("Asked the adults' phones for a parent's OK (%s) on %s", purpose, tv)
        return request

    @staticmethod
    def wording(purpose: str, tv: str, name: str | None) -> tuple[str, str]:
        if purpose == JOIN:
            return (
                f"TV: let {tv} join the household?",
                f"{tv} asks to join the household's TVs. Allow it if you're setting it up.",
            )
        where = f" in {name}'s profile" if name else ""
        return (
            "TV: unlock the Parent PIN?",
            f"Someone at {tv} asks for a parent's OK instead of the Parent PIN{where}. Allow it only if you know "
            "who's there.",
        )

    def _persistent(self, request: SwitchRequest, title: str, tv: str) -> None:
        try:
            from homeassistant.components import persistent_notification

            persistent_notification.async_create(
                self.hass,
                f"{tv} asks for a parent's OK. Answer from the notification on the phone (Allow or Deny). The request "
                "ends by itself after 2 minutes.",
                title=title,
                notification_id=request.notice_id,
            )
        except Exception:  # noqa: BLE001
            pass

    def _subject(self, request: SwitchRequest) -> str:
        return f"A parent's OK ({request.purpose}) on {self.tv_name(request.device_id)}"

    def _event_data(self, request: SwitchRequest) -> dict[str, Any]:
        return {
            "device_id": request.device_id,
            "purpose": request.purpose,
            "profile_id": request.profile_id or None,
            "person": request.person or None,
        }
