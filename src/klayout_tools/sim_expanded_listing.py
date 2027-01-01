"""The circuit ngspice prints with `listing expand`, shared by terminal reports
and MOS voltage checks. No subcircuit or node binding is done here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import takewhile

# ngspice lower-cases a redirect target and splits it on spaces. Keep the
# existing voltage check's basename, relative to the corner directory.
FILENAME = "terminal_voltage.listing"
COMMAND = f"listing expand > {FILENAME}"
_LINE = re.compile(r"^\s*\d+\s*:\s*(\S.*)$")


@dataclass(slots=True)
class Element:
    kind: str
    path: str
    positional: list[str]


@dataclass
class Expanded:
    has_cards: bool = False
    elements: list[Element] = field(default_factory=list)
    model_types: dict[str, str] = field(default_factory=dict)


def read(path: str, *, errors: str = "strict") -> Expanded:
    """Collect the numbered device and model cards. Models may follow their
    instances. An unreadable file yields no elements, never a partial list."""
    listing = Expanded()
    try:
        with open(path, encoding="utf-8", errors=errors) as handle:
            for line in handle:
                match = _LINE.match(line)
                if match:
                    listing.has_cards = True
                    _add_card(listing, match[1])
    except (OSError, UnicodeError):
        return Expanded()
    return listing


def _add_card(listing: Expanded, card: str) -> None:
    if card.startswith((".", "*")):
        tokens = card.replace("(", " ").split()
        if len(tokens) >= 3 and tokens[0].lower() == ".model":
            listing.model_types[tokens[1].lower()] = tokens[2].lower()
        return
    name, *rest = card.split()
    # m.x1.m1 is device m1 of x1. A top-level m1 has no type prefix.
    # ngspice converts a polynomial source to e.g. a$poly$e.x1.e1.
    instance = name.lower().removeprefix("a$poly$")
    path = instance[2:] if instance[1:2] == "." else instance
    positional = list(takewhile(lambda token: "=" not in token, rest))
    listing.elements.append(Element(name[0].lower(), path, positional))
