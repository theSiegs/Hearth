"""A kid's YouTube band (docs/contracts/youtube-band.md): how strict HearthTube filters for them, "younger" or
"older". Set on Hearth's page, sent in the kid's person document (Household.youtube_band). Hearth gives it no other
meaning.
"""

from __future__ import annotations

from typing import Any

from .const import CONF_ROLES, CONF_YOUTUBE_BAND


def prune(options: dict[str, Any]) -> dict[str, Any]:
    """The options with the band dropped for anyone who isn't a kid now: a person who becomes an adult drops theirs,
    and one who becomes a kid again starts at younger."""
    bands = options.get(CONF_YOUTUBE_BAND)
    if not bands:
        return options
    roles = options.get(CONF_ROLES, {})
    kept = {person: band for person, band in bands.items() if roles.get(person) == "kid"}
    if kept == bands:
        return options
    out = {**options, CONF_YOUTUBE_BAND: kept}
    if not kept:
        out.pop(CONF_YOUTUBE_BAND)
    return out
