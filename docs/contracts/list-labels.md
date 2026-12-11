# Labels on Hearth's to-do lists (contract)

Owner: Hearth, for its own lists only. The label layout is Docket's (the house's lists contract, `lists/1`, in the
Docket repository's `docs/contracts/lists.md`); this page says what Hearth puts on the lists it makes.

Hearth makes one to-do list per kid for chores (`todo.py`). Chores stay Hearth's: a list whose check-off pays out is
Hearth's, every other list is Docket's. Each one carries these labels (`custom_components/hearth/list_labels.py`):

| Label id | Meaning |
| --- | --- |
| `list_chores` | the list's kind: a kid's chores |
| `owner_<person>` | whose list it is, by the house's owner labels ([owner-labels.md](owner-labels.md)). `<person>` is exactly the object id of the kid's person entity: `person.alex` -> `owner_alex` |
| `list_owner_<person>` | the same, in Docket's older form (`list_owner_alex`). **Deprecated:** written only while readers move to `owner_`; dropped once every reader takes `owner_` and the live labels are moved |

- **Readers** (panels, voice, Docket) find a kid's chores by these label ids, never by the label names or the list's
  entity id. Names are for people and may be renamed.
- **Hearth is the one writer of `list_*` labels on its own lists.** A hand edit there (another owner, another kind) is
  put back, and so is the kid's own `owner_` label. Other labels on those lists (a place, a location, another
  `owner_*` someone added) are left alone: Hearth never takes an owner label off. Hearth never labels lists it didn't
  make.
- **Making a label:** Hearth makes a missing label under its id and then gives it a name; if another label already
  holds that name, Hearth logs a warning and leaves that label off.
- **Readers** take either owner form during the move, `owner_<person>` first.
