"""What a TV signed in as a user who isn't an administrator follows without Home Assistant's events (T-186): a parent's
OK asked on the adults' phones through the integration (parent_approval.py), and the kids' controls rule's version as
an entity (sensor.hearth_kid_controls_version)."""

from datetime import timedelta

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import label_registry as lr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hearth import kid_controls, parent_approval, switch_approval
from custom_components.hearth.apps import CONF_ASK_NOTIFY
from custom_components.hearth.const import DOMAIN
from custom_components.hearth.phones import CONF_ASK_NOTIFY_OFF
from helpers.init import TV_ID, _post
from helpers.people import _tv_status
from helpers.phones import _options, _two_adults

URL = f"/api/hearth/device/{TV_ID}/parent_approval"
SWITCH_URL = f"/api/hearth/device/{TV_ID}/switch_approval"
VERSION = "sensor.hearth_kid_controls_version"


async def _ready(hass: HomeAssistant, hass_client_no_auth):
    """Alex and Jordan are adults with a phone each; Alex is the TV's "Owner" profile (user:0), Sam (user:10) a kid."""
    client, secret, alex, jordan = await _two_adults(hass, hass_client_no_auth)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await _options(hass, profiles={**entry.options.get("profiles", {}), "name:owner": "person.alex"})
    assert (await _post(client, secret, body=_tv_status(hearthtube_s=60))).status == 200
    return client, {"X-Hearth-Secret": secret}, alex, jordan


async def _answer(hass: HomeAssistant, action: str, user_id: str | None = None) -> None:
    hass.bus.async_fire("mobile_app_notification_action", {"action": action}, context=Context(user_id=user_id))
    await hass.async_block_till_done()


async def _status(client, headers, request_id: str, timeout: int = 0) -> str:
    return (await (await client.get(f"{URL}/{request_id}?timeout={timeout}", headers=headers)).json())["request"]["status"]


async def test_every_adult_s_phone_is_asked_and_only_an_adult_s_allow_counts(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    client, headers, alex, jordan = await _ready(hass, hass_client_no_auth)
    answered = async_capture_events(hass, parent_approval.EVENT_PARENT_APPROVAL)

    started = await client.post(URL, json={"purpose": "pin", "profile_id": "user:0"}, headers=headers)
    assert started.status == 200
    body = await started.json()
    request_id = body["request"]["id"]
    assert body["request"]["status"] == "pending" and len(request_id) == 32
    assert body["phones"] == 2 and body["expires"] == switch_approval.ANSWER_SECONDS
    # Both adults, on their own phones, in Hearth's words: the TV and the profile in front
    assert len(alex) == 1 and len(jordan) == 1
    sent = alex[0].data
    assert sent["title"] == "TV: unlock the Parent PIN?"
    assert "Alex's profile" in sent["message"]
    assert [a["action"] for a in sent["data"]["actions"]] == [
        f"HEARTH_PARENT_OK_ALLOW_{request_id}",
        f"HEARTH_PARENT_OK_DENY_{request_id}",
    ]
    assert sent["data"]["tag"] == f"hearth-parent-ok-{request_id}"
    assert await _status(client, headers, request_id) == "pending"

    # Not a switch's answer, not a kid's, not one without a user; and Home Assistant's list never shows the id
    from homeassistant.components import persistent_notification

    notices = persistent_notification._async_get_or_create_notifications(hass)
    assert notices and all(request_id not in n for n in notices)
    await _answer(hass, f"HEARTH_SWITCH_ALLOW_{request_id}", hass_admin_user.id)
    kid = await hass.auth.async_create_user("Sam")
    await _answer(hass, f"HEARTH_PARENT_OK_ALLOW_{request_id}", kid.id)
    await _answer(hass, f"HEARTH_PARENT_OK_ALLOW_{request_id}")
    assert await _status(client, headers, request_id) == "pending"

    await _answer(hass, f"HEARTH_PARENT_OK_ALLOW_{request_id}", hass_admin_user.id)
    assert await _status(client, headers, request_id, 5) == "allowed"
    # Off both phones; who answered is told
    for phone in (alex, jordan):
        assert phone[-1].data == {"message": "clear_notification", "data": {"tag": f"hearth-parent-ok-{request_id}"}}
    assert [(e.data["answer"], e.data["purpose"], e.data["person"], e.data["user_id"]) for e in answered] == [
        ("allowed", "pin", "person.alex", hass_admin_user.id)
    ]
    # Used once
    await _answer(hass, f"HEARTH_PARENT_OK_DENY_{request_id}", hass_admin_user.id)
    assert await _status(client, headers, request_id) == "allowed" and len(answered) == 1


async def test_a_switch_s_answer_and_a_parent_s_ok_stay_apart(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    client, headers, _, _ = await _ready(hass, hass_client_no_auth)
    switch = (await (await client.post(SWITCH_URL, json={"profile_id": "user:0"}, headers=headers)).json())["request"]
    parent = (await (await client.post(URL, json={"purpose": "join"}, headers=headers)).json())["request"]
    # Each kind has its own waiting request per TV, and its own ids
    assert (await client.get(f"{URL}/{switch['id']}", headers=headers)).status == 404
    assert (await client.get(f"{SWITCH_URL}/{parent['id']}", headers=headers)).status == 404
    await _answer(hass, f"HEARTH_PARENT_OK_DENY_{parent['id']}", hass_admin_user.id)
    assert await _status(client, headers, parent["id"]) == "denied"
    read = await (await client.get(f"{SWITCH_URL}/{switch['id']}", headers=headers)).json()
    assert read["request"]["status"] == "pending"


async def test_only_adults_phones_that_get_requests(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator
) -> None:
    client, headers, alex, jordan = await _ready(hass, hass_client_no_auth)
    # Sam's phone is the household's chosen requests phone, and Jordan's requests are off: only Alex is asked
    sam = async_mock_service(hass, "notify", "mobile_app_sam_phone")
    await _options(hass, **{CONF_ASK_NOTIFY: "notify.mobile_app_sam_phone", CONF_ASK_NOTIFY_OFF: ["person.jordan"]})
    body = await (await client.post(URL, json={"purpose": "join"}, headers=headers)).json()
    assert body["phones"] == 1 and len(alex) == 1 and not jordan and not sam
    title = alex[0].data["title"]
    assert title.startswith("TV: let ") and title.endswith(" join the household?")
    # Nobody's: no_phone
    await _options(hass, **{CONF_ASK_NOTIFY_OFF: ["person.jordan", "person.alex"]})
    none = await client.post(URL, json={"purpose": "pin"}, headers=headers)
    assert none.status == 404 and (await none.json())["error"] == "no_phone"


async def test_withdraw_expiry_and_bad_asks(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, hass_admin_user
) -> None:
    client, headers, alex, _ = await _ready(hass, hass_client_no_auth)
    assert (await client.post(URL, json={"purpose": "pin"}, headers={"X-Hearth-Secret": "nope"})).status == 401
    for bad in ({}, {"purpose": "open"}, {"purpose": "pin", "profile_id": 5}, {"purpose": "pin", "profile_id": ""}):
        assert (await client.post(URL, json=bad, headers=headers)).status == 400, bad

    first = (await (await client.post(URL, json={"purpose": "pin"}, headers=headers)).json())["request"]["id"]
    # Without a profile: no name in the words
    assert "profile" not in alex[0].data["message"]
    withdrawn = await (await client.delete(f"{URL}/{first}", headers=headers)).json()
    assert withdrawn["request"]["status"] == "withdrawn"
    assert alex[-1].data["data"] == {"tag": f"hearth-parent-ok-{first}"}
    await _answer(hass, f"HEARTH_PARENT_OK_ALLOW_{first}", hass_admin_user.id)
    assert await _status(client, headers, first) == "withdrawn"

    # A newer one withdraws the waiting one; no answer in time: expired, then gone
    second = (await (await client.post(URL, json={"purpose": "pin"}, headers=headers)).json())["request"]["id"]
    third = (await (await client.post(URL, json={"purpose": "join"}, headers=headers)).json())["request"]["id"]
    assert await _status(client, headers, second) == "withdrawn"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=switch_approval.ANSWER_SECONDS + 1))
    await hass.async_block_till_done()
    assert await _status(client, headers, third) == "expired"
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=switch_approval.ANSWER_SECONDS + switch_approval.KEEP_SECONDS + 2),
    )
    await hass.async_block_till_done()
    assert (await client.get(f"{URL}/{third}", headers=headers)).status == 404
    assert (await client.get(f"{URL}/{'0' * 32}", headers=headers)).status == 404


async def test_the_kid_controls_version_is_an_entity_that_changes_with_the_event(
    hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, monkeypatch
) -> None:
    monkeypatch.setattr(kid_controls, "CHANGE_DELAY", 60.0)
    await _ready(hass, hass_client_no_auth)
    events = async_capture_events(hass, kid_controls.EVENT_KID_CONTROLS_CHANGED)
    state = hass.states.get(VERSION)
    assert state is not None and state.state == str(kid_controls.version(hass)) and int(state.state) > 0
    before = state.state

    lr.async_get(hass).async_create("Kid blocked")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert len(events) == 1
    assert hass.states.get(VERSION).state == str(events[0].data["version"]) != before
