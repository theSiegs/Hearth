"""The contract pages stay in step with the code: every hearth/... WebSocket command is on websocket.md and every
command there is registered; the integration version on BOUNDARIES.md is the manifest's."""

from __future__ import annotations

import json
import pathlib
import re

from homeassistant.core import HomeAssistant

from helpers.init import _set_up

REPO = pathlib.Path(__file__).resolve().parent.parent
DOCS = REPO / "docs" / "contracts"


def _expand(text: str) -> set[str]:
    """`hearth/a/{b,c/d}` -> {hearth/a/b, hearth/a/c/d}; arguments after a space are dropped."""
    text = text.split(" ")[0]
    match = re.search(r"\{([^{}]*)\}", text)
    if not match:
        return {text}
    head, tail = text[: match.start()], text[match.end() :]
    return set().union(*(_expand(head + part + tail) for part in match.group(1).split(",")))


def documented_commands() -> set[str]:
    page = (DOCS / "websocket.md").read_text(encoding="utf-8")
    found = set().union(*(_expand(code) for code in re.findall(r"`(hearth/[^`]+)`", page)))
    return {name for name in found if not name.endswith("...")}  # "hearth/..." means the family


def test_expand() -> None:
    assert _expand("hearth/todo/list {person}") == {"hearth/todo/list"}
    assert _expand("hearth/schedule/{get,mode/remove}") == {"hearth/schedule/get", "hearth/schedule/mode/remove"}


async def test_every_websocket_command_is_on_the_contract_page(hass: HomeAssistant) -> None:
    await _set_up(hass)
    registered = {name for name in hass.data["websocket_api"] if name.startswith("hearth/")}
    documented = documented_commands()
    assert not registered - documented, f"not on websocket.md: {sorted(registered - documented)}"
    assert not documented - registered, f"on websocket.md but not registered: {sorted(documented - registered)}"


def test_boundaries_names_the_manifest_version() -> None:
    version = json.loads((REPO / "custom_components" / "hearth" / "manifest.json").read_text(encoding="utf-8"))["version"]
    page = (DOCS / "BOUNDARIES.md").read_text(encoding="utf-8")
    named = set(re.findall(r"\b(20\d\d\.\d\d\.\d\d)\b", page))
    assert named == {version}, f"BOUNDARIES.md names {sorted(named)}, manifest.json is {version}"
