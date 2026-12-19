"""Late devices (late_devices.py): a kid's devices kept open past bedtime every night until a time. Each night, each one
gets the one-day bedtime lift hearth.allow {device, bedtime: true} gives, from an hour before tonight's bedtime, never
over the early-morning Sleep; the kid's other devices still stop at bedtime."""

import pytest
import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import late_devices
from test_bedtime_lift import _household, _later, _sam, _sam_state, settled  # noqa: F401 - fixture
from helpers.init import TV_ID
from helpers.phones import _options

TV = f"hearth:{TV_ID}"


def _lifts(hass: HomeAssistant) -> list:
    return [e for e in _household(hass).device_extras.of("person.sam") if e.kind == "bedtime"]


async def _rule(hass: HomeAssistant, **rule) -> None:
    await _options(hass, late_devices={"person.sam": {"devices": ["hearth:tvs"], "until": "22:00", **rule}})


async def _tick(hass: HomeAssistant, freezer, minutes: int) -> None:
    await _later(hass, freezer, minutes)
    # The lift is given just after the recompute that finds it due
    await hass.async_block_till_done()


async def test_every_hearth_tv_stays_open_until_the_time_while_the_rest_stop_at_bedtime(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    client, secret, set_bedtime = await _sam(hass, hass_client_no_auth, freezer, 20, 0)
    written = len(set_bedtime)
    await _rule(hass)
    await _tick(hass, freezer, 1)
    # Bedtime is 21:30: nothing before 20:30
    assert _lifts(hass) == []

    await _tick(hass, freezer, 31)
    [lift] = _lifts(hass)
    assert lift.target == TV and dt_util.as_local(lift.until).strftime("%H:%M") == "22:00"
    assert lift.reason == "Every night until 22:00"

    await _tick(hass, freezer, 75)  # 21:46
    sam = await _sam_state(hass, client, secret)
    assert sam["locked"] is False
    assert dt_util.parse_datetime(sam["bedtime_lifted"]["until"]).strftime("%H:%M") == "22:00"
    # Everything else still stops at bedtime, and Family Link's bedtime isn't moved
    other = _household(hass)._person_document("person.sam")
    assert other["locked"] is True and other["lock"]["kind"] == "bedtime"
    assert len(set_bedtime) == written

    await _tick(hass, freezer, 15)  # 22:01
    sam = await _sam_state(hass, client, secret)
    assert sam["locked"] is True and sam["lock"]["kind"] == "bedtime"
    assert _lifts(hass) == []


async def test_the_morning_sleep_is_never_lifted(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    client, secret, _set_bedtime = await _sam(hass, hass_client_no_auth, freezer, 1, 0)
    await _rule(hass)
    await _tick(hass, freezer, 1)
    assert _lifts(hass) == []
    assert (await _sam_state(hass, client, secret))["locked"] is True


async def test_ended_by_an_adult_it_stays_ended_tonight_and_comes_back_tomorrow(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    from custom_components.hearth.const import DOMAIN

    await _sam(hass, hass_client_no_auth, freezer, 20, 45)
    await _rule(hass)
    await _tick(hass, freezer, 1)
    [lift] = _lifts(hass)
    await hass.services.async_call(DOMAIN, "allow_end", {"id": lift.id}, blocking=True)
    await _tick(hass, freezer, 5)
    assert _lifts(hass) == []
    # The next evening
    await _tick(hass, freezer, 24 * 60)
    assert [e.target for e in _lifts(hass)] == [TV]


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ({"days": ["sun"]}, "not tonight"),
        ({"until": "21:30"}, "bedtime is already at the until time"),
        ({"devices": ["hearth:someone-elses-tv"]}, "not one of the kid's devices"),
    ],
)
async def test_not_given(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer, rule: dict, why: str
) -> None:
    await _sam(hass, hass_client_no_auth, freezer, 21, 0)
    if rule.get("days") == ["sun"] and dt_util.now().weekday() == 6:
        rule = {"days": ["mon"]}
    await _rule(hass, **rule)
    await _tick(hass, freezer, 1)
    assert _lifts(hass) == [], why


async def test_an_adult_is_left_alone(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer, 21, 0)
    await _options(hass, roles={"person.sam": "adult"})
    await _rule(hass)
    await _tick(hass, freezer, 1)
    assert _lifts(hass) == []


@pytest.mark.parametrize(
    "value",
    [
        {"person.sam": {"devices": [], "until": "22:00"}},
        {"person.sam": {"devices": ["hearth:tvs"], "until": "24:00"}},
        {"person.sam": {"devices": ["hearth:tvs"], "until": "10 PM"}},
        {"person.sam": {"devices": ["hearth:tvs"], "until": "22:00", "days": ["monday"]}},
        {"sensor.sam": {"devices": ["hearth:tvs"], "until": "22:00"}},
    ],
)
def test_the_setting_refuses_odd_values(value: dict) -> None:
    with pytest.raises(vol.Invalid):
        late_devices.SCHEMA(value)


def test_the_setting_takes_a_rule() -> None:
    rule = {"person.sam": {"devices": ["hearth:tvs", "fl:abc"], "until": "22:00", "days": ["fri", "sat"]}}
    assert late_devices.SCHEMA(rule) == rule


async def test_the_bedtime_card_shows_the_rule_and_the_devices(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, freezer
) -> None:
    await _sam(hass, hass_client_no_auth, freezer, 12, 0)
    await _rule(hass)
    view = late_devices.view(_household(hass), "person.sam")
    assert view["rule"]["until"] == "22:00"
    assert TV in [d["id"] for d in view["devices"]]
