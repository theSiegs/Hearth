# Hearth TV contract

Owner: Hearth (the Home Assistant integration, `custom_components/hearth`), because it is the server. This page is the
contract between it and Hearth TV (the Google TV app, [theSiegs/HearthTV](https://github.com/theSiegs/HearthTV)):
every call between the two, what each side sends and reads, and what each does without the other. It is an inventory
of the code on both sides as of 2026.11.53, not a design. The generic device API that any client relies on is
[device-api.md](device-api.md) (contract 3); where this page overlaps it, it links there instead of repeating it.

**A change to this contract needs this page and both contract tests updated together:**
`ha_tests/test_hearth_tv_contract.py` (here) and the fixture test in Hearth TV
(`android/app/src/test/java/com/thesiegs/hearth/TvStateDocumentFixtureTest.java`). Both read the same fixture,
`contract_fixtures/tv_state_document.json`, which is kept in both repos (here `ha_tests/contract_fixtures/`, in Hearth
TV `android/app/src/test/resources/contract_fixtures/`). **The two copies must stay identical.**

Two tests here guard this contract, each for its own part:

| Test | What it guards |
| --- | --- |
| `ha_tests/test_hearth_tv_contract.py` | the **shape** of the state document: the contract version (`const.CONTRACT`) and the top-level keys, read from this page's marked block (below), against what Home Assistant sends and against the fixture's `document` |
| `ha_tests/test_client_contract.py` | the **behaviour** of contract 3 for every client: the client locked at pairing and its checks, the never-paused exemption, PIN grants, client settings, and what a TV's person document says at each of the fixture's `moments` (evening, bedtime, bedtime lifted, paused, YouTube allowed, video allowed until a time) |

Hearth TV's `TvStateDocumentFixtureTest` reads the same fixture from the other side.

Citations: `HA:` paths are in this repo under `custom_components/hearth/`. `TV:` paths are in Hearth TV under
`android/app/src/main/java/com/thesiegs/hearth/` (and `lib/` for Flutter). Line numbers are as of 2026.11.53.

TV-side docs that belong with this page (they live in Hearth TV):
[tv-remote-api.md](https://github.com/theSiegs/HearthTV/blob/master/docs/tv-remote-api.md) (phones talking to a TV),
[household-sync.md](https://github.com/theSiegs/HearthTV/blob/master/docs/household-sync.md) (TV-to-TV sync),
[provider-contract.md](https://github.com/theSiegs/HearthTV/blob/master/docs/provider-contract.md) (HearthTube reading
Hearth TV), [pin-recipes.md](https://github.com/theSiegs/HearthTV/blob/master/docs/pin-recipes.md) (streaming-app PIN
screens).

## The state document

<!-- hearth-tv-contract:state-document -->
```text
contract: 3
always: profiles youtube_blocks commands people version contract
optional: adult_phones notices parent_pins_version parent_pins client_settings bluetooth_proxy voice_pause
```
<!-- /hearth-tv-contract:state-document -->

The block above is read by `ha_tests/test_hearth_tv_contract.py`: `contract` must be `const.CONTRACT`, a TV's document
must carry every `always` key and no key outside the two lists, and the shared fixture's `document` must carry exactly
the listed keys. Keep its format (`name: word word ...`) and its two markers.

A TV gets its state document as `state` in every status answer (`POST .../status`, below). It is built by
`Household.document_for` (HA: household.py:2068-2132).

| Key | When | What | TV reads it |
|---|---|---|---|
| `profiles` | always | `{profile_id: person document}` for each profile in this status's `usage_today` or `profile_id` that is mapped to a person (household.py:2078-2083). Person document below | yes (TV: HaAllowance.java:219-302) |
| `youtube_blocks` | always | `{profile_id: {videos, channels, words, labels}}` for every mapped profile (household.py:2086-2090; watch.py:214-225) | yes (TV: ParentBlocks.java:155-183) |
| `commands` | always | one-shot commands (`hearth.play_on_tv`) for this TV (household.py:2093; commands.py:126-128) | **no**: the TV doesn't declare `commands.play` (TV: HaStatusReporter.java:56-59) |
| `people` | always | `{profile_id: person}` for the mapped profiles (household.py:2096) | yes (TV: HaAllowance.java:138-164) |
| `adult_phones` | an adult profile's person has a companion app | `{profile_id: [notify service]}` (household.py:2101-2102, 2134-2144) | yes (TV: PhoneApproval.java:155-162) |
| `notices` | the TV declared cap `notices` | attention items for TVs, `[{key, tag, title, message, urgency, actions[{id, title, answer?}], for?, expires?, pause?}]` (household.py:2105-2106; attention.py, Item.notice). With cap `notices.v2` also: a kid's notices (`for` a kid), answer buttons (`answer: true`) and `pause: true`; see below | yes (TV: HaNotices.java:72-102) |
| `parent_pins_version` | some adult has a Parent PIN | hash of the list below (household.py:2110-2121) | yes, and sent back in the status |
| `parent_pins` | as above, and the TV's `parent_pins_version` differs | `[{person, name, hash, profiles}]`, salted hashes, never a PIN (household.py:2111-2123) | yes (TV: HaParentPins.java:47-73) |
| `bluetooth_proxy` | the TV declared cap `bluetooth_proxy` | `{on, rev, area}`: whether the TV shares its Bluetooth with Home Assistant, the setting's revision, and the TV's Home Assistant area name or null ([Bluetooth sharing](#bluetooth-sharing); bt_proxy.py) | yes (TV: BtProxy.java) |
| `voice_pause` | the TV declared cap `voice_pause` and `hearth.tv_duck` paused it, or ended that pause under 2 minutes ago | `{id, hold, until}` or `{id, hold: false, resume}` ([Pause for voice](#pause-for-voice-voice_pause-home-assistant-side-built); tv_duck.py) | not yet (to build) |
| `client_settings` | the TV paired with a `client` (contract 3) | `{"<scope>/<name>": etag}` ([client-settings.md](client-settings.md); household.py:2128-2129) | no |
| `version` | always | 16 hex characters of the document's hash; the long poll compares it (household.py:2130) | yes (TV: HaStatusReporter.java:630) |
| `contract` | always | `const.CONTRACT`, now 3 (household.py:2131; const.py:11) | **no**, never checked |

**Each person document** (`profiles[<id>]`, HA: household.py:1903-1973; the full meaning is in
[device-api.md](device-api.md) and [time-model.md](time-model.md)): `person`, `groups[]` (`id`, `name`,
`minutes_left`, `apps`, `except`, `closed`, and paused or closed groups), `time`, `locked`, `lock`, `pause`,
`bedtime_lifted`, `next_lock`, `never_held`, `never_paused`, `playing`, `schedule`, `share_app_data` (always false),
`todo`, `request` (the latest ask, asks.py:122-133), `youtube_blocks`, `youtube_band` (a kid's, `younger` or `older`;
never an adult's: [youtube-band.md](youtube-band.md)), `allow_ends` (with `name`), `school_time_off` ([{day, from, text}]), and for a stretch without Home
Assistant `lifts` and `tomorrow`. What a TV makes of each moment is pinned by the shared fixture's `moments`
(`ha_tests/test_client_contract.py` here, `TvStateDocumentFixtureTest` there).

## Pairing and tickets

Endpoints are in HA: api.py; the TV calls them from TV: HaIntegration.java. All take only local addresses (`not_local`
otherwise). The device secret goes in `X-Hearth-Secret`.

| Call | HA | TV |
|---|---|---|
| `POST /api/hearth/pair` `{device_id, kind: "tv", name, model, version, nonce, client}` -> `{pairing_id, code, expires_in, approvers}` | api.py:111-187 | HaIntegration.java:141-163 (from Flutter `startHaPairing`, MainActivity.java:705-718) |
| `GET /api/hearth/pair/<id>` (`X-Hearth-Nonce`) -> `pending`, `denied`, or once `approved` with `device_id, secret, urls, person, role, push, client, contract` | api.py:190-242 | HaIntegration.java:169-193 |
| `POST /api/hearth/device/<id>/ticket` `{kind: "tv"}` or `{kind: "mobile", person}` (a paired TV vouches; single use, 5 min) | api.py:245-279; const.py:33-34 | HaIntegration.java:199-217, used by Household.haRound (Household.java:418-436) |
| `POST /api/hearth/pair/redeem` `{ticket, device_id, kind, name, model, version, client}` -> the approved answer | api.py:282-321 | HaIntegration.java:228-266 (a refusal: not ticketed again for 1 h) |

The TV sends `client` `{id: "com.thesiegs.hearth", version, contract: 3}` with no companions (TV:
HaIntegration.java:592-602; [device-api.md, `client`](device-api.md#client)). Codes, approvers and who may approve:
[device-api.md](device-api.md#pairing-who-is-asked-and-confirming-your-own-phone-additive-within-contract-3).

"Home Assistant once": a paired TV writes household-sync entries `ha_state` (paired or left) and `ha_ticket`, and the
other TVs of the household redeem tickets with no code (TV: HouseholdHa.java; Household.java:377-463). A TV unpaired
on purpose or removed in Home Assistant sets `ha_integration_left` and isn't paired again that way
(HouseholdHa.java:49-63).

**Unpairing.** Home Assistant answers 401 `not_paired` to a device it doesn't know (api.py, every device view). The
TV unpairs itself only after 401s that keep coming for 10 minutes (gaps of at most 5 minutes), because Home Assistant
answers 401 for a moment while it restarts (TV: HaIntegration.java:42-49, 344-358). It then clears its secret, sets
`ha_integration_left` and forgets the YouTube blocks Home Assistant set (HaIntegration.java:268-288, 558-566). 429
and network failures never unpair.

**A removed household.** A removed household answers 410 `removed` until Home Assistant restarts. The TV never
unpairs itself: on a 410, or after 7 days and 200 status answers of only 404 or 503 `not_set_up`, it asks an adult in
its notification Bell whether to stop using Home Assistant. Unpair (with the Parent PIN) unpairs it, not as leaving
on purpose (no `ha_integration_left`), so a household set up again pairs the TV with the others. Keep asks again after
24 hours, and any 2xx status drops the question. Until then the TV stays paired under its offline rules. Kids
profiles never see or answer it (TV: HaUnpairAsk.java).

- Home Assistant: deleting the Hearth integration (`async_remove_entry`, never an unload or a reload) marks it, and
  every route under `/api/hearth/device/<id>/` then answers 410 `{"error": "removed"}` in place of 503 `not_set_up`,
  to any local caller (there is no household left to check a secret against). A long poll held at that moment
  answers 410 too. The mark is kept in memory only: after a restart Home Assistant has no Hearth routes and answers
  its own 404. It goes when a household is set up again, and it never shows while any household entry is still
  there (loading, reloading, failed, switched off): those answer 503 `not_set_up` as before (HA: api.py `removed`,
  `_no_hub`; `ha_tests/test_removed.py`). `POST /api/hearth/pair` answers 404 `not_set_up` with no household (or a removed one), and 503 `not_set_up` while one is there but not loaded.
- TV: a 410 `removed` to a status post puts the question to an adult (TV: HaIntegration.java `saysRemoved`,
  HaUnpairAsk.java); a 410 to the long poll waits as on an error, and the next status post hears it. 404 (Home
  Assistant's own: the integration isn't loaded) and 503 `not_set_up` count toward the 7 days and 200 answers, by
  Hearth's time, and any other answer starts the count again (`saysNoIntegration`, `goneLongEnough`,
  `UNPAIR_AFTER_GONE_MS`, `UNPAIR_AFTER_GONE_ANSWERS`).

## Posts from the TV

### Status

`POST /api/hearth/device/<id>/status` (HA: api.py:345-383; cleaned by status.py:137-177, unknown fields dropped; at
most 64 KB and 20 posts a minute, const.py:41-45). The TV builds it in TV: HaStatusReporter.java:367-481 and sends it
1.5 s after a change (foreground app, media session, screen, lock, profile), every 2 minutes as a heartbeat, after an
ask, after the long poll says changed, and at start (HaStatusReporter.java:44-152, 276-280).

What the TV sends: `screen`, `state`, `app`, `app_package`, `profile`, `profile_id`, `profile_ref`, `kids_profile`,
`profiles` (`{key: {name, ref, kids}}`), `day` (the TV's own date), `seconds_today`, `app_seconds_today`,
`playing_seconds_today`, `usage_today` (per profile: `seconds`, `apps`, `playing`, `profile_name`, `profile_ref`),
`allowed_apps`, `app_categories`, `screen_time_*` (Google TV's own screen-time screen), `media_*`,
`now_playing_available`, `pin_lockouts`, `parent_pins_version`, `checks` (`[{id: "accessibility", ok, label}]`),
`caps`, `client`, `bluetooth_proxy` ([Bluetooth sharing](#bluetooth-sharing)), and `local_rules` until each profile's
are taken. It does not send `utc_offset_minutes`,
`commands_done` or `contract` at the top level.

`seconds_today`, `app_seconds_today` and `usage_today[*].seconds/apps` are time an app was in front with the screen
on. The TV leaves out its own home, Google TV's screens, the screensaver and, from HearthTV d2b143d2, an app whose
media session has been paused or stopped for 2 minutes with no remote key, until it plays, a key is pressed or the app
changes (TV: PausedPlayback.java). Home Assistant takes the counts as sent.

The answer: `{ok, contract, state, day, clock_off?, local_rules_taken?, push?}` (api.py:368-383). The TV reads `state`
and `local_rules_taken` only (TV: HaStatusReporter.java:625-649); `state` replaces its stored copy whole, no merging
(HaAllowance.java:205-209). Counts, Hearth's day and `clock_off`: [device-api.md, Hearth's day](device-api.md#hearths-day-additive-within-contract-3).

`local_rules`: `{profile_id: {all: {weekday, weekend}, groups: [{id, weekday, weekend}]}}` (HA: status.py:204-224).
Home Assistant takes them once per TV and profile as a kid's first budgets, only when the kid has none yet, and says
so in `local_rules_taken` (HA: hub.py:434-435; household.py:3363-3391; limits.py:720-742; api.py:376-378). The TV
stops sending a profile's rules once it is listed (TV: LocalAllowance.java:79-94).

### Asks, PIN events, playing

| Call | HA | TV |
|---|---|---|
| `POST .../ask` `{minutes: 15/30/45/60, group, note?, profile_id}` -> `{ok, request}`; 409 `already_open`, 429 `cooldown`, 404 `no_person`. The answer arrives as the person document's `request` | api.py:594-641 | HaIntegration.java:519-550 (MainActivity.java:683-699; RemoteTv.java:461-466) |
| `POST .../verify_pin` `{pin}` -> `{ok, person, grant, ...}`; one lockout shared with `notice` | api.py:428-513 | HaIntegration.java:399-416; a failure to reach Home Assistant falls back to the kept hashes (HaParentPins.java:127-138); `grant` isn't read |
| `POST .../notice` `{key, action, pin}` or `{key, action, approval: "phone"}` | api.py:516-591 | HaIntegration.java:423-432; HaNotices.java:301-310 |
| `POST .../switch_approval` `{profile_id, phone?}`, `GET`/`DELETE .../switch_approval/<id>` | api.py:644-737 | HaIntegration.java:460-508; PhoneApproval.java:324-383 (404 without an error: falls back to the panel token) |
| `POST .../parent_approval` `{purpose: "pin"\|"join", profile_id?}`, `GET`/`DELETE .../parent_approval/<id>` ([Without an administrator login](#without-an-administrator-login)) | api.py, ParentApprovalView; parent_approval.py | to build: ParentApproval.java (404 without an error: keeps today's websocket) |
| `POST .../events` `{events: [{type: "video_started", profile_id, t, v, title, ch, cid, pa?}]}` (HearthTube's starts in kids profiles) | api.py:386-425 | HaIntegration.java:301-330, after each good status |
| PIN lockouts: status `pin_lockouts` (only goes up) | status.py:53-54 | HaStatusReporter.java |
| Playing: status `state`, `media_*`, `playing_seconds_today` | status.py:22-56; household.py:3394 | HaStatusReporter.java |

The settings (`.../settings/<scope>/<name>`) and `end_grant` endpoints exist for every client
([client-settings.md](client-settings.md)); Hearth TV doesn't call them.

## Capabilities

The TV declares `caps: ["events", "notices", "bluetooth_proxy", "notices.v2"]` (TV: HaStatusReporter.java, CAPS; `notices.v2` since Hearth TV 2bf9bc42, unreleased). Home Assistant
knows `commands.play`, `events`, `push`, `notices`, `bluetooth_proxy`, `notices.v2`, `voice_pause` ([Pause for voice](#pause-for-voice-voice_pause-home-assistant-side-built)) and drops others (HA: const.py:67-71; status.py:179-184). A device that never sent `caps`
gets its kind's defaults, for a TV `commands.play` and `events` (const.py:74-82; hub.py:318-324). The TV leaves out
`commands.play` on purpose: it doesn't run `commands`, so `hearth.play_on_tv` is refused for it instead of expiring.

## Bluetooth sharing

"Share Bluetooth with Home Assistant" (added 2026.11, no contract bump): a TV that declares cap `bluetooth_proxy` can
run an ESPHome Bluetooth proxy (TV: BtProxy.java, HearthBtProxyService.java in its own `:btproxy` process; the
vendored `android/esphome-proxy` modules), so Home Assistant's ESPHome and Bluetooth integrations hear nearby phones
and watches through it for room presence. Off by default, per TV. An adult turns it on on the TV (Settings, Home
Assistant) or with the TV's switch in Home Assistant (HA: switch.py `ShareBluetooth`, adults and automations only).

**One value, by revision, no clocks.** Home Assistant keeps `{on, rev}` per TV (HA: bt_proxy.py, store
`hearth.bt_proxy.<entry>`) and sends it as the state document's `bluetooth_proxy` `{on, rev, area}`. The TV keeps its
own `on`, the `rev` it last took, and `changed` (a change made on the TV that Home Assistant hasn't taken yet), and sends
them in every status as `bluetooth_proxy`:

| Field | What |
|---|---|
| `on`, `rev`, `changed` | the TV's value, the revision it's set against, whether it's the TV's own change not yet taken |
| `state` | what it comes to: `off`, `running`, `needs_permission` (location or Bluetooth scanning not allowed on the TV), `bluetooth_off`, `location_off`, `stopped` (on and allowed, but Android hasn't let the service start yet) |
| `name`, `friendly_name` | while on: the ESPHome node name (chosen once, so a renamed TV stays the same device) and "<TV name> Bluetooth" |
| `mac`, `host`, `port` | while on: the proxy's MAC (ESPHome's unique id, derived from the TV's ANDROID_ID), the TV's IPv4 address, 6053 |
| `key` | while on: the proxy's ESPHome API encryption key (Noise PSK, 32 bytes base64), made once on the TV and kept in its private storage |

Home Assistant changes `rev` up by one for each change of its own. It takes the TV's `on` when it differs and the TV
says `changed` against Home Assistant's current `rev`, or the TV's `rev` is higher than Home Assistant's (its record
started again), and then raises `rev` past both; the TV takes Home Assistant's word when its `rev` is higher than the
TV's, or the same with no change of the TV's own waiting (TV: `BtProxy.fromHomeAssistant`). So the later change wins
on either side.

**The key** never goes into Home Assistant's status store, an entity, a log or diagnostics: hub.update_status hands
the report to bt_proxy and keeps the rest without it. With the TV's proxy running, Hearth adds it to Home Assistant's
ESPHome integration by going through ESPHome's own setup as a person would (`flow.async_init("esphome", source user,
{host, port})`, then the `encryption_key` step with the key); any other step (a name conflict, a wrong key) ends that
flow and is shown, as is an ESPHome entry already there for the MAC or host (left alone) and ESPHome not being
available. A failed try is tried again after 10 minutes. The TV's sensor "Bluetooth sharing" (HA: sensor.py
`BluetoothSharing`) shows `state` with attributes `wanted`, `esphome` (`waiting`, `added`, `exists`, `failed`,
`esphome_unavailable`, `removed`: deleted in ESPHome after Hearth added it, not added again until the switch is turned
off and on) and `esphome_detail`. By hand: an administrator's `hearth.get_tv_bluetooth` answers each TV's
host, port, MAC, name and `noise_psk` for ESPHome's own setup.

## Pushes and pings

- **Long poll** (the only push to a TV): `GET .../wait?version=<v>&timeout=<s>` -> `{changed}`, held at most 55 s
  (HA: api.py:740-780; wait.py:1-31). Pairings, people, watch, notices and commands wake it. The TV holds one while
  paired and its screen is on (timeout 50), posts its status on `changed: true`, asks again at once on `false`,
  retries in 30 s on an error and in 10 min on 404 (TV: HaStatusReporter.java:81-89, 211-263; HaIntegration.java:371-393).
  A reload ends a held wait with `false`; a removed household ends it with 410 `removed`, after which the TV waits
  as on an error and its status raises the question ([Pairing and tickets](#pairing-and-tickets), A removed
  household).
- **ntfy push** (`push` cap) is for phones only; the TV doesn't declare it (HA: push.py).

## Home Assistant -> TV

Home Assistant never calls the TV. Everything reaches it through the state document of a status answer, woken by the
long poll. The one exception is `voice_pause`, which also rides in the long poll's answer
([Pause for voice](#pause-for-voice-voice_pause-home-assistant-side-built)).

The TV's local port 7676 (TV: HaNotificationServer.java:20-34, 128-160: `msg`, `title`, `duration`, `camera`,
`actions`, `for`, `tag`; local network only, no secret) is **not part of this contract**: the integration never calls
it (no reference in `custom_components/hearth`). It is for a household's own `rest_command`s
([Hearth TV's home-assistant.md, Notifications](https://github.com/theSiegs/HearthTV/blob/master/docs/home-assistant.md#notifications)); the integration's way is `notices`. Likewise
the TV's panel token calls (`/api/services`, `/api/states`, `/api/websocket` for `mobile_app_notification_action`,
TV: HaApi.java:139-180; HaEventSession.java) use Home Assistant's own API, not Hearth's.

## Versioning

`contract` goes up only when a field changes meaning or type, becomes required, or goes away; an added field doesn't
change it (HA: const.py:6-11; [home-assistant-integration.md, Contract](../home-assistant-integration.md#contract)).

| | Home Assistant | Hearth TV |
|---|---|---|
| Says its version | `contract` in the approved pair answer, every status answer and every state document | `client.contract: 3` in the pair body and status |
| A newer peer | drops unknown status fields and caps (status.py:137-184) | ignores unknown fields (reads with `opt*`) |
| An older peer | a TV with no `caps` gets its kind's defaults; with no `client`, no client settings | an older Home Assistant without `tomorrow` or `lifts`: falls back to today's base minutes (HaAllowance.java:685-686) |
| Checks the other's number | stores it for display only (status.py:55-56) | **never** checks `contract` |

## Without Home Assistant

The owner's decision (2026-11-10): the TV has its own rules, synced TV-to-TV; once paired, Home Assistant wins outright
and the TV keeps the last rules while Home Assistant is offline; the first pairing imports the TV's rules; without
Home Assistant a kid's minutes are shared across TVs.

The switch is `LocalAllowance.homeAssistantDecides` = paired (TV: LocalAllowance.java:44-48): paired, the TV never uses
its own rules, online or not; unpaired, it does (HaAllowance.forProfile/entryFor, HaAllowance.java:398-416). The last
word is Home Assistant's whole document, kept in preferences until the TV unpairs (HaAllowance.java:183-210; a
removed household: [Pairing and tickets](#pairing-and-tickets)). After 10 minutes with no word the TV counts down
itself (`STALE_AFTER_MS`, `staleCountdown`, HaAllowance.java:446-518).

| | Never paired | Paired, Home Assistant unreachable | Conflict |
|---|---|---|---|
| Budgets and counts | The TV's rules (`LocalRules`: All screen time and groups, weekday/weekend minutes) (TV: LocalRules.java:52-108). Minutes used = this TV's time in front plus the other TVs' household `usage` entries, published every 2 min, kept 3 days (LocalAllowance.java:146-153; Household.java:44, 526-564; HouseholdUsage.java:34-58) | Last document kept. After 10 min the TV counts down its own time in front plus the other TVs' `usage` entries since the word (`withOtherTvs`). Lifts end at `until` + 3 min (`liftsEnded`). A new day uses `tomorrow` on `tomorrow.date`; a later day uses the known day it is like (weekday or weekend: tomorrow's minutes, or `time.base_minutes` and category `limit`), else the fewer (`carriedOver`, `laterDay`). On return the TV posts its cumulative `usage_today`; Home Assistant's count (never down within its day) is the new word | Paired: Home Assistant outright. Never paired: rules newest-wins between TVs, usage summed |
| Bedtime | Local `bedtime` {from, to, days} gives `lock`/`next_lock` `by: "hearth"` (LocalRules.java:94-106) | The TV starts `next_lock` itself 3 min after it's due with no word since (Allowance.java:129-147), ends it at `until` or the schedule's wake time (HaAllowance.java:310-333). Once the named next lock is over, `schedule.bedtime {at, wake}` (else a bedtime next lock with `until`) repeats nightly (`bedtimeAgain`, `withBedtimeAgain`) | Home Assistant |
| School time | none | only as a `next_lock` or `tomorrow.next_lock` Home Assistant named (HaAllowance.java:767-774) | Home Assistant |
| Pauses | none (remote API `hold` refused, RemoteSession.java:368-374) | a `pause` with `until` holds until then; without `until`, until Home Assistant speaks, and not into a new day (`carriedOver` keeps only one whose `until` is still ahead) | Home Assistant |
| Locks and holds | bedtime only; mid-session hold by the a11y service | as kept: `lock` with `until` until then. With no `until`: 24 h, from the last word for a `lock` and from when it was due for a next lock the TV started (`carriedOver`, `OPEN_HOLD_MS`) | Home Assistant |
| Asks and approvals | none: no ask is offered (lib/models/ha_lock_state.dart:178-180); remote API asks UNSUPPORTED (RemoteSession.java:358-361, 468-476) | the ask fails `unreachable`; nothing is queued | Home Assistant (first answer wins) |
| Parent PIN | the household's own `parent_pin` hash, synced newest-wins (Household.java:1400-1454; lib/providers/household_parent_pin.dart) | Home Assistant's hashes, kept sealed, check PINs locally (HaParentPins.java:12-22, 127-138) | Home Assistant's hashes replace the TV's while paired |
| Kid profiles and the kids-profile lock | the TV's own (ProfileLock.java, KidsProfiles.java: no Home Assistant dependency) | unchanged | the TV (Home Assistant only maps profiles to people) |
| Notices | only what a household pushes to port 7676 | the last `notices` stay in the Bell until a new document (Household.java:1808-1871) | Home Assistant |
| Household sync between TVs | everything syncs (profiles, PINs, rules, usage) | still syncs; `rules` aren't used; `usage` is written for each kid Home Assistant limits and read for the other TVs' time since the word (Household.java, HouseholdUsage.java; HaAllowance.java `withOtherTvs`) | per entry kind (newest wins; usage per TV) |

### Gaps

Where the code differs from the decision, or the behaviour is undefined (TV paths as above). The numbers are kept;
2, 4, 5 and 9 are closed (Hearth TV's "Days without Home Assistant" change and its `OfflineGapsTest`; here
`ha_tests/test_removed.py`):

1. **Unpairing falls back to rules that may be stale.** Local rules apply again at once, but they were not edited
   while Home Assistant decided; Home Assistant's last budgets aren't carried back (LocalAllowance.java:44-48;
   Household.java:500-524).
2. **Closed: multi-day outage.** A new day uses `tomorrow` on `tomorrow.date`; a later day uses the known day it is
   like (weekday or weekend), else the fewer; bedtime repeats nightly (the table above).
3. **`tomorrow.daily_minutes` isn't read**; daily time comes only from a `tomorrow.groups` entry `all`
   (HaAllowance.java:688-706 vs HA household.py, `_tomorrow_document`).
4. **Closed: no staleness limit.** A lock with no `until` holds 24 h and a pause with none doesn't reach a new day
   (the table above). The last word itself is kept until the TV unpairs, which an adult can now do when a removed
   household makes the TV ask ([Pairing and tickets](#pairing-and-tickets)).
5. **Closed: minutes weren't shared across TVs while paired and offline.** The other TVs' `usage` entries since the
   word count too (the table above).
6. **The offline tail across midnight is lost**: only today's `usage_today` is ever sent, so yesterday's time counted
   offline never reaches Home Assistant (UsageToday.java:108-115).
7. **First-pairing import is partial.** Bedtime, `notCounted`, apps and category groups aren't taken; a TV group with
   no match in Home Assistant is dropped; nothing is taken when the kid already has budgets (HA: status.py:204-224;
   household.py:3363-3366; limits.py:720-742). The import is per TV and profile, not once per household.
8. **A paired TV's profile missing from the document** (a kid mapped to nobody, or not yet posted) has no limits at all,
   with no local fallback; an ask gets `no_person` (HaAllowance.java:415-438, 808-809; HaIntegration.java:547).
9. **Closed: a removed integration never unpaired.** 410 `removed`, or 7 days and 200 answers of only 404 or 503
   `not_set_up`, makes the TV ask an adult whether to unpair; it never unpairs itself
   ([Pairing and tickets](#pairing-and-tickets)).
10. **Hearth's day.** The TV sends its own `day` and ignores the answer's `day` and `clock_off`; it doesn't send
    `utc_offset_minutes` ([device-api.md](device-api.md#hearths-day-additive-within-contract-3) says a client should
    count from Hearth's day) (TvClock.java:10-22; HaStatusReporter.java:625-649).
11. **`contract` is never checked by the TV**: a contract 4 Home Assistant would be read as 3.
12. **No local asks, pauses or School time** without Home Assistant (RemoteSession.java:358-378, 468-476;
    LocalRules.java:20-33). The decision gives the TV its own rules but says nothing on asks without Home Assistant.
13. **Local bedtime has no heads-up**: BedtimeHeadsUp returns when unpaired (BedtimeHeadsUp.java:37), though
    LocalAllowance.java:21-24 says it works the same.
14. **Parent PIN after unpairing** stays Home Assistant's last hashes, not the household's, until an adult sets a new
    one (HaParentPins.java:19-21, 112-131).
15. **Left-over Home Assistant state after unpairing**: integration notices in the Bell aren't cleared (they're only
    processed when a document arrives), and `people`, `profiles` and `adult_phones` stay in preferences
    (HaStatusReporter.java:640; Household.java:1814-1871; PhoneApproval.java:165-167).
16. **The old per-TV YouTube limit** (`Allowance.dailyMinutes`) still applies without Home Assistant beside the local
    rules, stricter wins (Allowance.java:66-75, 89-102): two rule sources where the decision has one.
17. **`commands` (`hearth.play_on_tv`) isn't supported** by the TV; the cap is left out so the service refuses it
    (HaStatusReporter.java:56-59).
18. **A second channel outside the contract**: port 7676 and the panel-token calls (phone approval, Parent approval,
    notification buttons) reach Home Assistant without the pairing secret (HaNotificationServer.java;
    PhoneApproval.java:213-216; ParentApproval.java:200-239).

## Notices v2 (`notices.v2`, built on both sides)

Built on the TV side in Hearth TV 2bf9bc42 (HaNotices, HaIntegration.answerNotice, ProfilePlayback; a kids profile shows only answer buttons and pauses through that profile's agent). A TV that declares cap `notices.v2` (hearth.notify v2, [home-assistant-integration.md, Pop-ups](../home-assistant-integration.md#data-out)):

- **Kids' notices.** Its `notices` include ones `for` a kid's person; it shows each in that kid's profile, as it shows
  an adult's in theirs.
- **Answer buttons.** An action with `answer: true` needs no PIN or phone approval. A press posts
  `POST /api/hearth/device/<id>/notice {"key", "action": <its id as a number>, "answer": true}` -> `{"ok": true,
  "done": true}`; 404 `gone` when it's no longer shown, 400 `bad_request` for a button that isn't an answer or a TV
  without the cap. Home Assistant names the TV's current profile's person as who answered. The first answer takes the
  notice off (it leaves the next document).
- **Pause.** A notice with `pause: true` pauses what's playing when the TV shows it in that kid's profile, once.
- Without the cap, nothing changes: a TV gets adults' notices only, without answer buttons or `pause`.

## Without an administrator login

Built in Home Assistant (T-2026-12-21-186); the TV side is to build. Additive within contract 3. A TV signed in to Home
Assistant as a user who isn't an administrator can't subscribe to `mobile_app_notification_action` or
`hearth_kid_controls_changed`. Instead:

- **A parent's OK** (the Parent PIN dialog's phone approval, a TV joining the household): `POST .../parent_approval`
  `{purpose: "pin" | "join", profile_id?}` -> `{ok, request: {id, status}, phones, expires: 120}`, then `GET
  .../parent_approval/<id>?timeout=<=55` and `DELETE`, statuses `pending`, `allowed`, `denied`, `expired`,
  `withdrawn`, errors as `switch_approval` (`not_paired`, `too_often`, `no_phone`, `not_sent`, `bad_request`,
  `gone`). Home Assistant asks every adult whose phones get requests, on their own phones, in its own words, and
  counts only an adult's answer. A TV whose Home Assistant answers 404 without an error (no such route: an older
  Hearth) keeps today's websocket way. Details: [home-assistant-integration.md](../home-assistant-integration.md).
- **Kid-controls changes**: follow `sensor.hearth_kid_controls_version` (fixed entity id) with `subscribe_entities`.
  Any change of its state means ask `hearth.kid_may_control` again ([kid-controls.md](kid-controls.md)).

Phone approval of a switch already works without one (`switch_approval`, above); the websocket is only an unpaired
TV's fallback.

## Pause for voice (`voice_pause`, Home Assistant side built)

Built in Home Assistant only (Hearth 2026-12-13, `tv_duck.py`, `ha_tests/test_tv_duck.py`); the TV side is still to
build. Additive within contract 3: a TV without the cap is muted through its media player, as before.

`hearth.tv_duck` (Mantel, while a voice assistant listens) pauses a TV instead of muting it when it can. `how`:
`auto` (the default) pauses when it can and mutes when it can't; `pause` or `mute` do only that. The answer says what
it did per TV (`how: {tv: "pause" | "mute"}`).

**When Home Assistant asks for a pause.** The TV declared cap `voice_pause`, its last status says `state: "playing"`
with the screen on, and it didn't say `media_can_pause: false`. Otherwise `auto` mutes (when the media player can)
and `pause` skips the TV with `why`: `no_voice_pause`, `not_playing` or `cannot_pause`.

**What the TV is sent.** `voice_pause` in its state document and in a changed long poll answer
(`{"changed": true, "voice_pause": {...}}`). A pause wakes the TV's held wait at once, without the usual one-second
debounce.

| `voice_pause` | Meaning |
| --- | --- |
| `{id, hold: true, until}` | Pause now, if playing. `id`: 16 hex characters, new for each duck. `until`: epoch milliseconds; a second duck moves it later (same `id`). |
| `{id, hold: false, resume: true}` | The duck ended: play again what this `id` paused. Kept for 2 minutes, then gone. |
| `{id, hold: false, resume: false}` | The duck ended, but someone asked for a pause or stop meanwhile (`media_player.media_pause` or `media_stop` on the TV's player): leave it paused. |
| absent | Nothing held. A TV that paused for an `id` and no longer sees it resumes as for `resume: true`. |

**What the TV does (to build).**

1. On `hold: true` with an `id` it hasn't acted on: if the front app's media session is playing and takes a pause,
   pause it (through the profile's agent in a kids profile, as a notice's `pause`) and remember the `id`, the app and
   the session. Act on the long poll's copy at once; don't wait for the status round trip.
2. Say what it did in its next status, `voice_pause: {id, result}`, and post that status at once. `result`: `paused`,
   `not_playing`, `cannot_pause` (no media session, live TV, a session without pause), `resumed`, `left_paused` or
   `failed`. Home Assistant mutes a TV that answered `not_playing`, `cannot_pause` or `failed` instead, for the rest of
   the duck, and takes `voice_pause` out of its document.
3. Play it again on `hold: false, resume: true`, on the `id` leaving the document, or by itself at `until` (Home
   Assistant gone quiet), but only when all of these hold: the TV paused it for this `id`, the same app is in front,
   its session is still paused, and no remote key was pressed since. Otherwise leave it (`left_paused`). Never hold a
   pause more than 60 seconds past the last `until` it saw.
4. Status: send `media_can_pause` (bool: the front app's session takes a pause; false for live TV) with the other
   `media_*` fields, so Home Assistant mutes such a TV at once instead of asking for a pause first.
5. Declare `voice_pause` in `caps` once 1 to 4 are built.

**Without Home Assistant** the TV pauses nothing for voice; with Home Assistant gone during a duck it resumes by
itself at `until` (rule 3). A TV whose long poll isn't held (screen off) isn't playing, so it isn't sent a pause.

**Mute, the gap closed.** A mute duck now leaves the TV muted when someone else asked to mute it during the duck
(`media_player.volume_mute` with `is_volume_muted: true` naming its player, by entity, device, area, floor or label;
Hearth's own calls don't count). A mute by the TV's own remote can't be seen and is still undone.
