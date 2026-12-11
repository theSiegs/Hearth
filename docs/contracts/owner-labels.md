# Owner labels on what Hearth makes (contract)

Owner: the standard is the household's, shared by every project, not Hearth's (`shepherd/standards/owner-labels.md`,
adopted 2026-12-11). This page says what Hearth writes under it and what it never does.

An owner label is `owner_<person>`, where `<person>` is exactly the person entity's object id: `person.alex` ->
`owner_alex`. It says whose a thing is, nothing more: it never limits who may use it.

## What Hearth labels

| What | Label | When |
| --- | --- | --- |
| Each person's Hearth device, "Hearth: <person>" (identifier `hearth`, `person:<person entity id>`), which holds their entities: time left, locked, place, mode, bedtime, playing, school today and the rest | `owner_<person>` | **once**, when Hearth first sees the device: at setup for devices already there, and when a new one is made. A label someone takes off stays off |
| Each kid's chore list (`todo.hearth_<kid>`, no device) | `owner_<kid>` | always, kept with the list labels ([list-labels.md](list-labels.md)) |

Readers find a person entity's owner on its device when the entity has none of its own (the standard's reading rule),
so the entities don't each carry the label.

## What Hearth never does

- Add, move or remove an owner label on anything it didn't make (rooms, phones, lights, other integrations' things).
- Take an owner label off, its own included.
- Read owner labels to decide what someone may do: that's roles ([person-roles.md](person-roles.md)) and the
  assurance levels.

## Making the label

Hearth makes a missing `owner_<person>` label under its id and then names it "Owner: <name>". A label that already
exists is used as it is, its name too. If another label already holds that name, Hearth leaves the label off and tries
again at the next setup.
