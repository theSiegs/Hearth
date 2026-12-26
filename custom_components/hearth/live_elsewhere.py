"""A live source's game played on another device (see docs/home-assistant-integration.md, Counting each minute once).

Xbox's now playing follows the person's account, not the console: Minecraft on a tablet or a Switch, signed in to a
Microsoft account, shows there too ("Minecraft for Android", with its `platform`). The tablet and the Switch are
counted by their own sources, so those minutes are one play seen twice. They're timed under a name of their own
(`<reading source>@<family>`) and only what the person's devices of that family don't show yet is added: Family Link
can be an hour behind, and a device Hearth can't see never shows it. As the device's own count catches up, what is
added shrinks by as much.

Pure functions, no Home Assistant.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from .categories import normalize_name
from .counting import DeviceUsage

ANDROID = "android"
SWITCH = "switch"

# The end of a title that names the family, when the sensor has no platform attribute
_TITLE_ENDS = ((" for android", ANDROID), (" for nintendo switch", SWITCH), (" for nintendo switch 2", SWITCH))


def family_of(title: str, platform: object) -> str | None:
    """The other family of devices a live source's title is played on, by its `platform`, else by the title's end;
    None on a console or a PC, or when nothing says (it's counted as the source's own then)."""
    if isinstance(platform, str) and platform.strip():
        said = platform.lower()
        if "android" in said:
            return ANDROID
        return SWITCH if "nintendo" in said else None
    name = " ".join(title.lower().split())
    return next((family for end, family in _TITLE_ENDS if name.endswith(end)), None)


def reading_source(source: str, family: str) -> str:
    return f"{source}@{family}"


def bare_title(title: str) -> str:
    """A played title without the platform in its name: "Minecraft for Android" is "Minecraft"."""
    name = " ".join(title.split())
    for end, _family in _TITLE_ENDS:
        if name.lower().endswith(end):
            return name[: -len(end)]
    return name


def same_name(title: str, app_name: str) -> bool:
    """Whether an app's name is the played title's: the same once cleaned, or the title with a tagline after it
    ("Minecraft: Dream it, Build it!")."""
    wanted, name = normalize_name(bare_title(title)), normalize_name(app_name)
    return bool(wanted) and (name == wanted or name.startswith(f"{wanted} "))


def add_unseen(
    devices: dict[str, DeviceUsage],
    played: Mapping[str, float],
    family: list[str],
    own: str,
    source: str,
    same_game: Callable[[str, str], bool | None],
    group: str | None,
    tvs: Iterable[str] = (),
) -> None:
    """Adds to [devices] (changed in place) what of [played] (a live source's title -> seconds on one family) the
    person's devices of that [family] don't show. [same_game](title, item) says whether an item is that game, None
    when it can't be told (an item with no name): such an item, and a device's time not put on any app, may be the
    game, so it covers the title too. A TV ([tvs]) covers only a game it surely shows. Each second covers one title only.

    What's left goes on the device that shows the game, else the family's only device, else [own] (the source's own
    device), next to what is there."""
    shown = {key: dict(usage.items) for key in (*family, *tvs) if (usage := devices.get(key)) is not None}
    unsure = [key for key in family if key in shown]
    rest = {key: devices[key].rest_s for key in unsure}
    left: dict[str, float] = {}
    place: dict[str, tuple[str, str]] = {}

    def take(pool: dict[str, float], key: str, want: float) -> float:
        taken = min(want, max(0.0, pool[key]))
        pool[key] -= taken
        return want - taken

    # Every title's own item first, so one title never takes another's
    for title, seconds in played.items():
        for key, items in shown.items():
            for item in items:
                if same_game(title, item) is True:
                    place.setdefault(title, (key, item))
                    seconds = take(items, item, seconds)
        left[title] = seconds
    for title, seconds in left.items():
        if title not in place:
            for key in unsure:
                for item in shown[key]:
                    if same_game(title, item) is None:
                        seconds = take(shown[key], item, seconds)
        for key in unsure:
            seconds = take(rest, key, seconds)
        if seconds <= 0:
            continue
        key, item = place.get(title, (family[0] if len(family) == 1 else own, title))
        usage = devices.setdefault(key, DeviceUsage(rest_group=group))
        usage.items[item] = usage.items.get(item, 0.0) + seconds
        usage.total_s += seconds
        usage.sources[source] = usage.sources.get(source, 0.0) + seconds
