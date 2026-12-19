# Hearth's WebSocket commands

Owner: Hearth. Every command is `hearth/...` on Home Assistant's WebSocket API, with the caller's own Home Assistant
sign-in. This page says which commands other projects may call and who may call each one. Fields and answers are in
the linked pages; the code is the last word (`websocket.py`, `panel.py`, `todo_ws.py`, `weekly_ws.py`,
`client_settings_ws.py`, `glint_api.py`).

"Adults" means an administrator or a user whose person is an adult on Hearth's page (`auth.ws_adults_only`).

## Stable: other projects may call these

| Command | Who may call | Used by | Details |
| --- | --- | --- | --- |
| `hearth/household`, `hearth/household/subscribe` | adults (pairing codes only for administrators) | Glint, Hearth's page | [time-model.md](time-model.md), [home-assistant-integration.md, Household summary](../home-assistant-integration.md#household-summary) |
| `hearth/me`, `hearth/me/subscribe` | any signed-in user, about their own person | Glint | [device-api.md](device-api.md) |
| `hearth/ask` | any signed-in user, for their own person | Glint | [home-assistant-integration.md, Ask for more](../home-assistant-integration.md#ask-for-more) |
| `hearth/approvals/answer` | adults | Glint | [home-assistant-integration.md, Approvals](../home-assistant-integration.md#approvals) |
| `hearth/pairing` | administrators (any waiting device); other adults only their own phone, with its code | Glint, Hearth's page | [device-api.md](device-api.md) |
| `hearth/config` | adults | Glint, Hearth's page | [home-assistant-integration.md](../home-assistant-integration.md): each section names the key it adds (`app_blocks`, `app_limits`, `app_links`, `capabilities`, `parental_controls`) |
| `hearth/client_settings/{list,get,set,delete,subscribe}` | by scope, as the page says | Glint | [client-settings.md](client-settings.md) |
| `hearth/todo/list {person}` | adults | Glint | below |
| `hearth/todo/check {item, done}` | adults | Glint | below |
| `hearth/todo/task/save {person, title, description?, repeat?, due_time?, due_date?, reward?, task_id?}` | adults | Glint | below |
| `hearth/todo/task/delete {task_id}` | adults | Glint | below |

**To-do commands** (`todo_ws.py`). `todo/list` answers one kid's tasks, today's items, recent ledger entries,
balance and chore minutes today, plus the daily caps. `todo/check` ticks or unticks an item; a tick grants its reward as
the kid's own tick would, and the answer's `granted` is the reward's ledger key or null. `task/save` makes a task, or
changes it when `task_id` is given: `repeat` is `{kind, days?, n?, start?}`, `reward` is null, `{pool, minutes}` or
`{cents}` (1 to 10000). `task/delete` removes a task. Errors come back as WebSocket errors with Hearth's code
(`not_set_up` when Hearth isn't loaded). Glint's consumer side is its `docs/contracts/glint-hearth-ha.md`.

## Hearth's own page only

These serve Hearth's own page in Home Assistant and may change with it. Other projects must not call them.

- Adults: `hearth/config/set`, `hearth/apps/category`, `hearth/budget`, `hearth/parent_pin`,
  `hearth/nintendo/{bonus,bonus_cancel,apps,app_allowed,let_play}`, `hearth/outside/answer`,
  `hearth/todo/{give,undo,money,caps}`, `hearth/schedule/{get,set,copy,undo,today,resume,mode,mode/remove,bedtime,sync,sync/start,sync/offer}`.
- Administrators: `hearth/client_settings/clear`.
- Adults, for Hearth's page: `hearth/activity`, and the Glint agents' `hearth/glint/{phones,bell,forget}`
  ([home-assistant-integration.md, Glint agents](../home-assistant-integration.md#glint-agents)).
