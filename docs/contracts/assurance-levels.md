# Assurance levels: what each action needs (draft)

> **Draft, not in effect.** This touches kids' rules: nothing here changes Hearth's behaviour until the owner approves
> it. Approved: _(owner, date)_. Until then `hearth.voice_may` stays as
> [home-assistant-integration.md, Voice may](../home-assistant-integration.md#voice-may) describes it (log only), and
> `hearth.may_act_as` as [mantel.md](mantel.md).

Owner: Hearth maps each action to the level and role it needs. Whereabouts gives evidence only (level 2 at most, until
`whereabouts.assure` leaves shadow mode). Access Tiers enforces per login. Mantel and Glint ask and follow the answer.

**A level says how sure we are who is asking. A role (adult, kid, guest) says what that person may do.** An action
needs both: the role must allow it, and the asker must be known at the level the action needs.

## The levels

| Level | Name | What reaches it |
| --- | --- | --- |
| 0 | none | nobody known: an unknown voice, a guest, a panel's own login, `source: none` |
| 1 | hint | a guess: the room's owner (`room_owner`), presence, the panel's `panel_person`, a voice or Whereabouts name **below** the person's floor for the action |
| 2 | recognised | a voice id or a Whereabouts name **at or above** the person's floor for the action's risk: 0.6 low, 0.8 medium, 0.9 high (voice_may's floors, per-person overrides kept) |
| 3 | proven | the person's own Home Assistant login (their phone, their tablet; never a shared panel's login), a Parent PIN step-up token (one use, 2 minutes), or, later, a passed `whereabouts.assure` for that purpose |

A level is counted per action, because the floor depends on the action's risk: a 0.85 voice match is level 2 for a
medium action and level 1 for a high one.

## The table

Risk classes are voice_may's (low, medium, high, by domain, entity and integration; the strictest wins).

| Action | Examples | Adult | Kid | Guest / level 0 |
| --- | --- | --- | --- | --- |
| House things, low risk | lights, media, timers, weather, the house's lists and calendars, Docket item adds | level 0 | level 0 | allowed |
| **My** things, read | my calendar, my list read aloud, where's my phone, my room's music (Mantel M5) | level 2 (medium floor, 0.8) | level 2 (0.8) | no ("I don't know whose …") |
| My things, add or change | add to my list, my alarm | level 2 (low floor, 0.6) | level 2 (0.6) | no |
| Someone else's private thing, read aloud | another person's private list or calendar | never by voice in v1 (Mantel M6, may_say) | never | never |
| Medium risk | locks, covers and garage doors, climate, scenes, scripts, switches, Docket list changes (make, rename, move, sync) | level 2 (0.8) | level 2 (0.8) | refused |
| High risk: home security and system | alarm panel, cameras, network, backups, updates, restarts, people and zones | level 3 | refused | refused |
| High risk: purchases | a service with "purchase" or "buy" | level 3 | refused | refused |
| High risk: screen time and kids' limits | anything in `hearth`, `familylink`, Family Safety, Nintendo: more time, pause, Unlimited, unblock, schedule | level 3 | refused; asks an adult (`approval`), who answers at level 3 on their own phone | refused |
| Docket: delete, empty or clear a list; release held changes | | level 3 | refused | refused |
| Act as someone, low stakes (`hearth.may_act_as`, e.g. play their audiobook) | | level 0, a best guess; refused only when level 2+ says a kid acts as an adult | same | allowed as a guess |
| Act as a kid, other actions | by phone or voice | level 2 | only as themselves, level 2 | refused |
| Act as a kid or as the panel's person, on a panel | | level 3 (Parent PIN; in effect since F3) | level 3 adult check | level 3 adult check |
| Act as another adult | | never by phone or voice; on a panel, level 3 from that adult's own PIN | never | never |

**Below the level an action needs:** the answer is a refusal with `step_up` saying what would pass it (`pin` on a
panel, `approval` for a kid's screen time). A voice can't type a PIN, so a level-3 action by voice alone is refused with
"do it on your phone", until `whereabouts.assure` passes for it.

## What changes from today (each needs the owner's yes)

1. **Unknown voice = guest.** Today voice_may answers an unknown voice with the most restrictive role at home, which is
   adult when only adults are home. Proposed: level 0 is a guest, whoever is home. (The voice_may plan of 2026-12-09
   proposed the same.)
2. **Adults' high-risk voice actions need level 3.** Today voice_may answers an adult's high-risk action with step-up
   `confirm`, which a voice can give. Proposed: a spoken confirm is still level 2, so "give Sam 30 minutes" or
   "disarm the alarm" by voice is refused with "do it on your phone" (or a phone approval once `hearth.ask_up` exists).
3. **My things need level 2 at the medium floor (0.8) to be read aloud**, not the low floor: reading someone's
   calendar aloud tells others in the room what's in it.
4. **Locks stay medium (level 2).** Alternative: unlocking a door, or opening the garage, at level 3. Hearth's
   recommendation is to keep them medium: a voice at 0.8 is already a good match, and level 3 would mean no unlocking
   by voice at all until assure works.

## How the answers carry it (proposed)

- `hearth.voice_may` adds `level` (the asker's level for this action) and `level_needed` to its answer, and the reasons
  `level_too_low`. `step_up` stays `confirm`/`approval`, plus `phone` for "do it on your phone". Log only until the
  owner turns on enforcement, as today.
- `hearth.may_act_as` adds the same two fields.
- A new response-only `hearth.assurance_table` (or a section of `hearth.voice_may`'s answer) gives the table to Mantel
  and Access Tiers, so they read it instead of copying it.
- Access Tiers enforces per login: level 3 by a personal login is the login's own rights, and voice turns run as the
  login voice_may names (`run_as_user_id`).
