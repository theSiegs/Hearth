# Words Hearth's services use

One word for each thing, used for every new field. Older words keep working (no service or field was renamed); the
shared pieces in `custom_components/hearth/service_words.py` take them.

| Word | What it is | Also taken as |
| --- | --- | --- |
| **daily time** | a kid's All screen time for the day (the `all` group) | |
| **category** | one of the household's kinds of apps (Video, Games, Messaging...), with its own limit; the settings call it a pool | `group` where a service says `category`, and `category` where it says `group` |
| **limit** | the minutes a category or daily time allows today (`raise_cap` changes it until a time) | `cap` |
| **bonus time** | minutes added today (`add_time`), spent anywhere or only in one category | |
| **person / people** | a person entity id, or a list of them | a service that takes one `person` takes `people` with exactly one; one that takes `people` takes a `person` |
| **device target id** | one device of a person's: `hearth:<id>`, `fl:<id>`, `fs:xbox`, `nintendo:<entity>` (`device`) | |
| **id / ids** | what an answer gives to undo or end just that change; `ids` is always a list | `id` (a string or a list) stays next to it |

Sending both words of a pair with different values is refused.

## Deprecated

Older names that still work. Each logs one warning per Home Assistant run when called, so they can be retired once
nothing calls them:

| Older name | Use instead |
| --- | --- |
| `hearth.add_bonus` | `hearth.add_time` (it takes `device` too), or `hearth.raise_cap` for a category's limit |
| `hearth.remove_bonus` | `hearth.remove_time` |
| `days: weekday` / `weekend` (`set_budget`) | `school_days` / `other_days` |
| the assistant tool `hearth_raise_limit` | the same act as `hearth.raise_cap` (the tool keeps its name) |
