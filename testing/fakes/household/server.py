"""The fake household's HTTP side (docs/testing.md, "The household fake").

Stubs (testing/stubs/*):
    GET  /<domain>/snapshot?tz=<IANA>        what the stub shows, per kid
    POST /<domain>/call/<service>  {tz, ...} a service call; 200 {"result"} or 400 {"error", "kind"}
Scenarios and tests:
    POST /control/reset {seed}               a fresh household from the seed
    POST /control/fail {scope, mode, count}  scopes: "<domain>", "<domain>.read", "<domain>.write", "*"
    POST /control/knob {domain, name, value}
    POST /control/<domain>/<action> {...}    the parent in the app, or the device (familylink.py's parent())
    GET  /control/state                      the raw household
    GET  /control/fail                       the scripted failures still to come
    GET  /control/log[?from=N]               {"calls", "count"}: every write and control call since the reset, as
                                             traced (from the Nth on: a count saved before a step)
    GET  /health
"""

from __future__ import annotations

from datetime import datetime
import json
import sys
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import web

from testing.fakes.control import Failures, add_control, fail_response
from testing.fakes.household import data
from testing.fakes.household.familylink import FamilyLink, FamilyLinkError

DOMAINS = ("familylink", "microsoft_family_safety", "nintendo_parental_controls")


# What trace() saw since the last reset, for scenarios to check (GET /control/log); the newest 2000
CALLS: list[dict[str, Any]] = []


def trace(what: str, body: Any, outcome: Any) -> None:
    """One line on stdout for every write and control call (the lab keeps it as fake-hearth-household.log), so a
    failed scenario shows who changed what and when. Reads aren't logged: the stubs poll every 15 s."""
    stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
    CALLS.append({"at": stamp, "what": what, "body": body, "outcome": outcome})
    del CALLS[:-2000]
    print(f"{stamp} {what} {json.dumps(body, default=str)[:600]} -> {json.dumps(outcome, default=str)[:300]}",
          file=sys.stdout, flush=True)


class Household:
    def __init__(self, seed: int) -> None:
        self.tz = ZoneInfo("UTC")
        self.reset(seed)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def reset(self, seed: int) -> None:
        self.seed = seed
        self.data = data.household(seed)
        self.models: dict[str, Any] = {"familylink": FamilyLink(self.data["familylink"], self.now)}
        try:
            from testing.fakes.household.family_safety import FamilySafety
            from testing.fakes.household.nintendo import Nintendo

            self.models["microsoft_family_safety"] = FamilySafety(self.data["family_safety"], self.now)
            self.models["nintendo_parental_controls"] = Nintendo(self.data["nintendo"], self.now)
        except (ImportError, KeyError):
            pass

    def use_tz(self, name: str | None) -> None:
        if name:
            try:
                self.tz = ZoneInfo(name)
            except (KeyError, ValueError):
                pass


def make_app(seed: int) -> web.Application:
    app = web.Application()
    failures = Failures(tuple(s for d in DOMAINS for s in (d, f"{d}.read", f"{d}.write")))
    household = Household(seed)
    app["household"] = household

    def model(request: web.Request):
        domain = request.match_info["domain"]
        found = household.models.get(domain)
        if found is None:
            raise web.HTTPNotFound(text=f"no fake for {domain}")
        return domain, found

    async def snapshot(request: web.Request) -> web.Response:
        domain, found = model(request)
        if mode := failures.take(f"{domain}.read", domain):
            return await fail_response(mode)
        household.use_tz(request.query.get("tz"))
        return web.json_response(found.snapshot())

    async def call(request: web.Request) -> web.Response:
        domain, found = model(request)
        what = f"{domain}.{request.match_info['service']}"
        if mode := failures.take(f"{domain}.write", domain):
            trace(what, None, f"scripted failure {mode}")
            return await fail_response(mode)
        body = await request.json()
        household.use_tz(body.pop("tz", None))
        try:
            result = found.call(request.match_info["service"], body)
        except FamilyLinkError as err:
            trace(what, body, {"error": str(err)})
            return web.json_response({"error": str(err), "kind": err.kind}, status=400)
        except Exception as err:  # noqa: BLE001 - other models raise their own kinds the same way
            kind = getattr(err, "kind", None)
            if kind is None:
                raise
            trace(what, body, {"error": str(err)})
            return web.json_response({"error": str(err), "kind": kind}, status=400)
        trace(what, body, result)
        return web.json_response({"result": result})

    async def reset(request: web.Request) -> web.Response:
        body = await _json(request)
        household.use_tz(body.get("tz"))
        household.reset(int(body.get("seed", household.seed)))
        failures.clear()
        CALLS.clear()
        trace("control.reset", body, household.seed)
        return web.json_response({"ok": True, "seed": household.seed})

    async def knob(request: web.Request) -> web.Response:
        body = await _json(request)
        found = household.models.get(body.get("domain"))
        if found is None or body.get("name") not in found.knobs:
            return web.json_response({"error": "unknown knob"}, status=400)
        found.knobs[body["name"]] = body.get("value")
        return web.json_response({"knobs": found.knobs})

    async def parent(request: web.Request) -> web.Response:
        domain, found = model(request)
        body = await _json(request)
        household.use_tz(body.pop("tz", None))
        what = f"control.{domain}.{request.match_info['action']}"
        try:
            result = found.parent(request.match_info["action"], body)
        except Exception as err:  # noqa: BLE001
            trace(what, body, {"error": str(err)})
            return web.json_response({"error": str(err)}, status=400)
        trace(what, body, result)
        return web.json_response(result)

    async def state(_request: web.Request) -> web.Response:
        return web.json_response(household.data)

    async def log(request: web.Request) -> web.Response:
        try:
            start = max(0, int(request.query.get("from", 0)))
        except ValueError:
            return web.json_response({"error": "from must be a number"}, status=400)
        return web.json_response(
            {"calls": CALLS[start:], "count": len(CALLS)}, dumps=lambda o: json.dumps(o, default=str)
        )

    add_control(app, failures)
    app.router.add_post("/control/reset", reset)
    app.router.add_post("/control/knob", knob)
    app.router.add_get("/control/state", state)
    app.router.add_get("/control/log", log)
    app.router.add_post("/control/{domain}/{action}", parent)
    app.router.add_get("/{domain}/snapshot", snapshot)
    app.router.add_post("/{domain}/call/{service}", call)
    return app


async def _json(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


