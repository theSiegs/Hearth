"""The lab's Family Link stub against the real integration (testing/stubs/familylink/upstream.yaml, written from it by
refresh_upstream.py): every service there, no field the real one doesn't take, none required that it doesn't
require, every field it takes sent on to the fake; and Hearth reads set_daily_limit's error as it's really worded."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml

pytest.importorskip("homeassistant")
import voluptuous as vol  # noqa: E402

from testing.stubs import familylink as stub  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = yaml.safe_load((ROOT / "testing/stubs/familylink/upstream.yaml").read_text(encoding="utf-8"))
# The stub resolves these itself (the entity's child or device): never sent on by name
TARGETS = {"entity_id", "child_id"}


class _Services:
    def __init__(self) -> None:
        self.schemas: dict[str, vol.Schema | None] = {}

    def has_service(self, _domain: str, name: str) -> bool:
        return name in self.schemas

    def async_register(self, _domain, name, _handler, schema=None, supports_response=None) -> None:
        self.schemas[name] = schema


class _Hass:
    def __init__(self) -> None:
        self.services = _Services()


@pytest.fixture(scope="module")
def schemas() -> dict[str, vol.Schema | None]:
    hass = _Hass()
    stub._register_services(hass)
    return hass.services.schemas


def _fields(schema: vol.Schema) -> dict[str, bool]:
    return {str(key): isinstance(key, vol.Required) for key in schema.schema}


def _handled(schema: vol.Schema | None) -> bool:
    """A service the stub handles (not one it only registers so Hearth's has_service sees it)."""
    return schema is not None and not schema.extra == vol.ALLOW_EXTRA


def test_every_real_service_is_there(schemas) -> None:
    assert sorted(set(UPSTREAM["services"]) - set(schemas)) == []


@pytest.mark.parametrize("service", sorted(UPSTREAM["services"]))
def test_the_fields_are_the_real_ones(schemas, service: str) -> None:
    schema = schemas.get(service)
    if not _handled(schema):
        pytest.skip("registered only: Hearth doesn't call it")
    real = UPSTREAM["services"][service]
    mine = _fields(schema)
    assert sorted(set(mine) - set(real)) == [], "the stub takes a field the real service doesn't"
    assert sorted(k for k, required in mine.items() if required and not real.get(k)) == [], (
        "the stub requires a field the real service doesn't"
    )
    assert sorted(k for k, required in real.items() if required and k not in mine) == [], (
        "the real service requires a field the stub doesn't take"
    )
    sent = set(stub.FORWARDED[service]) | TARGETS
    assert sorted(set(mine) - sent) == [], "a field the stub takes is dropped before the fake"


def _hearth_pattern() -> re.Pattern:
    source = (ROOT / "custom_components/hearth/enforce.py").read_text(encoding="utf-8")
    found = re.search(r'^_NOT_APPLIED = re\.compile\(r"(.+)"\)$', source, re.M)
    assert found, "enforce.py's _NOT_APPLIED isn't where this test looks"
    return re.compile(found[1])


def test_hearth_reads_the_real_not_applied_error_as_the_fake_s() -> None:
    from testing.fakes.household.familylink import FamilyLinkError  # noqa: F401 - the fake's wording below

    pattern = _hearth_pattern()
    real = UPSTREAM["errors"]["set_daily_limit_not_applied"]
    fake = (ROOT / "testing/fakes/household/familylink.py").read_text(encoding="utf-8")
    assert "was not applied for device(s): " in fake
    found = pattern.search(real)
    assert found is not None and found[1] == "devphone01, devtablet01"
    assert pattern.search(
        "Daily limit of 0 minutes was not applied for device(s): devphone01, devtablet01. See the Family Link log "
        "for details."
    )[1] == "devphone01, devtablet01"
