"""A kid's YouTube band and the weekly new channels (docs/contracts/youtube-band.md), against the contract's vectors
(docs/contracts/vectors/youtube-band.json)."""

from datetime import datetime
import json
from pathlib import Path
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import youtube_band
from custom_components.hearth.const import DOMAIN
from custom_components.hearth.watch import new_channels, new_channels_line
from helpers.init import _post
from test_panel import _ws
from helpers.people import KID, _household_with_sam, _tv_status

VECTORS = json.loads(
    (Path(__file__).resolve().parent.parent / "docs" / "contracts" / "vectors" / "youtube-band.json").read_text(
        encoding="utf-8"
    )
)


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _log(case: dict) -> list[dict]:
    return [{"t": _ms(e["t"]), "v": "aBcDeFgHiJk", "ch": e["ch"], "cid": e["cid"]} for e in case["log"]]


def _since(case: dict) -> int:
    return _ms(case["now"]) - case["days"] * 24 * 3600 * 1000


@pytest.mark.parametrize("case", VECTORS["new_channels"], ids=lambda c: c["name"])
def test_new_channels_vectors(case: dict) -> None:
    found = new_channels(_log(case), _since(case))
    if "new_channels_count" in case:
        assert found is not None and len(found) == case["new_channels_count"]
        assert [c["first"] for c in found] == sorted(c["first"] for c in found)
    elif case["new_channels"] is None:
        assert found is None
    else:
        assert found is not None
        assert [{**c, "first": _ms(c["first"])} for c in found] == [
            {**c, "first": _ms(c["first"])} for c in case["new_channels"]
        ]
    assert new_channels_line(found) == case["summary_line"]


@pytest.mark.parametrize("case", VECTORS["band_sent"], ids=lambda c: c["name"])
def test_band_sent_vectors(case: dict) -> None:
    """Household.youtube_band as the person document carries it."""
    from custom_components.hearth.household import Household

    options = {"roles": {"person.sam": case["role"]}}
    if case["option"] is not None:
        options["youtube_band"] = {"person.sam": case["option"]}

    class Fake:
        pass

    fake = Fake()
    fake.options = options
    band = Household.youtube_band(fake, "person.sam")
    assert ({"youtube_band": band} if band else {}) == case["person_document"]


def test_prune_drops_anyone_not_a_kid() -> None:
    options = {
        "roles": {"person.sam": "kid", "person.alex": "adult"},
        "youtube_band": {"person.sam": "older", "person.alex": "older", "person.gone": "older"},
    }
    assert youtube_band.prune(options)["youtube_band"] == {"person.sam": "older"}
    # Nothing left: the key goes
    assert "youtube_band" not in youtube_band.prune({"roles": {}, "youtube_band": {"person.sam": "older"}})
    # Nothing to drop: the same options
    same = {"roles": {"person.sam": "kid"}, "youtube_band": {"person.sam": "older"}}
    assert youtube_band.prune(same) is same


async def test_the_page_sets_the_band_and_the_tv_is_told(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_ws_client
) -> None:
    client, secret = await _household_with_sam(hass, hass_client_no_auth)
    ws = await hass_ws_client(hass)

    async def person_document() -> dict:
        response = await _post(client, secret, body=_tv_status())
        assert response.status == 200
        return (await response.json())["state"]["profiles"][KID]

    # Not set: younger
    assert (await person_document())["youtube_band"] == "younger"

    assert (await _ws(ws, {"type": "hearth/config/set", "key": "roles", "value": {"person.sam": "kid"}}))["success"]
    await hass.async_block_till_done()
    answer = await _ws(ws, {"type": "hearth/config/set", "key": "youtube_band", "value": {"person.sam": "older"}})
    assert answer["success"], answer
    await hass.async_block_till_done()
    assert (await _ws(ws, {"type": "hearth/config"}))["result"]["youtube_band"] == {"person.sam": "older"}
    assert (await person_document())["youtube_band"] == "older"

    # Only the two bands
    answer = await _ws(ws, {"type": "hearth/config/set", "key": "youtube_band", "value": {"person.sam": "teen"}})
    assert not answer["success"] and answer["error"]["code"] == "invalid"

    # Made an adult: the band goes, and an adult's document has none
    assert (await _ws(ws, {"type": "hearth/config/set", "key": "roles", "value": {"person.sam": "adult"}}))["success"]
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert "youtube_band" not in entry.options
    # A band for an adult isn't kept either
    await _ws(ws, {"type": "hearth/config/set", "key": "youtube_band", "value": {"person.sam": "older"}})
    await hass.async_block_till_done()
    assert "youtube_band" not in hass.config_entries.async_entries(DOMAIN)[0].options

    # A kid again: younger
    assert (await _ws(ws, {"type": "hearth/config/set", "key": "roles", "value": {"person.sam": "kid"}}))["success"]
    await hass.async_block_till_done()
    assert (await person_document())["youtube_band"] == "younger"


async def test_the_digest_names_new_channels(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, secret = await _household_with_sam(hass, hass_client_no_auth)
    now = dt_util.utcnow()
    now_ms = int(now.timestamp() * 1000)
    day = 24 * 3600 * 1000
    entries = [
        (now_ms - 10 * day, "oLdOlDoLdOl", "Old channel", "UC" + "o" * 22),
        (now_ms - 2 * day, "aBcDeFgHiJk", "Old channel", "UC" + "o" * 22),
        (now_ms - day, "zYxWvUtSrQp", "New channel", "UC" + "n" * 22),
        (now_ms - 1000, "qWeRtYuIoPa", "New channel", "UC" + "n" * 22),
    ]
    # The events endpoint takes only the last day: put the older ones straight into the log
    household = hass.config_entries.async_entries(DOMAIN)[0].runtime_data.household
    for t, video, channel, cid in entries:
        household.watch.add_started("person.sam", {"t": t, "v": video, "title": "A video", "ch": channel, "cid": cid}, "tv")

    digest = await hass.services.async_call(DOMAIN, "watch_digest", {}, blocking=True, return_response=True)
    sam = digest["people"][0]
    assert [(c["channel"], c["videos"]) for c in sam["new_channels"]] == [("New channel", 2)]
    assert sam["log_since"] is not None
    assert "New channels: New channel (2)." in digest["summary"]

    # A window older than the log: nothing to compare against
    digest = await hass.services.async_call(DOMAIN, "watch_digest", {"days": 30}, blocking=True, return_response=True)
    assert digest["people"][0]["new_channels"] is None
    assert "New channels" not in digest["summary"]
