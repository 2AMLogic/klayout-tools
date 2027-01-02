"""The circuit ngspice prints with `listing expand`, shared by terminal reports
and MOS voltage checks. No subcircuit or node binding is done here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import takewhile

# Relative to the corner directory. ngspice lower-cases a redirect target and
# splits it on spaces. The `netlist.expanded.` prefix is one
# `sim_staging_data` refuses for a `filesource` data file, which would
# otherwise be linked here and read back as the listing's text.
FILENAME = "netlist.expanded.listing"
COMMAND = f"listing expand > {FILENAME}"
_LINE = re.compile(r"^\s*\d+\s*:\s*(\S.*)$")
_LEVEL = re.compile(r"(?<![\w.])level\s*=\s*(\d+(?:\.\d*)?(?:e[+-]?\d+)?)", re.I)
# r.x1.r1 is r1 of call x1: the device's letter, the calls down to it, each
# starting with x, and its own name. A top-level r.foo is just named that.
_HIERARCHICAL = re.compile(r"([a-z])\.(x.*\.\1.*)")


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
    #: The numeric ``level`` of each model card that has one.
    model_levels: dict[str, float] = field(default_factory=dict)
    #: One bin of each binned family: ``nm`` for ``.model nm.1``.
    bins: dict[str, str] = field(default_factory=dict)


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
            _add_model(listing, tokens[1].lower(), tokens[2].lower(), card)
        return
    name, *rest = card.split()
    # ngspice converts a polynomial source to e.g. a$poly$e.x1.e1.
    instance = name.lower().removeprefix("a$poly$")
    nested = _HIERARCHICAL.fullmatch(instance)
    path = nested[2] if nested else instance
    positional = list(takewhile(lambda token: "=" not in token, rest))
    listing.elements.append(Element(name[0].lower(), path, positional))


def _add_model(listing: Expanded, name: str, kind: str, card: str) -> None:
    listing.model_types[name] = kind
    if level := _LEVEL.search(card):
        listing.model_levels[name] = float(level[1])
    family, _, number = name.rpartition(".")
    if number.isdigit():
        listing.bins[family] = name
