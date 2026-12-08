"""hearth.glint_ask (glint_ask.py; Glint's glint-agent-ha.md, contract 1.1): an administrator reads a Glint phone
through its agent mailbox, never changes it. Who may call it, the phone list, the switch, reads only (the service's
list and the phone's own glint.hello classes), answers from the state document, a request with `mode: "read"` that
is answered in time or queued and fetched later, and another adult's phone."""

import asyncio
import json
from pathlib import Path

import pytest

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import client_settings, glint_agent, glint_ask
from custom_components.hearth.const import DOMAIN
from custom_components.hearth.glint_agent import INBOX

from test_glint_agent import (
    ALEX_PHONE,
    JORDAN_PHONE,
    ON_STATE,
    SAM_PHONE,
    STATE_DOC,
    _household,
    _hub,
    _outbox,
    _publish,
    _until_requested,
)

HELLO = {"actions": [
    {"id": "glint.hello", "class": "meta"},
    {"id": "start.get", "class": "read"},
    {"id": "groups.diagnose", "class": "read"},
    {"id": "hearth.diagnose", "class": "write"},
    {"id": "start.change", "class": "write"},
]}


async def _ask(hass: HomeAssistant, user, **data):
    return await hass.services.async_call(
        DOMAIN, "glint_ask", data, blocking=True, return_response=True,
        context=Context(user_id=user.id if user else None),
    )


async def test_only_an_active_administrator(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    _entry, _client, _secrets, users = await _household(hass, hass_client_no_auth)
    # An adult of the household who isn't an administrator, and a call with no user
    for user in (users["alex"], None):
        with pytest.raises(Unauthorized):
            await _ask(hass, user)
    assert len((await _ask(hass, hass_admin_user))["phones"]) == 3
    hass_admin_user.is_active = False
    with pytest.raises(Unauthorized):
        await _ask(hass, hass_admin_user)


async def test_the_phone_list(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth, states=False)
    _publish(hass, SAM_PHONE, STATE_DOC)
    _publish(hass, JORDAN_PHONE, {**ON_STATE, "channel": "off"})
    listed = {p["id"]: p for p in (await _ask(hass, hass_admin_user))["phones"]}
    assert set(listed) == {SAM_PHONE, ALEX_PHONE, JORDAN_PHONE}
    sam = listed[SAM_PHONE]
    assert (sam["name"], sam["person"], sam["person_name"], sam["kid_phone"], sam["channel"], sam["glint"]) == (
        "Sam's phone", "person.sam", "Sam", True, "on", "2026.11.15"
    )
    assert sam["state_updated"] == STATE_DOC["updated"] and sam["bell"] is False
    assert (listed[JORDAN_PHONE]["channel"], listed[ALEX_PHONE]["channel"]) == ("off", "unknown")


async def test_switch_off_refuses_and_queues_nothing(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth, states=False)
    _publish(hass, JORDAN_PHONE, {**ON_STATE, "channel": "off"})
    hub = _hub(hass)
    for phone in ("Alex's phone", "Jordan's phone"):
        with pytest.raises(ServiceValidationError, match="off: home assistant access is off"):
            await _ask(hass, hass_admin_user, phone=phone, action="groups.diagnose")
    assert hub.glint_agent.doc(ALEX_PHONE, INBOX) is None and hub.glint_agent.doc(JORDAN_PHONE, INBOX) is None


async def test_reads_only(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth)
    hub = _hub(hass)
    for action in ("start.change", "chats.find", "calendars.get"):
        with pytest.raises(ServiceValidationError, match="not_a_read"):
            await _ask(hass, hass_admin_user, phone="sam", action=action, wait_s=0)
    # The phone's own list wins: it says hearth.diagnose is a write there, and doesn't list notify.get
    _publish(hass, SAM_PHONE, {**ON_STATE, "hello": HELLO})
    for action in ("hearth.diagnose", "notify.get"):
        with pytest.raises(ServiceValidationError, match="doesn't list"):
            await _ask(hass, hass_admin_user, phone="sam", action=action, wait_s=0)
    assert hub.glint_agent.pending(SAM_PHONE) == []
    assert (await _ask(hass, hass_admin_user, phone="sam", action="groups.diagnose", wait_s=0))["status"] == "queued"


async def test_state_first_unless_fresh(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth)
    _publish(hass, SAM_PHONE, {**STATE_DOC, "hello": HELLO})
    hub = _hub(hass)
    start = await _ask(hass, hass_admin_user, phone="Sam", action="start.get")
    assert start == {"phone": "Sam's phone", "status": "state", "result": STATE_DOC["start"],
                     "as_of": STATE_DOC["updated"]}
    assert (await _ask(hass, hass_admin_user, phone="sam", action="glint.hello"))["result"] == HELLO
    assert hub.glint_agent.pending(SAM_PHONE) == []
    # fresh, or a section the phone didn't publish: asked on the phone
    assert (await _ask(hass, hass_admin_user, phone="sam", action="start.get", fresh=True, wait_s=0))["status"] == "queued"
    _publish(hass, ALEX_PHONE, ON_STATE)
    assert (await _ask(hass, hass_admin_user, phone="alex", action="phone.get", wait_s=0))["status"] == "queued"


async def test_a_read_answered_in_time(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user, monkeypatch
) -> None:
    await _household(hass, hass_client_no_auth, alex_user=hass_admin_user)
    monkeypatch.setattr(glint_agent, "WAIT_FOR", 5)
    hub = _hub(hass)
    # Jordan is another adult: an administrator may read that phone
    call = asyncio.create_task(_ask(hass, hass_admin_user, phone="Jordan's phone", action="groups.diagnose",
                                    args={"group": "video"}))
    [request] = await _until_requested(hub, JORDAN_PHONE)
    assert {k: request[k] for k in ("agent", "user", "origin", "action", "args", "mode")} == {
        "agent": "claude code", "user": hass_admin_user.id, "origin": "text", "action": "groups.diagnose",
        "args": {"group": "video"}, "mode": "read",
    }
    result = {"groups": [{"id": "video", "ok": True}]}
    _outbox(hub, JORDAN_PHONE, {"id": request["id"], "status": "applied", "action": "groups.diagnose",
                                "agent": "claude code", "result": result, "at": "2026-12-08T18:00:00Z"})
    answer = await call
    assert answer == {"phone": "Jordan's phone", "status": "applied", "request": request["id"], "result": result,
                      "as_of": "2026-12-08T18:00:00Z"}
    event = hub.household.history.events[-1]
    assert (event["kind"], event["tool"], event["device"], event["via"]) == ("assist", "glint_ask", JORDAN_PHONE,
                                                                             "service")


async def test_queued_then_fetched(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth)
    hub = _hub(hass)
    queued = await _ask(hass, hass_admin_user, phone="sam", action="hearth.diagnose", wait_s=0)
    assert queued["status"] == "queued"
    request_id = queued["request"]
    assert (await _ask(hass, hass_admin_user, phone="sam", request=request_id))["status"] == "queued"
    _outbox(hub, SAM_PHONE, {"id": request_id, "status": "applied", "action": "hearth.diagnose",
                             "result": {"paired": True}, "result_cut": True, "at": "2026-12-08T18:00:00Z"})
    await hass.async_block_till_done()
    fetched = await _ask(hass, hass_admin_user, phone="sam", request=request_id)
    assert (fetched["status"], fetched["result"], fetched["result_cut"]) == ("applied", {"paired": True}, True)
    _outbox(hub, SAM_PHONE, {"id": "r-other", "status": "refused", "code": "read_only", "message": "a write"})
    with pytest.raises(ServiceValidationError, match="not_found"):
        await _ask(hass, hass_admin_user, phone="sam", request="r-nothing")


async def test_naming_the_phone(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth)
    assert (await _ask(hass, hass_admin_user, phone=SAM_PHONE, action="start.get"))["phone"] == "Sam's phone"
    with pytest.raises(ServiceValidationError, match="not_found: no Glint phone called Pat"):
        await _ask(hass, hass_admin_user, phone="Pat", action="start.get")
    with pytest.raises(ServiceValidationError, match="Name the phone"):
        await _ask(hass, hass_admin_user, action="start.get")


VECTORS = Path(__file__).parent / "vectors" / "agent-read"
READ_MODE = json.loads((VECTORS / "read-mode.json").read_text(encoding="utf-8"))
SIZES = json.loads((VECTORS / "sizes.json").read_text(encoding="utf-8"))


def test_the_read_list_is_glint_s() -> None:
    assert set(glint_ask.READ_ACTIONS) == set(READ_MODE["read_list"])
    assert set(glint_ask.READ_CLASSES) == set(READ_MODE["classes_that_run"])


# Hearth only ever queues read-mode requests: the cases of an ordinary request (mode null) are Glint's alone
@pytest.mark.parametrize(
    "case", [c for c in READ_MODE["cases"] if c["mode"] is not None], ids=lambda c: c["name"]
)
def test_glint_s_read_mode_vectors(case) -> None:
    actions = [{"id": case["action"], "class": case["class"]}] if case["class"] is not None else []
    state = {"channel": "on", "hello": {"actions": actions}}
    if case["want"] == "run":
        glint_ask._check_read(state, case["action"])
    else:
        with pytest.raises(ServiceValidationError, match="not_a_read"):
            glint_ask._check_read(state, case["action"])


def test_glint_s_caps() -> None:
    caps = SIZES["caps"]
    assert caps["args_bytes"] == glint_agent.MAX_ARGS_BYTES
    assert caps["inbox_bytes"] == glint_agent.MAX_INBOX_BYTES
    assert caps["inbox_requests"] == glint_agent.MAX_REQUESTS
    assert caps["wait_s_max"] == glint_agent.WAIT_FOR
    # The phone's documents fit Hearth's cap per document
    assert max(caps["outbox_bytes"], caps["state_bytes"]) <= client_settings.MAX_DATA_BYTES


async def test_settings_get_answers_from_look(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    await _household(hass, hass_client_no_auth)
    _publish(hass, SAM_PHONE, STATE_DOC)
    answer = await _ask(hass, hass_admin_user, phone="sam", action="settings.get")
    assert (answer["status"], answer["result"]) == ("state", STATE_DOC["look"])
