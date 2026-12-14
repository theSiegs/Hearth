# A kid's YouTube band and new channels watched (contract)

Status: built, not released yet (owner's yes, 2026-12-14). Owner and only writer: Hearth
(rules about a person, [person-roles.md](person-roles.md)). Reader: HearthTube, through Hearth TV's provider and
Glint. Vectors: [vectors/youtube-band.json](vectors/youtube-band.json).

The owner's rule (2026-12-14): older kids lean on content filtering, not permission checks. There is no allow list
and no channel request. A kid may watch and subscribe to any channel the filters pass. `youtube_blocks` stays the
parents' override.

## 1. `youtube_band`

**What.** How strict HearthTube's filtering is for a kid: `younger` or `older`. Hearth gives it no other meaning and
enforces nothing with it. What each band filters (card rules, channel score bars, the rabbit-hole brake numbers) is
HearthTube's, in its own docs.

**Set.** Per kid, on Hearth's page (Family, Who's who: the YouTube buttons beside a kid). It's stored in the options
key `youtube_band`, `{person: "older"}`, through `hearth/config/set`. Not set means `younger`. Adults
have none. A person who becomes an adult drops theirs. A person who becomes a kid starts at `younger`.

**Sent.** Each kid's person document carries `youtube_band`, on every device that gets person documents:
- a TV: `profiles[<profile_id>].youtube_band`, for each mapped kids profile ([hearth-tv.md](hearth-tv.md));
- a phone or tablet (Glint): its person document ([device-api.md](device-api.md)).

It's always there for a kid, `younger` included. An adult's person document never carries it. A change shows up in
the next status answer, and it changes the document's `version`, so the long poll wakes.

**Reading it (devices).**
- `older` means the older band. Anything else means `younger`: a missing key (an older Hearth), an unknown value,
  `null`.
- No Home Assistant for a while: the last band received stays.
- Never paired: HearthTube's own setting, behind the Parent PIN, or `younger`. Once paired, Hearth's band wins, as
  every Hearth rule does.

**Not in it.** Ages and birth years. If a household-wide levels model is built later, `youtube_band` may be worked
out from it. The key and its two values stay as they are.

## 2. New channels watched (weekly, for visibility only)

**No new device report.** Hearth works it out from the watch log it already keeps: the `video_started` events TVs
post to `/api/hearth/device/<id>/events`. A phone's or tablet's HearthTube counts as soon as its device posts the
same events. Posting needs the `events` cap, under the existing contract.

`hearth.watch_digest` gains two fields per person:

| Field | What |
|---|---|
| `new_channels` | `[{channel, channel_id, videos, first}]`: each channel with a video started in the window and none in the log before it. Oldest `first` first. A channel is known when an earlier entry has its `channel_id` or, when either entry has no id, its name. `null` when the log doesn't reach back before the window (`log_since` after the window's start): nothing to compare against. |
| `log_since` | The time of the oldest entry kept for the person (ISO), or `null` with no entries. |

The readable `summary` gains one line when `new_channels` isn't empty, and none otherwise:
`New channels: <name> (<videos>), ...` (at most 5 names, then `and N more`).

**What it can't say.** The log keeps the newest 2,000 entries per person. A channel last watched before those reads
as new again. It's about what a kid started in HearthTube, not what they watched elsewhere.

**Delivery.** Nothing of its own. The weekly digest blueprint
(`blueprints/automation/hearth/weekly_watch_digest.yaml`) already sends `summary`, so the line goes with it. Nothing
asks, blocks or notifies on a new channel.

## Withdrawn (2026-12-14)

Code: `household.py` (`youtube_band`), `youtube_band.py` (dropped for anyone not a kid), `watch.py`
(`new_channels`). Tests: `ha_tests/test_youtube_band.py`, which runs the vectors.

`youtube_allowed`, stored channel requests, and `answer_request`'s `allow` and `block` were withdrawn when the owner
dropped channel gating. Carrying anything else to devices (Hearth TV's provider, Glint) is up to those projects:
Hearth sends only the person-document key above.
