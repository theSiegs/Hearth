# Messages and routing

Hearth doesn't route, store or read the household's messages. Keeping an archive of messages, checking them, and
deciding who hears what, on which device, is a job for other projects, such as a household message router that runs
beside Home Assistant.

What Hearth offers such a project:

- **`hearth.notify`**: a message to Hearth's devices, people or the household, on phones and on TVs that show
  notices, with an optional duration ([Home Assistant integration](home-assistant-integration.md), Pop-ups). v2 adds
  answer buttons (their presses come back as the `hearth_notify_answered` event), a `tag` to replace a message and
  `hearth.notify_clear` to take it off, kids' TV profiles, and a parent's `pause` of a kid's TV under Hearth's kid
  rules.
- **The `hearth_notice` event**: every notice Hearth shows adults, announced read-only when it's shown, updated or
  cleared, with its audience, text and button labels ([contracts/notice-event.md](contracts/notice-event.md)).

An earlier design that made Hearth the household's message directory was dropped; it's no longer kept here.
