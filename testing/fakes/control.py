"""What every Hearth fake server shares: scripted failures and a health check (docs/testing.md, "Failing on purpose").

POST /control/fail {"scope": "familylink" | "*" | ..., "mode": "timeout" | "401" | "429" | "500" | "outage" | "none",
"count": n (optional: only the next n calls; default every call until cleared)}: a scope the fake doesn't have is
refused (400), so a typo can't script nothing. GET /control/fail -> {"failures"}: what's still to come (a counted one
used up is gone). GET /health answers 200 unless the fake was told "outage" for scope "*".
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aiohttp import web

MODES = ("timeout", "401", "429", "500", "outage", "none")
# How long a "timeout" holds a call: longer than any client here waits
TIMEOUT_HOLD = 90


@dataclass
class Failure:
    mode: str
    count: int | None = None


class Failures:
    def __init__(self, scopes: tuple[str, ...] | None = None) -> None:
        self.by_scope: dict[str, Failure] = {}
        # The scopes this fake takes ("*" always); None: any
        self.scopes = None if scopes is None else ("*", *scopes)

    def set(self, scope: str, mode: str, count: int | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        if self.scopes is not None and scope not in self.scopes:
            raise ValueError(f"scope must be one of {self.scopes}")
        if mode == "none":
            self.by_scope.pop(scope, None)
        else:
            self.by_scope[scope] = Failure(mode, count)

    def clear(self) -> None:
        self.by_scope.clear()

    def take(self, *scopes: str) -> str | None:
        """The failure for a call in the first of [scopes] that has one ("*" last), if any (counting it down)."""
        for key in (*scopes, "*"):
            failure = self.by_scope.get(key)
            if failure is None:
                continue
            if failure.count is not None:
                failure.count -= 1
                if failure.count <= 0:
                    self.by_scope.pop(key, None)
            return failure.mode
        return None

    def view(self) -> dict[str, Any]:
        return {k: {"mode": f.mode, "count": f.count} for k, f in self.by_scope.items()}


async def fail_response(mode: str) -> web.Response:
    """The response a scripted failure gives."""
    if mode == "timeout":
        await asyncio.sleep(TIMEOUT_HOLD)
        return web.json_response({"error": "timeout"}, status=504)
    if mode == "401":
        return web.json_response({"error": "unauthorized"}, status=401)
    if mode == "429":
        return web.json_response({"error": "rate_limited"}, status=429, headers={"Retry-After": "60"})
    if mode == "outage":
        return web.json_response({"error": "unavailable"}, status=503)
    return web.json_response({"error": "server_error"}, status=500)


def add_control(app: web.Application, failures: Failures) -> None:
    async def fail(request: web.Request) -> web.Response:
        body = await request.json()
        try:
            failures.set(str(body.get("scope", "*")), str(body.get("mode", "none")), body.get("count"))
        except ValueError as err:
            return web.json_response({"error": str(err)}, status=400)
        print(f"{datetime.now().astimezone().isoformat(timespec='milliseconds')} control.fail {body}", flush=True)
        return web.json_response({"failures": failures.view()})

    async def pending(_request: web.Request) -> web.Response:
        return web.json_response({"failures": failures.view()})

    async def health(_request: web.Request) -> web.Response:
        if failures.by_scope.get("*") and failures.by_scope["*"].mode == "outage":
            return web.json_response({"ok": False}, status=503)
        return web.json_response({"ok": True})

    app.router.add_post("/control/fail", fail)
    app.router.add_get("/control/fail", pending)
    app.router.add_get("/health", health)
