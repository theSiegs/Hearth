"""A small client for the lab's Home Assistant: REST for states, services and config flows, the WebSocket for
commands. Scenarios use it; it reads LAB_HA_URL, LAB_HA_WS and LAB_HA_TOKEN (docs/testing.md)."""

from __future__ import annotations

import asyncio
import itertools
import os
from typing import Any

import aiohttp


class LabError(Exception):
    """A call the lab answered with an error."""


class Lab:
    def __init__(self, url: str | None = None, ws_url: str | None = None, token: str | None = None) -> None:
        self.url = (url or os.environ.get("LAB_HA_URL") or "http://127.0.0.1:8123").rstrip("/")
        self.ws_url = ws_url or os.environ.get("LAB_HA_WS") or self.url.replace("http", "ws", 1) + "/api/websocket"
        self.token = token or os.environ.get("LAB_HA_TOKEN") or ""
        self.session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ids = itertools.count(1)

    async def __aenter__(self) -> Lab:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        return self

    async def __aexit__(self, *exc) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self.session is not None:
            await self.session.close()

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def rest(self, method: str, path: str, json: Any = None, auth: bool = True) -> tuple[int, Any]:
        assert self.session is not None
        async with self.session.request(
            method, self.url + path, json=json, headers=self._headers if auth else {}
        ) as response:
            try:
                body = await response.json(content_type=None)
            except (aiohttp.ContentTypeError, ValueError):
                body = await response.text()
            return response.status, body

    async def state(self, entity_id: str) -> dict[str, Any] | None:
        status, body = await self.rest("GET", f"/api/states/{entity_id}")
        return body if status == 200 else None

    async def states(self) -> list[dict[str, Any]]:
        status, body = await self.rest("GET", "/api/states")
        if status != 200:
            raise LabError(f"states: {status} {body}")
        return body

    async def call(self, service: str, data: dict[str, Any] | None = None, response: bool = False) -> Any:
        """A service call; with [response], its response data."""
        domain, name = service.split(".", 1)
        if response:
            answer = await self.command(
                {
                    "type": "call_service",
                    "domain": domain,
                    "service": name,
                    "service_data": data or {},
                    "return_response": True,
                }
            )
            return (answer or {}).get("response")
        await self.command({"type": "call_service", "domain": domain, "service": name, "service_data": data or {}})
        return None

    async def _socket(self) -> aiohttp.ClientWebSocketResponse:
        if self._ws is not None and not self._ws.closed:
            return self._ws
        assert self.session is not None
        ws = await self.session.ws_connect(self.ws_url)
        hello = await ws.receive_json()
        if hello.get("type") != "auth_required":
            raise LabError(f"websocket: {hello}")
        await ws.send_json({"type": "auth", "access_token": self.token})
        answer = await ws.receive_json()
        if answer.get("type") != "auth_ok":
            raise LabError(f"websocket auth: {answer}")
        self._ws = ws
        return ws

    async def command(self, message: dict[str, Any]) -> Any:
        """One WebSocket command; its result, or LabError with the error."""
        ws = await self._socket()
        msg_id = next(self._ids)
        try:
            await ws.send_json({"id": msg_id, **message})
        except Exception:
            self._ws = None  # gone (Home Assistant restarted): the next command connects again
            raise
        while True:
            try:
                answer = await asyncio.wait_for(ws.receive_json(), 60)
            except Exception:
                self._ws = None
                await ws.close()
                raise
            if answer.get("id") != msg_id or answer.get("type") != "result":
                continue
            if not answer.get("success"):
                error = answer.get("error") or {}
                raise LabError(f"{error.get('code')}: {error.get('message')}")
            return answer.get("result")

    # Config flows (pairing a fake TV is approved this way, as an administrator would)

    async def flows(self) -> list[dict[str, Any]]:
        # The flows in progress: over the WebSocket (Home Assistant 2026.12 answers a GET of the REST path with 405)
        return await self.command({"type": "config_entries/flow/progress"})

    async def flow_step(self, flow_id: str, data: dict[str, Any]) -> dict[str, Any]:
        status, body = await self.rest("POST", f"/api/config/config_entries/flow/{flow_id}", json=data)
        if status != 200:
            raise LabError(f"flow {flow_id}: {status} {body}")
        return body
