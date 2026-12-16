"""A fake ntfy server (push.py's "changed" pings to phones): it takes publishes and keeps them for scenarios to read.

    python -m testing.fakes.ntfy --port 18101

POST /<topic> (a body, as ntfy takes it) -> 200 {"id", "topic", "time"}. GET /control/messages -> every publish since
the last reset; POST /control/reset clears them. Failures: testing/fakes/control.py (scope "ntfy").
"""

from __future__ import annotations

import argparse
import itertools
import time

from aiohttp import web

from testing.fakes.control import Failures, add_control, fail_response


def make_app() -> web.Application:
    app = web.Application()
    failures = Failures(("ntfy",))
    messages: list[dict] = []
    ids = itertools.count(1)

    async def publish(request: web.Request) -> web.Response:
        if mode := failures.take("ntfy"):
            return await fail_response(mode)
        topic = request.match_info["topic"]
        body = await request.text()
        message = {"id": str(next(ids)), "topic": topic, "time": int(time.time()), "message": body[:4096]}
        messages.append(message)
        return web.json_response(message)

    async def read(_request: web.Request) -> web.Response:
        return web.json_response({"messages": messages})

    async def reset(_request: web.Request) -> web.Response:
        messages.clear()
        failures.clear()
        return web.json_response({"ok": True})

    add_control(app, failures)
    app.router.add_get("/control/messages", read)
    app.router.add_post("/control/reset", reset)
    app.router.add_post("/{topic}", publish)
    app.router.add_put("/{topic}", publish)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m testing.fakes.ntfy")
    parser.add_argument("--port", type=int, default=18101)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    web.run_app(make_app(), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
