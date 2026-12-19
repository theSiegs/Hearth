"""Every registered hearth.* service is documented field for field: its schema's keys, the fields in services.yaml and
the fields in strings.json (and the English translation) are the same set, both ways. Other projects (Mantel,
Whereabouts, Glint) read services.yaml to know what they may send."""

from __future__ import annotations

import json
import pathlib

import voluptuous as vol
import yaml

from homeassistant.core import HomeAssistant

from custom_components.hearth.const import DOMAIN
from helpers.init import _set_up

ROOT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "hearth"


def _keys(schema) -> set[str] | None:
    """The field names a service schema accepts, or None when it isn't a plain mapping schema."""
    if schema is None:
        return set()
    if isinstance(schema, vol.Schema):
        return _keys(schema.schema)
    if isinstance(schema, dict):
        return {str(getattr(key, "schema", key)) for key in schema}
    for part in getattr(schema, "validators", ()):  # vol.All / vol.Any: the first mapping inside
        found = _keys(part)
        if found:
            return found
    return None


def _documented(path: pathlib.Path) -> dict[str, set[str]]:
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) if path.suffix == ".yaml" else json.loads(text)["services"]
    return {name: set((spec or {}).get("fields") or {}) for name, spec in data.items()}


async def test_every_service_is_documented_field_for_field(hass: HomeAssistant) -> None:
    await _set_up(hass)
    registered = hass.services.async_services()[DOMAIN]
    docs = {
        "services.yaml": _documented(ROOT / "services.yaml"),
        "strings.json": _documented(ROOT / "strings.json"),
        "translations/en.json": _documented(ROOT / "translations" / "en.json"),
    }
    problems = []
    for name, documented in docs.items():
        for extra in sorted(set(documented) - set(registered)):
            problems.append(f"{name}: {extra} isn't a registered service")
    for service, entry in sorted(registered.items()):
        keys = _keys(entry.schema)
        assert keys is not None, f"{service}: schema shape not understood"
        for name, documented in docs.items():
            if service not in documented:
                problems.append(f"{name}: {service} missing")
                continue
            if missing := keys - documented[service]:
                problems.append(f"{name}: {service} doesn't document {sorted(missing)}")
            if extra := documented[service] - keys:
                problems.append(f"{name}: {service} documents {sorted(extra)}, which the schema doesn't take")
    assert not problems, "\n".join(problems)
