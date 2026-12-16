# Testing Hearth

Hearth is tested in two layers:

1. **Unit and contract tests** (`ha_tests/`, `testing/tests/`). These run with pytest and need no network. `ha_tests/`
   tests Hearth itself inside pytest-homeassistant-custom-component. `testing/tests/` tests the harness's own fakes.
2. **Lab scenarios** (`testing/scenarios/`). These run against a real Home Assistant in the shared overnight lab
   (`HomeAssistant/lab`, the HA operator's). There, Hearth runs next to **stub** parental-control integrations
   backed by a **fake household**, and fake Hearth TVs talk to it over the device API.

The lab never reaches the live Home Assistant, real devices or real accounts. Everything in it is made up: the
adult is Alex, and the kids are Sam and Robin.

## Layout

```
testing/
  harness.yaml            the lab's description of Hearth (schema 1: HomeAssistant/lab/README.md)
  unit.py                 layer 1 for the lab: ha_tests, then testing/tests
  lab_client.py           REST + WebSocket client of the lab's Home Assistant
  fakes/
    household/            the fake household behind the stubs (port 18100)
      data.py             the seeded household
      familylink.py       Family Link's model, with Google's quirks
      family_safety.py    Family Safety's model (Xbox, Windows)
      nintendo.py         the Switch's model
      server.py           HTTP: /<domain>/snapshot, /<domain>/call/<service>, /control/...
    control.py            scripted failures shared by the fakes (/control/fail)
    ntfy.py               a fake ntfy server for push.py's "changed" pings (port 18101)
    hearth_tv.py          a fake Hearth TV (a client of the lab's HA)
  stubs/
    familylink/                   the stub integrations, under the real domains. Hearth's harness owns
    microsoft_family_safety/      these three in the lab; the real integrations are never installed there
    nintendo_parental_controls/
  lab/package.yaml        the lab's people (person.lab_hearth_alex, _sam, _robin)
  scenarios/              *.yaml scenarios, common/ shared steps, __main__.py the runner
  tests/                  tests of the fakes (plain pytest, no Home Assistant)
```

## The household fake

`python -m testing.fakes.household --port 18100 --seed N` holds one household for the three stubs. The same seed
always gives the same household (`data.household(seed)`):

- **Sam** has a phone, a tablet and a Google TV in Family Link. The TV takes no daily limit and has no lock.
- **Robin** has a phone and a newly supervised tablet. Google lists no time data for the tablet yet, so it never
  takes a daily limit.
- Family Safety and the Switch are covered in their model files.

A stub reads `GET /<domain>/snapshot?tz=<zone>`, which is what the real integration would compute from the
service's answers. It sends a service call as `POST /<domain>/call/<service>`. A refusal comes back as HTTP 400
`{"error", "kind"}`, and the kind sets which exception the stub raises: `validation` (ServiceValidationError),
`ha` (HomeAssistantError) or `raw` (a plain exception, as the real clients let some out).

Scenarios and tests drive the fake through these endpoints:

| Endpoint | Does |
|---|---|
| `POST /control/reset {seed, tz}` | Starts a fresh household. The runner does this before each scenario. |
| `POST /control/fail {scope, mode, count}` | Scripted failures. Scopes: `<domain>`, `<domain>.read`, `<domain>.write` or `*`. Modes: `timeout`, `401`, `429`, `500`, `outage` and `none` (clears it). `count` counts the failures down. |
| `POST /control/knob {domain, name, value}` | Turns a quirk on or off (the model's `knobs`). |
| `POST /control/<domain>/<action> {...}` | Acts as the parent in the app or as the device, e.g. Family Link `usage`, `app_setting`, `bonus`, `unlock`, `lock`, `weekly_limit`, `school_switch`, `school_slot`, `device`, `listed`. |
| `GET /control/state` | Shows the raw household. |
| `GET /health` | The lab's readiness check. |

### Family Link quirks the fake keeps

Hearth works around each of these, so the fake reproduces them:

- **One setting per kid and app.** A pause (a 1-minute limit), a limit, a block, Always allowed and "no limit" each
  replace the app's one setting. A limit written to a blocked app lifts the block. `pause_app` saves the setting
  to restore before it writes 1. `resume_app` restores it, keeps a parent's change, and skips blocked apps. With
  `ignores_limit`, an app takes a 1-minute limit and never shows it.
- **School time.** The switch flips the weekly policy and posts a now→23:59 override. `set_school_time` with
  scope today deletes today's School time overrides and posts the window, which turns School time on even when the
  switch is off. Overrides are append-only, the latest one posted today wins, and yesterday's stop counting.
- **Bedtime.** Turning it on uses today's weekly hours. Moving the start of a bedtime already under way doesn't end
  it.
- **Daily limit.** With a day, `set_daily_limit` also writes that weekday's weekly row. While the switch is on,
  every device that takes a limit gets an override. Overrides last until the switch is turned off, and an
  override for another weekday cancels today's. Google enforces today's override even with the switch off. A
  device Google lists no time data for fails with the "newly supervised" hint.
- **Bonuses** replace the time left rather than adding to it, and only the newest one is reported. An Android
  bonus succeeds even when it never shows.
- **Lists** are cut to Home Assistant's attribute budget (`truncated: true`). The empty Always-allowed and
  without-limits lists have no attributes.
- **Polling.** The stub polls every `scan_seconds` (60 in real use, 15 in the lab; Family Safety's 300, also 15 in
  the lab). It keeps the last data for
  `cache_seconds` after a failed poll (15 minutes in real use, 60 s in the lab), and after that its entities go
  unavailable.

## Scenarios

A scenario is a YAML file in `testing/scenarios/` with a `name`, a `description`, an optional `timeout` (seconds,
300 by default) and a list of `steps`. Before each scenario, the runner resets the fake household to `LAB_SEED`.
Home Assistant keeps Hearth's settings between scenarios, so a scenario starts with `use: kids_family_link`,
which sets them again.

| Step | Does |
|---|---|
| `call: {service, data, response, save, error}` | Calls a service (`error: true` expects it to fail). |
| `ws: {msg, save, error}` | Sends a WebSocket command, e.g. `hearth/config/set`. |
| `state: {entity, save}` | Saves an entity's state. |
| `wait: {entity, state \| attribute + test, timeout}` | Polls an entity until it matches. |
| `expect: {value: $saved.path, <test>: ...}` | Checks a value. |
| `eventually: {timeout, every, steps}` | Runs the inner steps again until they all pass. |
| `fake: {path, json, get, save}` | Talks to the household fake. |
| `tv: {device, do: pair \| status \| video \| ask, ...}` | Drives a fake Hearth TV. |
| `set: {name, value}` | Saves a value. |
| `skip_if: {value, <test>}` | Skips the rest of the scenario when the test holds. |
| `use: <name>` | Runs the steps in `common/<name>.yaml`. |
| `sleep: N` | Waits N seconds. |

Tests: `equals`, `not_equals`, `in`, `contains`, `is_null`, `not_null`, `truthy`, `falsy`, `at_least`,
`at_most`, `json_contains` and `json_lacks`.

References:
- `$name.path.0.key` reads a saved value.
- `$today.iso` (1 Monday to 7 Sunday), `$today.date` and `$now.hm` come from Home Assistant's clock.
- In any string, `@now+90` / `@now-30` becomes that time in minutes from now, as HH:MM.

`hearth/config/set` reloads Hearth's entry, and for a moment Hearth answers "not_set_up". The runner retries calls
and commands that get that answer for up to a minute.

What the scenarios cover:

| Scenario | Path |
|---|---|
| `00_setup_smoke` | The stubs' entities as Hearth looks them up; Hearth takes roles, an enforcer and a budget |
| `10_budget_lock_and_bonus` | Time runs out → Family Link daily limit 0 → a bonus opens it again |
| `20_group_pause_and_allow` | A group runs out → `pause_app` (the saved setting) → an allow restores it |
| `30_school_time_put_back` | School time off, then put back inside the window: now→23:59, then Hearth pins it to the real end |
| `40_newly_supervised_device` | A device that refuses the limit: Hearth counts the lock done on the others |
| `50_write_failure_recovery` | A refused write (500): Hearth retries by itself |
| `60_read_outage_recovery` | The service is down: entities go unavailable, Hearth keeps answering, and everything comes back |
| `70_tv_pair_status_ask` | A Hearth TV pairs, posts its status and asks for time |
| `80_xbox_games_lock_and_bonus` | Games run out → Family Safety locks the Xbox → a games bonus gives it back |
| `91_hold_survives_restart` | Home Assistant restarts during a hold: the limit stays 0 through Hearth's first minutes and after, nothing put back |
| `92_parent_bonus_during_hold` | A parent's bonus in the Family Link app during a hold is the parent's: Hearth never takes it back |
| `93_read_outage_during_hold` | Family Link stops answering during a hold: still held through the outage and after it |

A hold that must not let go is checked with `throughout` (the steps pass every time for that long), and what Hearth
wrote meanwhile with the fake's call log (`GET /control/log?from=N`, `json_lacks`).

## Running it

- **Unit tests:** `python -m testing.unit`, from the Hearth venv (ha_tests' requirements plus
  `testing/requirements.txt`). It runs ha_tests on every core (`-n auto`) when pytest-xdist is installed: one after
  another, they take longer than the lab gives the layer. Each test gets 120 seconds (`--timeout`, pytest-timeout): one that hangs fails alone, named, with its traceback. Only the fakes' tests: `pytest testing/tests -p no:homeassistant -p
  no:pytest_homeassistant_custom_component -o addopts=`. Home Assistant's pytest plugin would otherwise hang
  async fixtures on them.
- **Scenarios:** in the shared lab only (`HomeAssistant/lab/run-nightly --only hearth`, see its README). The lab
  reads the harness from a committed ref. To try a branch before it reaches master, give run-nightly a repos file
  of your own (`--repos`) that points at the branch, plus `--ref <branch>`. Don't run a private Home Assistant for
  scenarios: the lab is the one that's isolated from the live house and the internet.

## Adding a scenario

1. Use the household as it comes from the seed, and change it through `/control/<domain>/<action>`. Add an action
   to the model's `parent()` when a scenario needs a new parent or device change, and add a test for it in
   `testing/tests/`.
2. Start with `use: kids_family_link`. Wait with `eventually` rather than `sleep`, because Hearth acts on polls.
3. Put back anything Hearth keeps (an allow, a budget) at the end.

## The stubs against the real integrations

`testing/tests/test_stub_drift.py` checks the Family Link stub against `testing/stubs/familylink/upstream.yaml`, the
real integration's services (fields, required or not) and the error text Hearth parses (`enforce._NOT_APPLIED`):
every real service registered, no field the real one doesn't take, none required that it doesn't require, and every
field taken sent on to the fake. When Hearth moves to a newer Family Link, write the file again from a checkout of
it: `python testing/stubs/familylink/refresh_upstream.py <path to HAFamilyLink>`, and fix what the test then finds.

## Known gaps

- The app-store category lookup and phone notifications don't run in the lab: it has no internet and no phones.
- The Family Link stub implements only strict mode off, which is the mode Hearth assumes.
- Google's write→read lag and the 3 s + 5 s verification wait aren't modelled. Writes show at the next poll.
- The fake runs on real time, and so does the lab's Home Assistant. Midnight rollover and bedtime at night are
  covered by ha_tests and the fake's unit tests, not by scenarios. `@now±N` stays within today, and School time's
  scenario makes today an extra school day, so it runs on weekends too.
- Family Safety and Nintendo have no drift test yet: only Family Link's stub is checked against the real services.
