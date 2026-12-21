# Hearth's boundaries

Hearth is the Home Assistant integration (domain `hearth`, `custom_components/hearth`, version 2026.12.17) that keeps
the household's people, roles and kids' screen time, and serves paired devices (Hearth TV, Glint). This page is the
one-page summary of what it owns, what it offers others, what it reads from others and what it must not do. Each
interface has its own page; where this page and a detail page differ, the detail page wins, and the code is the last
word. The household-wide index is kept by the planning agent; this page is Hearth's own entry in it.

## Owns

- Household roles: who is an adult and who is a kid. Hearth is the only writer
  ([person-roles.md](person-roles.md)).
- Parent PINs, their lockouts and step-up tokens ([mantel.md](mantel.md)).
- Kids' screen time: budgets, groups, the schedule, bedtime, pauses, Unlimited, extensions, asks and approvals
  ([time-model.md](time-model.md), [home-assistant-integration.md](../home-assistant-integration.md)).
- Device pairing and the device API ([device-api.md](device-api.md)); the Hearth TV contract as the server
  ([hearth-tv.md](hearth-tv.md)).
- Chores: each kid's chore list, tasks and rewards (`todo.py`, `todos.py`), and the `list_*` labels on those lists
  ([list-labels.md](list-labels.md)). A list whose check-off pays out is Hearth's; every other list is Docket's.
- Client settings documents for paired apps ([client-settings.md](client-settings.md)).
- The kids' controls rule: which Home Assistant entities a kid may act on, for every screen
  ([kid-controls.md](kid-controls.md)).

## Exposes

| Interface | Version | Page |
| --- | --- | --- |
| Device HTTP API on HA's port: `/api/hearth/pair`, `/pair/<id>`, `/pair/redeem`, `/device/<id>/{ticket,status,ask,verify_pin,notice,switch_approval,parent_approval,events,wait,settings/...}`, `X-Hearth-Secret`, local only | contract 3 | [device-api.md](device-api.md) |
| Hearth TV state document and calls | contract 3 | [hearth-tv.md](hearth-tv.md) |
| Roles: labels `adult` / `kid` on `person.*` | | [person-roles.md](person-roles.md) |
| Per-kid entities `sensor.hearth_<kid>_{place,mode,bedtime,playing,school_today}`, `binary_sensor.hearth_<kid>_locked`: find them by their `person` attribute, never build the id | | [people-entities.md](people-entities.md) |
| TV entities `sensor.<tv>_profile`, `binary_sensor.<tv>_kids_profile` | | [tv-entities.md](tv-entities.md) |
| `sensor.<device>_last_interaction`; event `hearth_tv_profile_changed` | | [device-presence.md](device-presence.md) |
| For Mantel: signal `hearth_check_parent_pin`, `hearth.may_act_as`, `hearth.kids_time`, events `hearth_act_as_decision`, `hearth_kids_time_changed` (the old option `panels_by_mantel` is ignored: Hearth serves no panel) | | [mantel.md](mantel.md) |
| For Mantel: `hearth.tv_duck` / `hearth.tv_duck_end` (administrators and calls with no user): pause a TV while a voice assistant listens, or mute it when it can't pause (`how`: auto, pause, mute); TV cap `voice_pause` | | [hearth-tv.md, Pause for voice](hearth-tv.md#pause-for-voice-voice_pause-home-assistant-side-built) |
| `hearth.voice_may`, event `hearth_voice_decision` (log only, except the kids' controls refusals, `enforced: true`: [kid-controls.md](kid-controls.md#voice-inside-hearthvoice_may)) | phase A | [home-assistant-integration.md, Voice may](../home-assistant-integration.md#voice-may) |
| Assurance levels: the action → level table (0 none, 1 hint, 2 recognised, 3 proven). Approved (owner, 2026-12-11), log only until enforcement is turned on | 1 | [assurance-levels.md](assurance-levels.md) |
| `hearth.notify` (v2: tag, answer buttons, kids' TV profiles, a parent's pause; v1 calls unchanged), `hearth.notify_clear`, events `hearth_notice` (v1) and `hearth_notify_answered`; TV cap `notices.v2` | notify v2 | [home-assistant-integration.md, Pop-ups](../home-assistant-integration.md#data-out), [notice-event.md](notice-event.md), [hearth-tv.md](hearth-tv.md#notices-v2-noticesv2-built-on-both-sides) |
| Client settings | `hearth.client-settings/1` | [client-settings.md](client-settings.md) |
| A kid's YouTube band (`youtube_band` in the person document, set on Hearth's page) and `hearth.watch_digest`'s `new_channels`. HearthTube reads the band through Hearth TV and Glint | 1 | [youtube-band.md](youtube-band.md) |
| Kids' controls rule: `hearth.kid_may_control` (any user, response only), event `hearth_kid_controls_changed` (and its version as `sensor.hearth_kid_controls_version`, fixed id, for users who aren't administrators), labels `kid_blocked`, `voice_everyday` and `kid_script` (read, never written; `voice_everyday` passes `kid_blocked` for voice_may's unknown speakers only; `kid_script` on a script signs it off for kids, and Access Tiers uses it as its script allow list); `field_entities` on an allowed script. Access Tiers, Mantel's panels and Hearth TV enforce it | 1 | [kid-controls.md](kid-controls.md) |
| Service words ([glossary](../glossary.md)): `person`/`people` and `group`/`category` taken for each other, `device` on `add_time`, `ids` (a list) next to every answer's `id`; older names (`add_bonus`, `remove_bonus`) log once and keep working | | [glossary.md](../glossary.md) |
| The "may I" core: `voice_may`, `may_act_as` and `kid_may_control` answer `{allowed, reason, step_up, level, level_needed, ready, contract}` besides their own fields, with aliases (`actor`/`actor_source` in voice_may, `entity_ids` in kid_may_control); `hearth.assurance_table` (administrators or no user, response only) | may/1 | [may.md](may.md) |
| WebSocket commands `hearth/...`: the stable ones other projects call, and the page-only ones | | [websocket.md](websocket.md) |
| Labels on Hearth's chore lists: `list_chores`, `owner_<kid>`, and `list_owner_<kid>` (deprecated, written while readers move) | lists/1 → lists/2 | [list-labels.md](list-labels.md) |
| Owner labels `owner_<person>` (the house standard, `shepherd/standards/owner-labels.md`): once on each person's "Hearth: <person>" device, always on each kid's chore list. Never on anything Hearth didn't make, never taken off | | [owner-labels.md](owner-labels.md) |
| Services (67, each described in `services.yaml`) and events (all listed in the integration doc) | | [home-assistant-integration.md](../home-assistant-integration.md), `custom_components/hearth/services.yaml` |

Anything not listed on a contract page may change without notice.

## Consumes

What Hearth does when each provider is **not installed** (not set up, its services or entities don't exist) and when it
is **unavailable** (entities `unavailable` or `unknown`, still loading, a call raising or timing out), per
`shepherd/standards/integration-availability.md`. Permission checks fail closed; everything else steps down quietly
and comes back by itself on the minute's recompute or its retry. Every outside call goes through
`activity.call_service`, which records it and passes its error on to the caller. The tests are in
`ha_tests/test_availability.py` and the files it names. **Known gaps** are cases that don't meet the standard yet; each
comes off this page when it is fixed.

| From | What | Owner | Not installed | Unavailable |
| --- | --- | --- | --- | --- |
| HAFamilyLink (`familylink`) | kids' Android devices, apps, limits, pauses, bedtime, extra time | Family Link integration | Holds are retried every 30 s; features that need it (always allowed, app limits, bedtime sync, backstop) plan nothing. Still missing 10 minutes after Home Assistant started, a repair issue says so (no sound, no phone); it is still retried every 30 s and the issue clears itself once a call goes through. | Readings that can't be read plan nothing and are never taken for a parent's change; failed calls warn and back off from 5 min to 1 h. Extra time that fails or finds no service is tried again each minute until it ends (never twice on top). |
| Microsoft Family Safety (`microsoft_family_safety`) | Xbox and Windows screen time, requests, sites, extra time | Family Safety integration | Every capability reads false (`fs_capabilities.py`); holds retried as above; answering a Family Safety ask says it isn't there. | Unavailable readings resolve no request and infer no grant; failed calls warn and back off. Any error, a plain one too, is caught per part of the minute's tick: the put-back is tried again later and the other parts still run. Extra time is tried again as above. |
| Nintendo parental controls (`nintendo_parental_controls`) | Switch play time, limits, extra time | Nintendo integration | The Switch hold is retried; the page's Nintendo actions answer `not_supported`; reads are skipped. | A hold is retried; an unknown play reading never lets a hold go. Letting go while the Switch's limit (or its Suspend switch) is unavailable waits, still held, and is put back once it's there: Home Assistant skips an unavailable entity without an error. When the Switch can't be asked, `hearth_allow` refuses anything that could be a Switch game (fails closed). |
| Mantel | `options["panel_logins"]` (the panels' own logins, which never count as a person); the `hearth_check_parent_pin` signal | Mantel | Its options are read from the config entry even when Mantel isn't loaded; every panel login and panel name Hearth has seen stays left out of the adult offer (remembered, also across restarts). Hearth's old panel store is kept, with a warning, while a panel isn't Mantel's. | The PIN check answers `unavailable` or `bad_request`, never an exception, and never logs the PIN; with Hearth not loaded, Mantel's own timeout says unavailable (fails closed). |
| Whereabouts | who is at a panel, as `actor_source: whereabouts` with a confidence, passed in by the caller of `hearth.may_act_as`: evidence only (assurance level 2), used to refuse a sure kid on low-stakes actions, never as an adult check | Whereabouts | A panel needs a Parent PIN token whatever Whereabouts says; low-stakes actions take a best guess. | The same. |
| Whereabouts | for `hearth.voice_may`, `unrecognised` and `could_be` from `who_spoke`, passed in by Mantel: Hearth looks up roles only (no adult among `could_be` = likely kid, an adult = unknown speaker; owner, 2026-12-18, T-170, changing Whereabouts' "strictest role among `could_be`"). Its turn `level` and `level_person` (as `voice_level`, `voice_level_person`): `sure` for the person the voice id named, an adult, puts the voice at the floor below high risk (owner, 2026-12-20, T-175); nothing else uses it. The `whereabouts_assurance` event for `assure_id` | Whereabouts | No `unrecognised` / `could_be`: the household's strictest role (kid rules; fails closed). No assurance event: `assure_id` never raises the level, so screen-time asks go to a phone. | The same. A passed `assure_id` counts only for the request's own person and the action's purpose (`kids_limits` for screen time, `purchases` for a purchase; owner, 2026-12-20, T-177), as the event names them; Whereabouts passes only on two agreeing biometrics ([assurance-levels.md](assurance-levels.md#fused-assurance-owner-2026-12-20-t-177)). |
| Docket | its service names, classed by their words for `hearth.voice_may` (`voice_may.py`, Docket's names aren't final); the `lists/1` label layout | Docket | Nothing is called; a name Hearth doesn't know is medium risk. | Does not apply. |
| Glint | package names `com.thesiegs.glint` and `com.thesiegs.glint.phone`: kept Always allowed for every kid by default (`always_allowed.py`), never paused until Glint's phones have re-paired with contract 3 (`enforce.py` `TRANSITION_CLIENTS`), and the Glint agent's client (`glint_agent.py`) | Glint | Nothing is written while it isn't installed; the agent's doorbell does nothing and the request waits for Glint's own poll. | A failed write is Hearth's and is tried again with a doubling wait; the adults are told after several tries. |
| Home Assistant `xbox` and TV media players | whether a TV is on and where a console is (`play_area.py`), turning an Xbox off when its TV is off (`xbox_off.py`), pausing or muting TVs (`tv_duck.py`) | Home Assistant | No room and no TV reading: counting is as before and nothing is turned off. | Unknown or unavailable says nothing: nothing is turned off and the wait starts again; a failed turn-off is tried again. |
| ESPHome | TVs as Bluetooth proxies (`bt_proxy.py`) | Home Assistant | The TV's Bluetooth sensor says `esphome_unavailable`. | `failed` with a reason, tried again 10 min later on the TV's next status. |
| Calendars and a school-day entity | school days (`schooldays.py`) | Home Assistant | The weekday rule decides. | An unreadable calendar leaves it to the rule and is asked again on the next refresh. A school-day entity reading `unavailable` or `unknown` is no answer: the calendar, then the rule, decides. |
| Companion app (`mobile_app`, `notify.mobile_app_*`) | adults' phones for notices, approvals, attention (`phones.py`, `attention.py`, `notify_service.py`) | Home Assistant | A phone without its notify service is skipped and shows as not there on Hearth's page; `hearth.notify` with nobody to tell says so. | The same, checked at each send. A phone gone between the look and the send is a log line, never a raw error; the other phones still get it. |
| Home Assistant core | `person`, zones, labels, the to-do platform, AI Task | Home Assistant | No `kid_blocked` label: the kids' controls answer `not_ready` and refuse everything (fails closed). No AI Task: categories aren't looked up. | An unknown person or zone reading never changes a place; a failed AI Task is asked again a day later. An old chore list that can't be read yet (no state while registered, unavailable or unknown) is tried again every 10 minutes; only one that's gone is passed over. |

## Must not touch

- Messages: Hearth never routes, stores or reads messages; it only offers `hearth.notify` and `hearth_notice`.
- A TV's local port 7676 is Hearth TV's (its pop-up server, outside the contract: [hearth-tv.md](hearth-tv.md)). Hearth
  never calls it; Hearth reaches TVs only through the device API, and other projects send notices with `hearth.notify`.
- No imports of other integrations' code and no reading their `hass.data`; others don't import Hearth's either.
- Glint Panels: Mantel serves, pairs and configures them and owns their contract (`glint.panel-config`). Hearth
  serves no panel; it gives Mantel only what [mantel.md](mantel.md) lists.
- Live Home Assistant changes (installs, reloads, restarts) belong to the Home Assistant operator.
- Parts listed in [hardened-components.md](../hardened-components.md) are edited in place with their tests, never
  rewritten.

## Versions

| What | Version |
| --- | --- |
| Integration | 2026.12.17 (`manifest.json`) |
| **Minimum Home Assistant** | **2026.9.0**: the version the tests run on (`pytest-homeassistant-custom-component` 0.13.363). Also in `hacs.json`. |
| Device API | contract 3 |
| Panel config | none: Mantel's (`glint.panel-config`, Mantel's docs/contracts/panel-config.md) |
| Client settings | `hearth.client-settings/1` |
| Notice event | `hearth_notice` v1 |
| Voice may | phase A (log only) |
