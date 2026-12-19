"""One set of words across Hearth's services (docs/glossary.md), without renaming any.

Shared pieces run before a service's schema (words):
- a service that takes one `person` also takes `people` with exactly one person; one that takes `people` also takes
  a `person` (as a list of one);
- a service that takes a `group` also takes `category`, and one that takes a `category` also takes `group` (the same
  thing: one of the household's categories, called a pool in the settings).
Sending both words with different values is refused.

Answers with an `id` also carry `ids`, always a list (with_ids). The older service names (DEPRECATED) still work
and log once per run when called, so they can be retired on evidence.
"""

from __future__ import annotations

from collections.abc import Callable
import inspect
import logging
from typing import Any

import voluptuous as vol

_LOGGER = logging.getLogger(__name__)

# Older service names: what to use instead
DEPRECATED = {
    "add_bonus": "add_time (or raise_cap for a category's limit); add_time takes device too",
    "remove_bonus": "remove_time",
}
_LOGGED: set[str] = set()


def words(*, person: str | None = None, what: str | None = None) -> Callable[[Any], Any]:
    """A validator for before a schema: [person] is the service's own word ("person" or "people"), [what] its own
    word for a category ("group" or "category"); the other word of each is taken for it."""

    def fold(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        out = dict(value)
        if person == "person" and "people" in out:
            given = out.pop("people")
            given = given if isinstance(given, list) else [given]
            if len(given) != 1:
                raise vol.Invalid("This takes one person: send person", path=["people"])
            _put(out, "person", given[0])
        elif person == "people" and "person" in out:
            given = out.pop("person")
            _put(out, "people", given if isinstance(given, list) else [given])
        other = {"group": "category", "category": "group"}.get(what or "")
        if other and other in out:
            _put(out, what, out.pop(other))
        return out

    return fold


def _put(out: dict[str, Any], field: str, value: Any) -> None:
    if field in out and out[field] != value:
        raise vol.Invalid(f"Two words for {field} disagree: send one", path=[field])
    out[field] = value


def with_ids(answer: Any) -> Any:
    """[answer] with `ids` (a list) next to its `id` (a string or a list)."""
    if isinstance(answer, dict) and "id" in answer and "ids" not in answer:
        given = answer["id"]
        answer["ids"] = list(given) if isinstance(given, (list, tuple)) else [given]
    return answer


def answered(name: str, handler: Callable[..., Any]) -> Callable[..., Any]:
    """[handler] whose answer carries ids too, and which logs once when [name] is an older service name."""

    async def run(call: Any) -> Any:
        if name in DEPRECATED and name not in _LOGGED:
            _LOGGED.add(name)
            _LOGGER.warning("hearth.%s is an older name: use %s (it keeps working)", name, DEPRECATED[name])
        result = handler(call)
        if inspect.isawaitable(result):
            result = await result
        return with_ids(result)

    run.__name__ = getattr(handler, "__name__", name)
    return run
