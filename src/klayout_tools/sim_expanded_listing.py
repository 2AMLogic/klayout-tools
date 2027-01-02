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
_MODEL_SEPARATORS = re.compile(r"[\s(),=]+")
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
    elements: list[Element] = field(default_factory=list)
    model_types: dict[str, str] = field(default_factory=dict)
    #: Only NMOS and PMOS cards. An unreadable explicit level stays unknown.
    mos_levels: dict[str, float | None] = field(default_factory=dict)
    #: One bin of each binned family: ``nm`` for ``.model nm.1``.
    bins: dict[str, str] = field(default_factory=dict)


def read(path: str, *, errors: str = "strict") -> Expanded:
    """Collect the numbered device and model cards. Models may follow their
    instances. An unreadable file yields no elements, never a partial list."""
    listing = Expanded()
    last_card = ""
    try:
        with open(path, encoding="utf-8", errors=errors) as handle:
            for line in handle:
                match = _LINE.match(line)
                if match:
                    last_card = match[1]
                    _add_card(listing, last_card)
    except (OSError, UnicodeError):
        return Expanded()
    # ngspice can exit successfully after a short write. The generated deck
    # always ends with a numbered .end, even when the subsequent solve fails.
    return listing if last_card.rstrip().lower() == ".end" else Expanded()


def _add_card(listing: Expanded, card: str) -> None:
    if card.startswith((".", "*")):
        tokens = _MODEL_SEPARATORS.split(card.lower())
        if len(tokens) >= 3 and tokens[0] == ".model":
            _add_model(listing, tokens[1], tokens[2], tokens[3:])
        return
    # The expanded listing retains commas, even between the name and first node.
    fields = card.replace(",", " ").split()
    if not fields:
        return
    name, *rest = fields
    # ngspice converts a polynomial source to e.g. a$poly$e.x1.e1.
    instance = name.lower().removeprefix("a$poly$")
    nested = _HIERARCHICAL.fullmatch(instance)
    path = nested[2] if nested else instance
    positional = list(takewhile(lambda token: "=" not in token, rest))
    listing.elements.append(Element(name[0].lower(), path, positional))


def _mos_level(params: list[str]) -> float | None:
    """Only an omitted level defaults to 1. Accept level=10, level 10 and level,10."""
    if "level" not in params:
        return 1
    try:
        return float(params[params.index("level") + 1])
    except (IndexError, ValueError):
        return None


def _add_model(listing: Expanded, name: str, kind: str, params: list[str]) -> None:
    listing.model_types[name] = kind
    if kind in ("nmos", "pmos"):
        listing.mos_levels[name] = _mos_level(params)
    family, _, number = name.rpartition(".")
    if number.isdigit():
        listing.bins[family] = name
