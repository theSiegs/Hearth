# Who is an adult and who is a kid (contract)

Owner and only writer: Hearth. Hearth's people (Configure > People, `roles` in its options) are the one source of
household roles. Other integrations (Mantel, Pigeon, message-hub) and automations read roles from Home Assistant as
below. They never keep a list of their own and never import Hearth's code.

## Labels on the person entities

| Label id | Name | On |
|---|---|---|
| `adult` | Adult | each `person.*` entity Hearth has as an adult |
| `kid` | Kid | each `person.*` entity Hearth has as a kid |

- **Reading:** `label_entities('kid')` / `label_entities('adult')` in a template, or the entity registry entry's
  `labels`.
- **No label means unknown:** Hearth hasn't been told, or Hearth isn't installed. A reader then uses its own fallback,
  never a guess from names.
- **Changes:** a person's role label changes when an adult changes it in Hearth. Watch `entity_registry_updated` for
  `person.*` entities.
- **Edits are put back:** a hand edit of a person's role labels, or a deleted role label, is restored, because Hearth's
  options win. Other labels on a person are left alone.
- **Who a person is:** the HA user behind a person is the person entity's `user_id` attribute.
- **YAML persons:** a person from YAML (no registry entry) can't carry labels and is skipped.
- **Removing Hearth:** the role labels come off the person entities. A label itself is deleted only when nothing else
  carries it.

Code: `custom_components/hearth/roles_mirror.py`.

## Readers

- **Mantel** (`house/roles.py`). Its own `docs/contracts/person-roles.md` gives its fallback when no person is
  labelled: its adults option, then the persons of Home Assistant's administrators.

## Rule for where a feature goes

A new feature goes to the integration that will be the only writer of the fact it needs. Everyone else reads that fact
from Home Assistant (person entities, labels, services, sensors), never by importing another integration's code.
Hearth owns rules about a person or a device: screen time, schedules, bedtime, approvals, Parent PINs, who is an adult
or a kid, and remote control of a phone or TV. Mantel owns what's spoken, heard or shown and what the whole house
shares (voice, timers, wall panels and their config). What a kid may control is Hearth's too:
[kid-controls.md](kid-controls.md). See [mantel.md](mantel.md) for what Hearth gives Mantel. The full
rule is in Mantel's README, "Where a new feature goes".
