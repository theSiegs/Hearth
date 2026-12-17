<h1 align="center">Hearth</h1>

<p align="center">
  Family screen time for Home Assistant: one set of rules for the kids' TVs, phones, tablets, Xbox, PC and Switch.
</p>

Hearth is a Home Assistant integration (domain `hearth`) for parents who run Home Assistant. It keeps each kid's
daily time, schedule, bedtime and pauses in one place, counts their screen time from every device once, and enforces
the rules through the parental controls the devices already have.

Hearth is the family rules. The Google TV home screen, and Hearth's agent on each TV, is
[Hearth TV](https://github.com/theSiegs/HearthTV), in its own repository.

> [!WARNING]
> **Status: early development, in active use.** Built for and tested in one household. Expect rough edges and
> breaking changes between versions.

## Features

- **People, not devices.** Home Assistant's `person` entities are the household; Hearth marks each as an adult or a
  kid. Time, budgets and approvals belong to the person, whichever device the minutes came from.
- **One daily time per kid**, with groups (Games, Video and so on) that can have their own limits, a weekly
  schedule, school days and School time, and bedtime. Minutes from several sources are counted once, including two
  kids playing together.
- **Exceptions:** bonus time, a raised limit for today, Unlimited until a time, a family or per-kid pause, School time
  off, and devices kept open past bedtime.
- **Asks and approvals:** a kid asks for more time on a TV or phone; the adults answer from their phones or Hearth's
  page. Parent PINs per adult, with lockouts.
- **Apps:** blocked apps, always-allowed apps, per-app daily limits, website block lists, and app categories looked
  up from the app stores (optionally helped by Home Assistant's AI Task). Changes a parent makes outside Hearth (in
  Family Link, Family Safety or the Nintendo app) are noticed and offered back to the adults.
- **Enforcement** through:
  - Google Family Link (Android phones, tablets and Google TV kids profiles),
  - Microsoft Family Safety (Xbox and Windows; a PC can be held only for games),
  - Nintendo Switch parental controls,
  - Hearth TVs, which pair with Hearth and get each kid's time, locks and notices directly.
  Bedtimes are kept in step across Family Link and Family Safety.
- **Chores:** a to-do list per kid whose check-offs can pay out bonus time.
- **YouTube on the TV:** a weekly digest of what each kid watched in HearthTube (blueprint below), video, channel and
  word blocks, and a per-kid YouTube band ("younger" or "older") that HearthTube uses for filtering.
- **Hearth's page** in the Home Assistant sidebar for every adult: Today (time left, what's playing, extra time), the
  schedule, budgets, devices, pairing and setup. Administrators also get the household wiring settings.
- **Notices:** `hearth.notify` sends messages, with answer buttons, to the adults' phones and to Hearth TVs, adults'
  and kids' profiles.
- **Voice and assistants:** an LLM API for Assist and Home Assistant's MCP server (adults act, a voice satellite asks
  an adult first), and `hearth.kid_may_control` / `hearth.voice_may`, which say which entities and actions a kid may
  control.
- **TVs in Home Assistant:** each paired TV is a device with its state, app, media, profile and screen time; a TV can be
  muted while a voice assistant listens (paused, once Hearth TV supports it), and a TV can share its Bluetooth with Home Assistant as an ESPHome proxy.

The full design and the list of services and events: [docs/home-assistant-integration.md](docs/home-assistant-integration.md).

## Requirements

- Home Assistant **2026.9.0** or newer.
- [HACS](https://hacs.xyz), to install and update it.
- For each kind of device you want to enforce on, its parental control integration:
  - Family Link: [HAFamilyLink](https://github.com/noiwid/HAFamilyLink). Hearth is developed against
    [a fork](https://github.com/theSiegs/HAFamilyLink) (branch `ha/combined`); some features may need it.
  - Family Safety: [HAFamilySafety](https://github.com/noiwid/HAFamilySafety).
  - Nintendo Switch: Home Assistant's built-in
    [Nintendo Switch parental controls](https://www.home-assistant.io/integrations/nintendo_parental_controls).
- Optional: [Hearth TV](https://github.com/theSiegs/HearthTV) on Google TV, and the Home Assistant companion app on
  the adults' phones (for asks and approvals).

Hearth never signs in to Google, Microsoft or Nintendo itself; it reads and calls those integrations.

## Install and updates

1. In HACS, add this repository as a custom repository (type Integration) and install **Hearth**.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Hearth**, then open **Hearth** in the sidebar for the guided
   setup (who's a kid, Parent PINs, sources, limits, bedtime, pairing TVs).

Updates arrive through HACS from this repository's releases. Versions are CalVer (`2026.12.17`) and only go up; see
[CHANGELOG.md](CHANGELOG.md).

## What's in this repository

- `custom_components/hearth`: the integration.
- `blueprints/automation/hearth/weekly_watch_digest.yaml`: a weekly summary of what each kid watched in HearthTube.
- `ha_tests`: tests (`pytest-homeassistant-custom-component`); `tool`: the script that builds the starter list of app
  categories.
- `docs`: design and contracts ([index](docs/README.md)). Other projects should use only what
  [docs/contracts/BOUNDARIES.md](docs/contracts/BOUNDARIES.md) lists.
- `pin-entry`: copies of Hearth TV's streaming PIN-entry files that older Hearth TV builds still read. They now live
  in [HearthTV](https://github.com/theSiegs/HearthTV/tree/master/pin-entry); these copies go once no TV runs an older
  build.

## Hearth and Hearth TV

The two release separately. The contract between them (pairing, the state document, what the TV posts, and what the
TV does without Home Assistant) is [docs/contracts/hearth-tv.md](docs/contracts/hearth-tv.md). A change to it needs
the page and the contract tests in both repositories changed together: `ha_tests/test_client_contract.py` and
`ha_tests/test_hearth_tv_contract.py` here, HearthTV's `TvStateDocumentFixtureTest` and `TvStateDocumentContractTest`,
with `ha_tests/contract_fixtures/tv_state_document.json` kept identical to HearthTV's copy
(`android/app/src/test/resources/contract_fixtures/tv_state_document.json`).

## Releasing

1. Raise `version` in `custom_components/hearth/manifest.json` and add a matching section to
   [CHANGELOG.md](CHANGELOG.md).
2. Run `ha_tests` and read the result.
3. Commit, tag `v<version>` (annotated), push the branch and the tag. `.github/workflows/release.yml` checks the tag
   against the manifest and publishes the release HACS offers.

## License and credits

Hearth is free software under the [GNU General Public License v3.0](LICENSE).

It works alongside these projects, whose code it does not include: noiwid's
[HAFamilyLink](https://github.com/noiwid/HAFamilyLink) and [HAFamilySafety](https://github.com/noiwid/HAFamilySafety)
(Hearth's page follows their time format and dashboards), and Home Assistant's Nintendo Switch parental controls.
App categories come from public store listings (Google Play, the Microsoft Store, Steam).

Hearth is developed with AI assistance.
