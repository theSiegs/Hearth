# What a kid may control (contract)

> `hearth.kid_may_control`'s answer also carries the shared "may I" core, and takes `entity_ids` for `entity_id`: [may.md](may.md).

Owner and only writer: Hearth (rules about a person or a device, [person-roles.md](person-roles.md)). One rule for
every screen: the TVs, the wall panels and kids' phones and tablets. A change made once, a label in Home Assistant,
is used everywhere. Hearth only answers. The screens enforce it: Access Tiers for kids' logins, Mantel for the panels,
Hearth TV for its kid shelf. Code: `custom_components/hearth/kid_controls.py`.

## The rule: a deny list

A kid may act on any entity, unless:

| Reason | What |
|---|---|
| `hearth` | It is Hearth's own (the `hearth` platform), or the action is a `hearth.*` service. |
| `screen_time` | It belongs to a screen-time integration Hearth drives (`familylink`, `microsoft_family_safety`, `nintendo_parental_controls`), or the action is one of their services. |
| `kid_blocked` | It, its device, or its area (its own, else its device's) carries the label `kid_blocked`. |
| `blocked_member` | It is a scene, a group or anything else whose state lists the entities it acts on (`entity_id` attribute), or a script or automation, and one of those entities is refused. For a script or automation that means anything it targets or reads: entities, devices, areas, floors and labels (a `kid_blocked` label, a labelled device or area refuses it), a script it runs, and any text in it naming an entity that exists (a `scene.apply`'s entities). |
| `blocked_action` | A script or automation that calls a `hearth.*` or screen-time service. |
| `template` | A script or automation (or a template helper's actions) with a template in an action name or a target: an `action`, `service` or `event`; an `entity_id`, `device_id`, `area_id`, `floor_id`, `label_id` or `scene` at any depth; a whole `target`, `data` or `entities` that is one template; a templated key; or the data of a call that runs another script (it becomes that script's fields). What it would reach can't be known beforehand. A template anywhere else (a message, a condition, a variable only used there) is fine, and any entity id written in a template is judged like other text naming an entity. A `kid_script` script's templated targets pass (below). |
| `unreadable` | A script or automation whose config Hearth can't read, or a template entity that can act (a template switch, fan, light, button and the like) made in YAML. One made as a helper is judged by its actions, like a script. |
| `unknown` | Home Assistant has no entity by that id (no state and no registry entry). |
| `not_ready` | The `kid_blocked` label doesn't exist in Home Assistant yet, or Hearth isn't loaded. Everything is refused. |

- **`kid_script`: an adult's sign-off** (owner, 2026-12-20). An adult puts the label `kid_script` (name "Kid script")
  on a script entity to sign it off for kids as a whole. Hearth reads it on scripts only, never on automations,
  devices or areas. For such a script:
  - templated targets pass, unless the template, directly or through the script's variables, lists entities by itself
    (`area_entities`, `device_entities`, `label_entities`, `floor_entities`, `integration_entities`, `expand`,
    `state_attr`, `states.<domain>`): that is still `template`;
  - `kid_blocked` on what it reaches (entities, devices, areas, the scripts it runs, read the same way) is waived; an
    entity marked `kid_blocked` that isn't a program passes as it is, a template switch's insides unread (as
    `voice_everyday` does), while a script, automation, scene or group it reaches is still read;
  - a templated value a call to `script.<name>` passes to a field that script declares and doesn't use as an entity
    (a number, a select, an object) is a value, not a target, and passes; one for an entity field (as
    `field_entities` gives them) or for a field it doesn't declare is judged as a templated target;
  - still refused: `kid_blocked` on the script itself, a templated action name (`template`), a Hearth or screen-time
    service (`blocked_action`), a Hearth or screen-time entity it reaches, written in a template too
    (`blocked_member`), an unreadable config and a loop. For voice_may's unknown speaker, serious things stay
    `serious`.
  Hearth never adds or removes it. Access Tiers uses the same label as its script allow list for kids' logins.
- **No guessing.** Nothing is judged from a device class, a domain or a name. Locks and garage doors are allowed like
  everything else, with no Parent PIN or adult nearby asked on any screen (owner, 2026-12-13).
- **The label:** id `kid_blocked`, name "Kid blocked". The test is "dangerous, or costly to over-use" (owner,
  2026-12-13): a fireplace or floor heating is, a washer or a fridge isn't. An adult puts it on the entity, the device or a whole area.
  Hearth never adds or removes it.
- **It is per household,** the same for every kid. Who is a kid comes from [person-roles.md](person-roles.md).
- **Direct acting only.** An automation that fires when a kid changes an allowed entity (a helper that starts the
  fireplace) is outside the rule: put `kid_blocked` on that helper.
- **It covers acting, not seeing.** What a surface shows a kid read-only is its own choice.

## Asking: `hearth.kid_may_control`

Response only. Any user may call it, kids' logins and panel logins included: it only answers and changes nothing.

| Field | |
|---|---|
| `entity_id` | Required. A list of 1 to 500 entity ids: the ones the surface would offer a kid. |
| `action` | Optional. The service the surface would call, as `domain.service`. |

```json
{"ready": true, "version": 1765612800, "label": "kid_blocked",
 "blocked_domains": ["familylink", "hearth", "microsoft_family_safety", "nintendo_parental_controls"],
 "entities": {"light.kitchen": {"allowed": true, "reason": null},
              "switch.fireplace": {"allowed": false, "reason": "kid_blocked"}},
 "action": {"allowed": true, "reason": null}}
```

- **`field_entities`** (from 2026-12-20): on an allowed script's entry in `entities`, and in `action` for
  `script.<name>`, the names of the script's fields whose value it uses as an entity, sorted, `[]` when none; absent
  for anything that isn't a script and for a refused one. A field is listed when its selector is `entity`, `device`,
  `area`, `floor`, `label` or `target`, or when it has a `text` selector (or none) and a template in a target or an
  action name reads it, directly or through the script's variables. The answer names fields, never values, so it stays
  the same until `hearth_kid_controls_changed`. Per call, the surface takes the call's value for each listed field
  (`script.turn_on`'s `variables`, or `script.<name>`'s data), resolves it to entity ids and asks again for them;
  anything in a listed field that resolves to no entity is refused. A listed field the call leaves out is the script's
  own default, already judged.
- `action` is refused when its domain is in `blocked_domains`. `script.<name>` called as its own service is judged as
  the script `script.<name>`. Any other action is allowed, and its entities decide.
- A surface resolves a call's area, device and label targets to entity ids itself before asking, and builds the
  call's data itself: an `entity_id` hidden in a call's data is the surface's to refuse.

## Staying current: `hearth_kid_controls_changed`

`{version}`, fired about a second after anything the rule reads changes: the entity, device, area, floor or label
registries, or a scene, group, script or automation added, removed or with other members. It fires once for a burst of
changes. A surface keeps its answer until this event, then asks again. A surface that can't subscribe (Hearth TV, over
REST) asks again when it attaches. `version` only grows while Home Assistant runs.

The same version is the state of **`sensor.hearth_kid_controls_version`** (a fixed entity id, on Hearth's household
device), written when the event fires. Only an administrator may subscribe to the event; any user can follow the entity
(`subscribe_entities`), so a surface signed in as a user who isn't one (Hearth TV) follows that instead. Any change of
its state means ask again; don't compare the numbers (it starts over, higher, after a restart).

## Fails closed

A surface gives a kid no controls when:
- the answer says `ready: false`;
- the service is missing, fails, or takes more than 5 s;
- it has never had an answer since it started.

Never "allow everything until Hearth answers", and never a list of its own.

## Who uses it

| Surface | How |
|---|---|
| Access Tiers (kids' logins on phones and tablets) | Before a kid login's service call: refuses a call `hearth.kid_may_control` refuses, for the call's resolved entities and action, and a script call's values in its `field_entities`. Runs only scripts labelled `kid_script`. |
| Mantel (wall panels) | A kid's controls with no PIN are the panel's controls this rule allows, instead of the panel's own no-PIN list. |
| Hearth TV (kid shelf) | The shelf's entities, asked on attach; a refused one is shown read-only or left out. |
| Voice (Mantel, through `hearth.voice_may`) | Hearth applies the rule inside `hearth.voice_may` (below). Mantel enforces those refusals, a `kid_blocked` one only for a recognized kid (below). |

## Voice: inside `hearth.voice_may`

Voice has one answer: `hearth.voice_may` applies this rule itself (owner, 2026-12-13). When the answer's role isn't
an adult (a kid, a likely kid, a guest, or an unknown speaker), it checks the action and its `entity_ids`.

**Unknown speakers** (owner, 2026-12-18): an unrecognised voice an adult could have given (Whereabouts' `could_be` has
an adult) gets the rule read for them. An entity that carries the label **`voice_everyday`** (id `voice_everyday`,
name "Voice everyday"), on itself or its device, passes for them as it is, `kid_blocked` or not and a script's
insides unread, unless it is serious itself; kids are never affected by it. Serious things are refused with reason `serious`: locks, alarm panels, climate, water heaters, valves, and covers
of class `garage`, `door` or `gate` (or no class), a script or automation that reaches one, and any call voice_may
counts high (system, cameras, network, purchases). `voice_everyday` is placed by the owner on everyday things that are
`kid_blocked` only for kids (floor heat, the bed).
 If the rule refuses either, the answer is `allowed: false` with the rule's reason
(`kid_blocked`, `hearth`, `screen_time`, `blocked_member`, `not_ready`, ...) and **`enforced: true`**. These refusals
are enforced: the caller refuses the action even while the rest of voice_may is log only. `would_allow` follows the
rule too.

**`kid_blocked` holds only a recognized kid** (owner, 2026-12-21, "yes", the panels' rule by voice). Hearth still
answers a `kid_blocked` refusal with `enforced: true` for anyone who isn't an adult; Mantel enforces it only for a
kid it recognizes: the kid's own login, or a voice Whereabouts names as a kid at `sure` or `fused`. That kid hears
"That needs an adult." For anyone else (a kid's voice below sure, the voice guest, nobody, an adult) the action runs
and Mantel journals the attempt. This fails open by the owner's choice, an exception to the integration-availability
rule, as on the panels. Every other enforced reason (`serious`, `screen_time`, `blocked_member`, `hearth`,
`not_ready`, ...) still holds whoever Hearth holds; Mantel says "I didn't recognize you. Please try again." to
someone it doesn't recognize. "That's for adults." is no longer said.

One exception: an answer that already asks an adult (`step_up: approval`, a kid's ask for more screen time) is left
as it is, because an adult decides it.

Each surface's change is its own project's task.
