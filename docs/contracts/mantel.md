# What Hearth gives Mantel (contract)

> `hearth.may_act_as`'s answer also carries the shared "may I" core: [may.md](may.md).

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
  - `{"person": "person.<id>", "step_up_token": "<token>"}`: the token is for `hearth.may_act_as` (below);
  - `{"error": "no_pin"}`;
  - `{"error": "wrong_pin", "retry_in": <s>}` (`0` before any lockout);
  - `{"error": "locked_out", "retry_in": <s>}`;
  - `{"error": "unavailable", "retry_in": 0}`;
  - `{"error": "bad_request", "retry_in": 0}`.
- **Hearth not loaded:** nothing answers.
- **Logging:** Hearth never logs the PIN. A websocket that carries a PIN into Mantel is logged whole by HA's own
  websocket debug logging when that is on, so that is Mantel's to keep off.

## Acting as someone: `hearth.may_act_as`

Whether someone may act as a person, such as playing that person's audiobooks from their account. The service
answers and changes nothing; the caller enforces the answer. It is response only, and only calls with no user
(Mantel's) and administrators may make it. Each answer fires `hearth_act_as_decision` {request, response} and logs one
line. Neither ever carries a step-up token, only `step_up_checked_by`.

Fields:

- `action` (required): `domain.service`, such as `mantel.play_audiobook`. Low-stakes actions have their own rule (below).
- `target` (required): the `person.*` to act as.
- `via` (required): `voice`, `phone` or `panel`.
- `actor`: who is asking, when known.
- `actor_source`: `login`, `voice_id`, `whereabouts` or `none` (the default).
- `confidence`: 0 to 1, for `voice_id` and `whereabouts`.
- `panel_person`: the panel's own person, if it has one.
- `step_up_token`: from a passed Parent PIN check (above).
- `unrecognised`: Whereabouts' `guest` or `household` for a voice nobody named (reported only).

Answer: `{allowed, act_as, step_up, step_up_accepts, reason, actor, actor_role, target_role, decision_id, level,
level_needed, speaker}`.

- `level`, `level_needed`, `speaker`: the assurance levels ([assurance-levels.md](assurance-levels.md)), reported
  only; the rules below already ask for them. `level`: 3 a phone's login or a passed step-up, 2 a voice or Whereabouts
  at the floor, 1 named below it, 0 nobody. `level_needed`: 0 low stakes, 3 a panel's check, 2 the rest. `speaker`:
  `person`, or an unrecognised `household` or `guest`.

- `act_as` is the target when allowed, else `null`.
- `step_up` is `"adult_check"` or `null`. `step_up_accepts` is `["pin"]` (a step-up token from a passed Parent PIN),
  on a panel too.
- `reason` is one of `self`, `adult_for_kid`, `adult_checked`, `kid_not_self`, `adult_not_other_adult`,
  `adult_check_needed`, `unknown_actor`, `unknown_target`, `low_stakes`.
- `actor` is the actor Hearth accepted, or `null`.

Rules:

- **Who the actor is.** A login names them outright on a phone or by voice; a panel's login is the panel's, never the
  person in front of it. `voice_id` (by voice) and `whereabouts` (on a panel) name them at or above their medium
  confidence floor, the floors `hearth.voice_may` uses. Anything else is an unknown actor. On a panel a Whereabouts
  name is evidence only (assurance level 2 at most): it never passes an adult check (below), and counts only to refuse
  a sure kid on a low-stakes action.
- **Phone or voice.** Acting as yourself is allowed. An adult may act as a kid, never as another adult. A kid acts only
  as themselves. An unknown actor is refused with no step-up: a voice can't type a PIN.
- **Panel** (a shared device):
  - Acting as a kid or as `panel_person` needs an adult check: a step-up token from any adult's Parent PIN.
  - Acting as an adult needs that adult: a token from their own PIN.
  - Proof here means assurance level 3: a personal login (never the panel's), a Parent PIN step-up, or, once
    Whereabouts leaves shadow mode and Hearth reads it, a passed `whereabouts.assure`. Until then the PIN is the only
    step-up on a panel.
- **The target** must be an adult or a kid on Hearth's page; anyone else is `unknown_target`.
- **Low-stakes actions** (`mantel.play_audiobook` for now): always allowed, a best guess included, and never a
  step-up. The one refusal is an actor Hearth is sure is a kid (by login, or voice id or Whereabouts at their floor)
  acting as an adult: `kid_not_self`. Otherwise the reason is `self`, `adult_for_kid` or `low_stakes`. Other actions
  follow the rules above.
- **Step-up tokens.** They are one use and last 2 minutes. Only their hash is kept, and they are bound to the adult
  whose PIN passed. A used, expired or unknown token counts as none. Only Mantel's signal answers one; Hearth's own
  panel path doesn't.

## Kids' time

- **`hearth.kids_time`:** response only, no fields. Only calls with no user may use it; any user gets `Unauthorized`,
  an administrator too. It returns the kids' time document, with each kid's time left and used, each category, bonus,
  Unlimited, locks, the schedule's mode, school today and bedtime.
- **Event `hearth_kids_time_changed`:** `{version}`. It fires when that document's version changes, and once after
  Hearth loads.

## Quiet TVs while a voice assistant listens

- **`hearth.tv_duck`** `{area | tv, seconds (1 to 30, default 8), how}` and **`hearth.tv_duck_end`** `{area | tv}`:
  calls with no user or administrators. `how` is `auto` (the default: pause a Hearth TV that can pause, mute the
  others), `pause` or `mute`. The answer: `{ducked, skipped [{tv, why}], until, how {tv: pause | mute}}`; `tv_duck_end`
  answers `{ended}`. Hearth undoes only what it did, and not when someone asked for the same during the duck (a "mute
  the TV" or "pause the TV" heard meanwhile stays). The TV side of a pause:
  [hearth-tv.md, Pause for voice](hearth-tv.md#pause-for-voice-voice_pause-home-assistant-side-built).

## Hand-off of the panels: permanent

Hearth serves no panels, whatever an old entry's options say: the option **Panels are served by Mantel** is gone from
Configure, and the stored `panels_by_mantel` key is ignored by Hearth (left in the options).
- No panel pairing, panel entities, `hearth/panel/*` or `hearth/panel_hello` commands, or panel services. A pairing
  of kind `panel` (`POST /api/hearth/pair`) answers 410 `use_hello`.
- Hearth's old panel store (`hearth.panels`) is deleted on a start once every panel in it is Mantel's (a
  `("mantel", "panel:<id>")` device), with any `("hearth", "panel:<id>")` device left in Hearth's registry. Until then
  both stay for Mantel to adopt; a leftover Hearth panel device may be deleted by hand without touching the store.
- A `("mantel", "panel:<id>")` device counts as owned by another kind.
- Panel logins come from the Mantel entry's `options["panel_logins"]`.

Code: `custom_components/hearth/mantel.py`.
