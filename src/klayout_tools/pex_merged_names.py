"""Names of the nodes and cards the merged runset leg adds (issue #11075).

SPICE reads both case-insensitively but keeps them apart: a node may be
spelled like a device, and a device name only has to differ from the other
cards of its own subcircuit.
"""

from __future__ import annotations

from collections.abc import Sequence


def fresh_name(preferred: str, used: set[str]) -> str:
    """Reserve ``preferred``, or its first free ``_<n>`` suffix, in ``used``."""
    name = preferred
    index = 1
    while name.casefold() in used:
        name = f"{preferred}_{index}"
        index += 1
    used.add(name.casefold())
    return name


def instance_names(body: Sequence[str]) -> set[str]:
    """The case-folded instance names in one subcircuit's ``body`` lines."""
    return {
        words[0].casefold()
        for line in body
        if (words := line.split()) and words[0][0] not in "*+."
    }
