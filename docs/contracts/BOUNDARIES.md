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
| Device HTTP API on HA's port: `/api/hearth/pair`, `/pair/<id>`, `/pair/redeem`, `/device/<id>/{ticket,status,ask,verify_pin,notice,switch_approval,events,wait,settings/...}`, `X-Hearth-Secret`, local only | contract 3 | [device-api.md](device-api.md) |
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
| Kids' controls rule: `hearth.kid_may_control` (any user, response only), event `hearth_kid_controls_changed`, labels `kid_blocked` and `voice_everyday` (read, never written; `voice_everyday` passes `kid_blocked` for voice_may's unknown speakers only). Access Tiers, Mantel's panels and Hearth TV enforce it | 1 | [kid-controls.md](kid-controls.md) |
| WebSocket commands `hearth/...`: the stable ones other projects call, and the page-only ones | | [websocket.md](websocket.md) |
| Labels on Hearth's chore lists: `list_chores`, `owner_<kid>`, and `list_owner_<kid>` (deprecated, written while readers move) | lists/1 → lists/2 | [list-labels.md](list-labels.md) |
| Owner labels `owner_<person>` (the house standard, `shepherd/standards/owner-labels.md`): once on each person's "Hearth: <person>" device, always on each kid's chore list. Never on anything Hearth didn't make, never taken off | | [owner-labels.md](owner-labels.md) |
| Services (66, each described in `services.yaml`) and events (all listed in the integration doc) | | [home-assistant-integration.md](../home-assistant-integration.md), `custom_components/hearth/services.yaml` |

Anything not listed on a contract page may change without notice.

## Consumes

| From | What | Owner |
| --- | --- | --- |
| HAFamilyLink (`familylink`) | kids' Android devices, apps, limits, pauses, bedtime | Family Link integration |
| HAFamilySafety | Xbox and Windows screen time | Family Safety integration |
| Nintendo parental controls | Switch play time and limits | Nintendo integration |
| Mantel | `options["panel_logins"]` (the panels' own logins, which never count as a person) | Mantel |
| Whereabouts | who is at a panel, as `actor_source: whereabouts` with a confidence, passed in by the caller of `hearth.may_act_as`: evidence only (assurance level 2), used to refuse a sure kid on low-stakes actions, never as an adult check | Whereabouts |
| Whereabouts | for `hearth.voice_may`, `unrecognised` and `could_be` from `who_spoke`, passed in by Mantel: Hearth looks up roles only (no adult among `could_be` = likely kid, an adult = unknown speaker; owner, 2026-12-18, T-170, changing Whereabouts' "strictest role among `could_be`"). Its turn `level` is not used while Whereabouts keeps it in shadow | Whereabouts |
| Docket | its service names, classed by their words for `hearth.voice_may` (`voice_may.py`, Docket's names aren't final); the `lists/1` label layout | Docket |
| Glint | package names `com.thesiegs.glint` and `com.thesiegs.glint.phone`: kept Always allowed for every kid by default (`always_allowed.py`), never paused until Glint's phones have re-paired with contract 3 (`enforce.py` `TRANSITION_CLIENTS`), and the Glint agent's client (`glint_agent.py`) | Glint |
| Home Assistant core | `mobile_app`, zones, `person`, labels, the to-do platform, AI Task | Home Assistant |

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
