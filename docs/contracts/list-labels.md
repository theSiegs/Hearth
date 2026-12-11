# Labels on Hearth's to-do lists (contract)

Owner: Hearth, for its own lists only. The label layout is Docket's (the house's lists contract, `lists/1`, in the
Docket repository's `docs/contracts/lists.md`); this page says what Hearth puts on the lists it makes.

Hearth makes one to-do list per kid for chores (`todo.py`). Each one carries two labels
(`custom_components/hearth/list_labels.py`):

| Label id | Meaning |
| --- | --- |
| `list_chores` | the list's kind: a kid's chores |
| `list_owner_<person>` | whose list it is. `<person>` is exactly the object id of the kid's person entity: `person.alex` -> `list_owner_alex` |

- **Readers** (panels, voice, Docket) find a kid's chores by these label ids, never by the label names or the list's
  entity id. Names are for people and may be renamed.
- **Hearth is the one writer of `list_*` labels on its own lists.** A hand edit there (another owner, another kind) is
  put back. Other labels on those lists (a place, a location) are left alone. Hearth never labels lists it didn't make.
- **Making a label:** Hearth makes a missing label under its id and then gives it a name; if another label already
  holds that name, Hearth logs a warning and leaves that label off.
- **Coming change:** the house standard (owner labels, 2026-12-11) moves owners from `list_owner_<person>` to
  `owner_<person>`. Until that change lands here, `list_owner_<person>` is what Hearth writes.
