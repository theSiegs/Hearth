"""hearth.notify v2 (notify_service.py, docs/home-assistant-integration.md, Pop-ups): answer buttons whose presses fire
hearth_notify_answered (a kid's phone or a kid's TV profile too, nothing runs), a tag that replaces or clears a message,
a kid's TV profile on a TV with notices.v2 only, and a parent's pause for a kid's message. v1 calls are unchanged."""

import pytest

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_capture_events
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth.attention import EVENT_NOTIFY_ANSWERED
from custom_components.hearth.const import DOMAIN
from test_attention import _household, _hub, _press
from helpers.init import TV_ID
from test_notice_event import ROLES, _notify, _pushes
from test_notices import _notice, _state, _tv
from helpers.phones import _options

V2 = ["events", "notices", "notices.v2"]
BUTTONS = [{"id": "coming", "title": "Coming!"}, {"id": "later", "title": "5 more min"}]


def _sams(notices: list[dict]) -> list[dict]:
    return [n for n in notices if n.get("for") == "person.sam"]


async def test_a_kid_s_message_shows_on_a_v2_tv_only(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret, users, sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    # A TV without notices.v2 shows adults' notices only: Sam's phone still gets it
    await _state(client, secret, _tv())
    answer = await _notify(hass, users["alex"], people=["person.sam"], message="Dinner!")
    assert answer["tvs"] == [] and answer["phones"] == ["notify.mobile_app_sam_phone"]
    assert not _sams((await _state(client, secret, _tv()))["notices"])
    # On a v2 TV it's in Sam's profile
    notices = (await _state(client, secret, _tv(V2)))["notices"]
    [notice] = _sams(notices)
    assert notice["message"] == "Dinner!" and "pause" not in notice


async def test_answer_buttons_on_a_phone_and_a_tv(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret, users, sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    await _state(client, secret, _tv(V2))
    answered = async_capture_events(hass, EVENT_NOTIFY_ANSWERED)
    service_calls = []
    hass.bus.async_listen("call_service", lambda e: service_calls.append(e))

    await _notify(hass, users["alex"], people=["person.sam"], message="Dinner!", tag="dinner", actions=BUTTONS)
    await hass.async_block_till_done()
    [push] = _pushes(sent["sam_phone"])
    buttons = push.data["data"]["actions"]
    assert [b["title"] for b in buttons] == ["Coming!", "5 more min"]
    assert all(b["action"].startswith("HEARTH_ANSWER|") for b in buttons)
    [notice] = _sams((await _state(client, secret, _tv(V2)))["notices"])
    assert notice["actions"] == [{"id": "0", "title": "Coming!", "answer": True}, {"id": "1", "title": "5 more min", "answer": True}]

    # Someone it didn't reach can't answer
    _press(hass, buttons[0]["action"], users["jordan"])
    await hass.async_block_till_done()
    assert not answered

    # The kid answers on the TV: no PIN, nothing runs, and the first answer takes it off everywhere
    service_calls.clear()
    response = await _notice(client, secret, {"key": notice["key"], "action": 1, "answer": True})
    assert response.status == 200, await response.text()
    await hass.async_block_till_done()
    [event] = answered
    assert event.data == {
        "key": notice["key"], "tag": "dinner", "action": "later", "title": "5 more min", "person": "person.sam",
        "device": TV_ID, "via": "tv",
    }
    assert not [c for c in service_calls if c.data["domain"] not in ("notify",)]
    assert not _sams((await _state(client, secret, _tv(V2)))["notices"])
    assert sent["sam_phone"][-1].data["message"] == "clear_notification"
    # Gone: a second press is 404
    assert (await _notice(client, secret, {"key": notice["key"], "action": 0, "answer": True})).status == 404


async def test_a_kid_answers_on_their_phone(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    _client, _secret, users, sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    answered = async_capture_events(hass, EVENT_NOTIFY_ANSWERED)
    await _notify(hass, people=["person.sam"], message="Bring the laundry up?", actions=BUTTONS)
    await hass.async_block_till_done()
    [push] = _pushes(sent["sam_phone"])
    _press(hass, push.data["data"]["actions"][0]["action"], users["sam"])
    await hass.async_block_till_done()
    [event] = answered
    assert event.data["person"] == "person.sam" and event.data["via"] == "phone" and event.data["action"] == "coming"
    assert event.data["tag"] is None and event.data["device"] is None


async def test_an_answer_button_needs_a_v2_tv(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret, users, _sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    await _state(client, secret, _tv())
    await _notify(hass, users["alex"], household=True, message="Pizza?", actions=BUTTONS)
    [notice] = [n for n in (await _state(client, secret, _tv()))["notices"] if n["message"] == "Pizza?"]
    # An older TV isn't shown answer buttons (it would ask for a PIN), and can't post one
    assert notice["actions"] == []
    assert (await _notice(client, secret, {"key": notice["key"], "action": 0, "answer": True})).status == 400


async def test_a_tag_replaces_and_clears(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret, users, sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    await _state(client, secret, _tv(V2))
    await _notify(hass, people=["person.sam", "person.jordan"], message="Dinner in 10", tag="dinner")
    await _notify(hass, people=["person.sam"], message="Dinner now", tag="dinner")
    await hass.async_block_till_done()
    keys = [i.key for i in _hub(hass).attention.items() if i.kind == "notify"]
    assert len(keys) == 1
    assert [n["message"] for n in _sams((await _state(client, secret, _tv(V2)))["notices"])] == ["Dinner now"]
    # Jordan's from the first one went too
    assert sent["jordan_iphone"][-1].data["message"] == "clear_notification"

    # Another message whose tag starts the same isn't it
    await _notify(hass, people=["person.sam"], message="Dishes, please", tag="dinner_done")
    answer = await hass.services.async_call(DOMAIN, "notify_clear", {"tag": "dinner"}, blocking=True, return_response=True)
    assert answer == {"cleared": keys}
    assert [n["message"] for n in _sams((await _state(client, secret, _tv(V2)))["notices"])] == ["Dishes, please"]
    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "notify_clear", {"tag": "Not A Tag!"}, blocking=True)


async def test_a_parent_s_pause_for_a_kid(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    client, secret, users, _sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    await _state(client, secret, _tv(V2))
    # An adult's own call, as themselves
    await _notify(hass, users["alex"], people=["person.sam"], message="Bedtime", pause=True, sender="person.alex")
    [notice] = _sams((await _state(client, secret, _tv(V2)))["notices"])
    assert notice["pause"] is True
    # An older TV isn't told to pause
    assert all("pause" not in n for n in (await _state(client, secret, _tv()))["notices"])

    # Refused: no sender, a kid as sender, an adult's message, another adult's user naming Alex
    for user, data in (
        (None, {"people": ["person.sam"]}),
        (None, {"people": ["person.sam"], "sender": "person.sam"}),
        (None, {"people": ["person.jordan"], "sender": "person.alex"}),
        (users["jordan"], {"people": ["person.sam"], "sender": "person.alex"}),
    ):
        with pytest.raises(ServiceValidationError):
            await _notify(hass, user, message="Stop", pause=True, **data)
    # An automation (no user) naming an adult sender may: Hearth's services trust a call with no user
    await _notify(hass, people=["person.sam"], message="Stop", pause=True, sender="person.jordan")


async def test_buttons_need_their_own_ids(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator) -> None:
    _client, _secret, users, _sent = await _household(hass, hass_client_no_auth)
    await _options(hass, roles=ROLES)
    with pytest.raises(ServiceValidationError):
        await _notify(hass, people=["person.sam"], message="?", actions=[{"id": "a", "title": "A"}, {"id": "a", "title": "B"}])
    with pytest.raises(Exception):
        await _notify(hass, people=["person.sam"], message="?", actions=[{"id": str(n), "title": "x"} for n in range(4)])
