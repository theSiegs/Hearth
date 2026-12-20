"""A fake Hearth TV for scenarios: it pairs, posts status and watch events, and long-polls, as Hearth TV does
(docs/contracts/hearth-tv.md, docs/contracts/device-api.md). It's a client of the lab's Home Assistant, not a server:
a real TV calls Home Assistant, never the other way round."""

from __future__ import annotations

import asyncio
from datetime import datetime
import secrets
import time
from typing import Any
from zoneinfo import ZoneInfo

from testing.lab_client import Lab, LabError

CLIENT = {"id": "com.thesiegs.hearth", "version": "2026.12.06", "contract": 3}


class FakeTV:
    def __init__(
        self, lab: Lab, device_id: str, name: str = "Lab TV", caps: list[str] | None = None, tz: ZoneInfo | None = None
    ) -> None:
        self.lab = lab
        # Home Assistant's time zone: a TV's "day" is the household's, never the sidecar's (UTC) clock
        self.tz = tz or ZoneInfo("UTC")
        self.device_id = device_id
        self.name = name
        self.caps = caps or []
        self.secret: str | None = None
        self.version: str | None = None
        self.last: dict[str, Any] | None = None

    async def pair(self, person: str | None = None) -> str:
        """Asks to pair and approves it as the lab's administrator; returns the secret."""
        nonce = secrets.token_hex(16)
        # A settings change just before reloads Hearth: 503 not_set_up until it's back, so try again as a TV does
        for _ in range(30):
            status, started = await self.lab.rest(
                "POST",
                "/api/hearth/pair",
                json={
                    "device_id": self.device_id,
                    "kind": "tv",
                    "name": self.name,
                    "model": "Lab box",
                    "version": CLIENT["version"],
                    "nonce": nonce,
                    "client": CLIENT,
                },
                auth=False,
            )
            if status != 503:
                break
            await asyncio.sleep(1)
        if status != 200:
            raise LabError(f"pair: {status} {started}")
        flow = next(
            (f for f in await self.lab.flows() if f.get("handler") == "hearth" and f.get("step_id") == "confirm"),
            None,
        )
        if flow is None:
            raise LabError("pair: no confirm flow")
        await self.lab.flow_step(flow["flow_id"], {"person": person} if person else {})
        # Approving saves the device and reloads the entry: the secret is handed over once it's done
        answer: Any = {}
        for _ in range(30):
            status, answer = await self._pair_status(started["pairing_id"], nonce)
            if status == 200 and answer.get("status") == "approved" and answer.get("secret"):
                break
            await asyncio.sleep(1)
        else:
            raise LabError(f"pair not approved: {answer}")
        self.secret = answer["secret"]
        return self.secret

    async def _pair_status(self, pairing_id: str, nonce: str) -> tuple[int, Any]:
        assert self.lab.session is not None
        async with self.lab.session.get(
            f"{self.lab.url}/api/hearth/pair/{pairing_id}", headers={"X-Hearth-Nonce": nonce}
        ) as response:
            return response.status, await response.json(content_type=None)

    def _headers(self) -> dict[str, str]:
        return {"X-Hearth-Secret": self.secret or ""}

    async def _post(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        """One device call. Approving a pairing (or a settings change) reloads Hearth: 503 not_set_up until it's
        back, so it's tried again each second for up to 30 s, as a TV does."""
        assert self.lab.session is not None
        for _ in range(30):
            async with self.lab.session.post(
                f"{self.lab.url}/api/hearth/device/{self.device_id}/{path}", json=body, headers=self._headers()
            ) as response:
                status, answer = response.status, await response.json(content_type=None)
            if status != 503 or not isinstance(answer, dict) or answer.get("error") != "not_set_up":
                break
            await asyncio.sleep(1)
        return status, answer

    async def status(self, profiles: dict[str, dict[str, Any]], playing: str | None = None, profile: str | None = None,
                     **extra: Any) -> dict[str, Any]:
        """Posts a status. [profiles]: {profile_id: {"name", "ref", "kids", "apps": {package: seconds}}}; [profile]:
        the one in front. Returns the state document."""
        current = profile or next(iter(profiles), None)
        usage = {
            pid: {
                "profile_name": p.get("name", pid),
                "profile_ref": p.get("ref", f"name:{p.get('name', pid).lower()}"),
                "seconds": sum(p.get("apps", {}).values()),
                "apps": p.get("apps", {}),
            }
            for pid, p in profiles.items()
        }
        front = profiles.get(current, {}) if current else {}
        body = {
            "screen": "on",
            "state": "playing" if playing else "idle",
            "app": playing,
            "app_package": playing,
            "profile": front.get("name"),
            "profile_id": current,
            "profile_ref": front.get("ref", f"name:{str(front.get('name', '')).lower()}"),
            "kids_profile": bool(front.get("kids")),
            "day": datetime.now(self.tz).date().isoformat(),
            "seconds_today": sum(u["seconds"] for u in usage.values()),
            "usage_today": usage,
            "caps": self.caps,
            **extra,
        }
        status, answer = await self._post("status", body)
        if status != 200:
            raise LabError(f"status: {status} {answer}")
        # A status answered without the state document is a broken contract, never an empty one
        if not isinstance(answer.get("state"), dict) or not answer["state"]:
            raise LabError(f"status: no state document in {answer}")
        self.last = answer["state"]
        self.version = self.last.get("version")
        return self.last

    async def video_started(self, profile_id: str, video: str, title: str, channel: str, channel_id: str) -> int:
        status, answer = await self._post(
            "events",
            {
                "events": [
                    {
                        "type": "video_started",
                        "profile_id": profile_id,
                        "t": int(time.time() * 1000),
                        "v": video,
                        "title": title,
                        "ch": channel,
                        "cid": channel_id,
                    }
                ]
            },
        )
        if status != 200:
            raise LabError(f"events: {status} {answer}")
        return answer.get("added", 0)

    async def ask(self, profile_id: str, group: str, minutes: int) -> dict[str, Any]:
        status, answer = await self._post("ask", {"profile_id": profile_id, "group": group, "minutes": minutes})
        if status != 200:
            raise LabError(f"ask: {status} {answer}")
        return answer
