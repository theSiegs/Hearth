# "May I": the shared answer (contract `may/1`)

Owner: Hearth. Three response-only services answer "may this happen?", each with its own fields
([voice_may](../home-assistant-integration.md#voice-may), [may_act_as](mantel.md), [kid_may_control](kid-controls.md)).
All three answers also carry the same core, so a caller can read any of them the same way:

| Field | What it is |
| --- | --- |
| `allowed` | true or false |
| `reason` | why (null when allowed and there is nothing to say) |
| `step_up` | what would pass a refusal: `phone` (do it on your phone; a panel may offer its PIN), `approval` (an adult approves), `adult_check` (a panel's adult PIN check), or null |
| `level`, `level_needed` | the asker's [assurance level](assurance-levels.md) for this action and the level it needs (null in `kid_may_control`, which goes by the rule, not by who asks) |
| `ready` | false while the answer can't be trusted yet (`kid_may_control`: Hearth not loaded or the `kid_blocked` label missing, and then nothing is allowed) |
| `contract` | `may/1` |

`kid_may_control`'s `allowed` is true when the action (when one is given) and every entity are allowed; its `reason`
is the first refusal's (`not_ready` while not ready).

**Aliases** (no field was renamed; both names work, and sending both with different values is refused):
`hearth.voice_may` takes `actor` for `person` and `actor_source` for `source`, as `may_act_as` names them;
`hearth.kid_may_control` takes `entity_ids` for `entity_id`, as `voice_may` names it.

## hearth.assurance_table

Response only; administrators and calls with no user (Mantel's), as `voice_may`. No fields. It answers the table of
[assurance-levels.md](assurance-levels.md), so Mantel and Access Tiers read it instead of copying it:

- `contract`: `may/1`;
- `levels`: `[{level, name}]`, 0 none to 3 proven;
- `floors`: voice_may's confidence floors per risk as configured now (`low`, `medium`, `high`);
- `step_ups`: the `step_up` words above;
- `rows`: one per row of the table, `{id, risk, adult, kid, guest}` with each role's need as a level (0-3), `never`,
  `refused` or `approval` (a kid asks an adult); `by` lists what may give level 3 where it's limited (`login`, their
  own Home Assistant login; `pin`, a Parent PIN step-up; `assure`, a passed `whereabouts.assure` for the row's
  `assure_purpose`); `unknown: everyday` on the medium row is the unknown speaker's rule (everyday things at level 0,
  serious ones refused). Row ids: `house_low`, `mine_read`, `mine_change`, `others_private_read`, `medium`,
  `security_system`, `purchases`, `kids_limits`, `docket_delete`, `act_as_low_stakes`, `act_as_kid`, `act_as_on_panel`,
  `act_as_adult`. New rows may be added; an id never changes meaning.
