"""Each kid's to-do list (todos.py) as a Home Assistant to-do entity, todo.hearth_<kid>: the to-do card on a tablet,
Assist's list intents and todo.item_completed triggers.

What a change may do depends on who makes it (the context's user, todos.async_actor): an adult anything; the kid ticks
and unticks their items and adds, changes and removes their own; a sibling nothing; anyone else (a shared screen's user,
voice, an automation) ticks without a reward. See the design's table "What each to-do operation does, by caller"."""

from __future__ import annotations

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_entity_registry_updated_event

from . import HearthConfigEntry
from .entity import HearthPersonEntity
from .hub import HearthHub
from . import list_labels
from .owner_labels import owner_label_id
from .todos import Actor, async_actor, todo_entity_id


async def async_setup_entry(
    hass: HomeAssistant, entry: HearthConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    async_add_entities(KidTodo(hub, person) for person in hub.household.todos.kids())


class KidTodo(HearthPersonEntity, TodoListEntity):
    """"Alex's to-do": today's items of Alex's tasks and Alex's open one-off tasks; uids are occurrence ids."""

    _attr_has_entity_name = False
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
        | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
        # The card sends a timed item's due time back with every tick
        | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
    )

    def __init__(self, hub: HearthHub, person: str) -> None:
        super().__init__(hub, person, "todo")
        self._attr_name = f"{hub.household.person_name(person)}'s to-do"
        # Not on the person's device: the To-do panel lists it by this name alone
        self._attr_device_info = None
        self.entity_id = todo_entity_id(person)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._label()
        # A hand edit of its list labels (or one deleted) is put back
        self.async_on_remove(
            async_track_entity_registry_updated_event(self.hass, self.entity_id, self._registry_changed)
        )
        self.async_on_remove(self.hass.bus.async_listen(lr.EVENT_LABEL_REGISTRY_UPDATED, self._label_changed))

    @callback
    def _label(self) -> None:
        list_labels.apply(self.hass, self.entity_id, self.person, self.hub.household.person_name(self.person))

    @callback
    def _registry_changed(self, event: Event) -> None:
        if event.data.get("action") == "update" and "labels" in event.data.get("changes", {}):
            self._label()

    @callback
    def _label_changed(self, event: Event) -> None:
        removed = str(event.data.get("label_id", ""))
        if event.data.get("action") == "remove" and (
            removed.startswith(list_labels.PREFIX) or removed == owner_label_id(self.person)
        ):
            self._label()

    @property
    def book(self):
        return self.hub.household.todos

    @property
    def todo_items(self) -> list[TodoItem]:
        return [
            TodoItem(
                uid=occ.id,
                summary=self.book.summary_of(occ.task),
                status=TodoItemStatus.COMPLETED if occ.done is not None else TodoItemStatus.NEEDS_ACTION,
                due=occ.due,
                description=occ.task.get("description"),
            )
            for occ in self.book.items(self.person)
        ]

    async def _actor(self) -> Actor:
        user_id = self._context.user_id if self._context is not None else None
        return await async_actor(self.hass, self.hub, user_id, "todo")

    async def async_create_todo_item(self, item: TodoItem) -> None:
        self.book.add_item(self.person, item.summary or "", await self._actor(), item.description, item.due)

    async def async_update_todo_item(self, item: TodoItem) -> None:
        self.book.edit_item(
            item.uid or "",
            self.person,
            await self._actor(),
            summary=item.summary,
            description=item.description or "",
            due=item.due,
            done=None if item.status is None else item.status == TodoItemStatus.COMPLETED,
        )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        self.book.delete_items(self.person, uids, await self._actor())
