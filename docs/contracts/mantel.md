# What Hearth gives Mantel (contract)

Mantel (domain `mantel`) is the household integration that serves Glint Panels: wall tablets, their config, voice and
shared house items. Hearth keeps the Parent PINs, roles and kids' time. Mantel reaches them only as below: no
`hass.data`, no imports of Hearth's code.

Mantel's own contracts are in the Mantel repository's `docs/contracts/`: `hello.md`, `panel-voice.md`,
`household-item.md`, `phone-events.md`, `people-names.md`, `home-facts.md` and `panel-config.md`. Its `person-roles.md`
says how Mantel reads Hearth's role labels. The labels contract itself stays Hearth's:
[person-roles.md](person-roles.md).

## Roles

Read from the person entities' `adult` / `kid` labels: [person-roles.md](person-roles.md).

## Parent PIN check: an in-process signal, never a service

A service call's data is fired as a `call_service` event, which the recorder keeps, so a PIN must never be a service
field. Instead:

```python
future = hass.loop.create_future()
async_dispatcher_send(hass, "hearth_check_parent_pin", key, pin, future)
answer = await asyncio.wait_for(future, 5)  # a timeout: the check is unavailable
```

- **`key`:** `"panel:<device_id>"`, 1 to 128 characters. This is the panel's lockout, shared with Hearth's own panel
  path.
- **`pin`:** a string of at most 32 characters.
- **Answer:** Hearth sets the future's result on the event loop, never an exception, and skips a future that's already
  done or cancelled. The answer is one of:
  - `{"person": "person.<id>"}`;
  - `{"error": "no_pin"}`;
  - `{"error": "wrong_pin", "retry_in": <s>}` (`0` before any lockout);
  - `{"error": "locked_out", "retry_in": <s>}`;
  - `{"error": "unavailable", "retry_in": 0}`;
  - `{"error": "bad_request", "retry_in": 0}`.
- **Hearth not loaded:** nothing answers.
- **Logging:** Hearth never logs the PIN. A websocket that carries a PIN into Mantel is logged whole by HA's own
  websocket debug logging when that is on, so that is Mantel's to keep off.

## Kids' time

- **`hearth.kids_time`:** response only, no fields. Only calls with no user may use it; any user gets `Unauthorized`,
  an administrator too. It returns the kids' time document, with each kid's time left and used, each category, bonus,
  Unlimited, locks, the schedule's mode, school today and bedtime.
- **Event `hearth_kids_time_changed`:** `{version}`. It fires when that document's version changes, and once after
  Hearth loads.

## Hand-off of the panels

The option **Panels are served by Mantel** (`panels_by_mantel`) is off by default. It is shown once Mantel is installed.
When it's on, from Hearth's next start:
- Hearth serves no panels: no panel pairing, panel entities or panel host, and `hearth/panel_hello` answers
  `not_set_up`.
- Hearth keeps its panel store and refuses to remove a Hearth panel device.
- A `("mantel", "panel:<id>")` device counts as owned by another kind.
- Panel logins come from the Mantel entry's `options["panel_logins"]`.

Code: `custom_components/hearth/mantel.py`.
