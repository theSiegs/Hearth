# Assurance levels: what each action needs

> **Approved: owner, 2026-12-11. Log only.** Hearth reports these levels but enforces nothing until the owner turns
> enforcement on. Until the Hearth follow-up is built, `hearth.voice_may` answers as
> [home-assistant-integration.md, Voice may](../home-assistant-integration.md#voice-may) describes it, and
> `hearth.may_act_as` as [mantel.md](mantel.md) (its panel rule, PIN only, is already in effect).

Owner: Hearth maps each action to the level and role it needs. Whereabouts gives evidence only (level 2 at most, until
`whereabouts.assure` leaves shadow mode). Access Tiers enforces per login. Mantel and Glint ask and follow the answer.

**A level says how sure we are who is asking. A role (adult, kid, guest) says what that person may do.** An action
needs both: the role must allow it, and the asker must be known at the level the action needs.

## The levels

| Level | Name | What reaches it |
| --- | --- | --- |
| 0 | none | nobody known: an unrecognised voice, a guest, a panel's own login, `source: none`. Whereabouts says which kind of unknown (below) |
| 1 | hint | a guess: the room's owner (`room_owner`), presence, the panel's `panel_person`, a voice or Whereabouts name **below** the person's floor for the action |
| 2 | recognised | a voice id or a Whereabouts name **at or above** the person's floor for the action's risk: 0.5 low, 0.55 medium, 0.65 high (voice_may's floors, on the voice model's scale since 2026-12-20, was 0.6/0.8/0.9 on Alexa's; per-person overrides kept); or an **adult's** voice id below it at low or medium risk when Whereabouts' `who_spoke` graded the turn `sure` for that same person (owner, 2026-12-20, T-175; never at high risk, never for a kid) |
| 3 | proven | the person's own Home Assistant login (their phone, their tablet; never a shared panel's login), a Parent PIN step-up token (one use, 2 minutes), or, **only where the table says so**, a passed `whereabouts.assure` for that purpose (once assure is out of shadow mode) |

A level is counted per action, because the floor depends on the action's risk: a 0.85 voice match is level 2 for a
medium action and level 1 for a high one.

**An unrecognised speaker** (level 0) is one of two kinds, by Whereabouts' other evidence: `who_spoke` and
`sensor.whereabouts_last_speaker` carry `unrecognised` (`guest`, `household`, or null when someone was named) and
`could_be` (the members who could have spoken), per Whereabouts' `docs/contracts/speakers.md`:

- **guest:** no household member could be in that room then, and there's a sign of someone unexplained. Guest rules.
- **household:** anything else, including a kid whose phone isn't with them. Changed by the owner on 2026-12-18
  (T-170; was "the strictest role among `could_be`"): **no adult among `could_be`** is a likely kid (kid rules);
  **an adult among them** is an unknown speaker, who may do everyday things, while serious ones (locks, the alarm,
  garage and doors, thermostats, purchases, every high risk action) need a known adult (voice_may, Identity). With
  nobody possible, Whereabouts lists every member, so it is an unknown speaker.

Without Whereabouts' answer (it isn't installed, or it didn't answer), an unrecognised speaker fails closed: household
with every member possible, read as the strictest role in the household (a kid). The guest label only ever lowers
rights; it never raises them.

## Fused assurance (owner, 2026-12-20, T-177)

A family member reaches level 3 without a phone only through a passed `whereabouts.assure` check for the row's
purpose: `kids_limits` for screen time, `purchases` for a purchase. Whereabouts passes a check only on two independent biometrics agreeing on the same adult, with no signal naming anyone else: a voice named by voice id, and a face match (confidence 0.55 or more, margin 0.10 or more) that is live (a blink), the speaker's face, both within 30 s of each other and of the turn. Room, phone, BLE and presence never count as a signal, only as a veto, and assure's own vetoes stay (someone else possibly in the room, a TV playing, a door just used, data missing); a kid's face or voice in the turn makes it nobody for an adult claim. A login or a Parent PIN is level 3 by itself, outside fusion. Docket's deletes, the alarm, cameras,
the network, the system, people and zones are not covered: Parent PIN or own phone login only. Both purposes stay in
shadow mode (nothing passes) until the owner turns them on in Whereabouts.

## The table

Risk classes are voice_may's (low, medium, high, by domain, entity and integration; the strictest wins).

| Action | Examples | Adult | Kid | Guest / level 0 |
| --- | --- | --- | --- | --- |
| House things, low risk | lights, media, timers, weather, the house's lists and calendars, Docket item adds | level 0 | level 0 | allowed |
| **My** things, read aloud | my calendar, my list, where's my phone, my room's music (Mantel M5) | level 2 (low floor, 0.5) | level 2 (0.5) | no ("I don't know whose …") |
| My things, add or change | add to my list, my alarm | level 2 (low floor, 0.5) | level 2 (0.5) | no |
| Someone else's private thing, read aloud | another person's private list or calendar | never by voice in v1 (Mantel M6, may_say) | never | never |
| Medium risk | locks, covers and garage doors, climate, scenes, scripts, switches, Docket list changes (make, rename, move, sync) | level 2 (medium floor, 0.55) | level 2 (0.55) | refused; an unknown speaker (an adult among `could_be`): everyday at level 0, serious (locks, garage and doors, climate, alarm) refused |
| High risk: home security and system | alarm panel (disarm included), cameras, network, backups, updates, restarts, people and zones | level 3 by **Parent PIN or own phone login only, never by voice** (assure doesn't count) | refused | refused |
| High risk: purchases | a service with "purchase" or "buy" (and nothing else that makes it high) | level 3: own phone login, Parent PIN, or by voice a passed `whereabouts.assure` for `purchases` (owner, 2026-12-20, T-177) | refused | refused |
| High risk: screen time and kids' limits | anything in `hearth`, `familylink`, Family Safety, Nintendo: more time, pause, Unlimited, unblock, schedule | level 3: own phone login, Parent PIN, or by voice a passed `whereabouts.assure` for `kids_limits` (until assure is on: "do it on your phone") | refused; asks an adult (`approval`), who answers at level 3 | refused |
| Docket: delete, empty or clear a list; release held changes | | level 3 by Parent PIN or own phone login | refused | refused |
| Act as someone, low stakes (`hearth.may_act_as`, e.g. play their audiobook) | | level 0, a best guess; refused only when level 2+ says a kid acts as an adult | same | allowed as a guess |
| Act as a kid, other actions | by phone or voice | level 2 | only as themselves, level 2 | refused |
| Act as a kid or as the panel's person, on a panel | | level 3 (Parent PIN; in effect since F3) | level 3 adult check | level 3 adult check |
| Act as another adult | | never by phone or voice; on a panel, level 3 from that adult's own PIN | never | never |

**Below the level an action needs:** the answer is a refusal with `step_up` saying what would pass it (`pin` on a
panel, `approval` for a kid's screen time, `phone` for "do it on your phone"). A spoken "yes" or confirm never raises
the level: it is still the voice's level 2.

## Decisions (owner, 2026-12-11)

1. **Unrecognised speaker:** Whereabouts reports guest or household (above). Household is the strictest role among the
   members who could be there; guest is guest rules.
2. **High risk by voice:** kids' screen time by a passed `whereabouts.assure` for that purpose, and until assure is on,
   "do it on your phone". Alarm disarm and system changes: Parent PIN or own phone login only, never by voice.
   Purchases: deferred, Parent PIN or own phone for now. Deleting or emptying a list: Parent PIN or own phone (Hearth
   kept it with the other non-screen-time level-3 rows; a voice path is a later decision).
3. **My things, read aloud:** level 2 at the low floor (0.5).
4. **Locks and garage:** level 2 at the medium floor (0.55).

`whereabouts.assure` is turned on per purpose with the owner's yes, once its log agrees with what happened (Whereabouts'
bar: at least 200 decided checks, no wrong pass at about 0.8, at least half of real adult requests passing, every kid
wrongly named at most 3% in the voice test, and a staged kid-with-a-parent's-phone test and a TV-voice test both
refused).

## How the answers carry it

- Built: `hearth.voice_may` answers `level` (the asker's level for this action), `level_needed` and `speaker`
  (`person`, `household` or `guest`), with reason `level_too_low`. `step_up` is `approval` or `phone` (`phone` is
  also where a panel can offer its PIN: voice_may doesn't know the device); the spoken `confirm` is gone. It reads
  Whereabouts' `unrecognised` and `could_be`, and a passed `kids_limits` or `purchases` assure by its `assure_id`. Log only until the
  owner turns on enforcement, as before ([home-assistant-integration.md, Voice may](../home-assistant-integration.md)),
  except the kids' controls refusals, which are enforced (`enforced: true`, [kid-controls.md](kid-controls.md)).
- Built: `hearth.may_act_as` answers the same three fields, reported only (its enforced rules already ask for these
  levels) ([mantel.md](mantel.md)).
- Built: the response-only `hearth.assurance_table` gives this table to Mantel and Access Tiers, so they read it
  instead of copying it, and all three "may I" answers share one core ([may.md](may.md)).
- Access Tiers enforces per login: level 3 by a personal login is the login's own rights, and voice turns run as the
  login voice_may names (`run_as_user_id`).
