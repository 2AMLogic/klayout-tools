"""The circuit ngspice prints with `listing expand`, shared by terminal reports
and MOS voltage checks. No subcircuit or node binding is done here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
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
# In r.x1.r1.copy the first .r starts the primitive name. Everything after
# that belongs to the same device, even more dots. Top-level r.foo stays whole.
_HIERARCHICAL = re.compile(r"([a-z])\.((x.*?)\.\1.*)")


@dataclass(slots=True)
class Element:
    kind: str
    path: str
    parent: str
    positional: list[str]

    def selectors(self) -> Iterator[str]:
        """The exact device name and its enclosing X calls, innermost first."""
        yield self.path
        parent = self.parent
        while parent:
            yield parent
            parent = parent.rpartition(".x")[0]


@dataclass
class Expanded:
    elements: list[Element] = field(default_factory=list)
    # A complete listing can consist entirely of cards ngspice ignored.
    has_device_cards: bool = False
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
    kind = name[0].lower()
    listing.has_device_cards = True
    # ngspice lists but ignores a passive without anything after its two
    # nodes. Check before dropping assignments, since r=1k is a valid value.
    if kind in "rcl" and len(rest) < 3:
        return
    # ngspice converts a polynomial source to e.g. a$poly$e.x1.e1.
    instance = name.lower().removeprefix("a$poly$")
    nested = _HIERARCHICAL.fullmatch(instance)
    path, parent = (nested[2], nested[3]) if nested else (instance, "")
    positional = list(takewhile(lambda token: "=" not in token, rest))
    listing.elements.append(Element(kind, path, parent, positional))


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
    if kind not in ("nmos", "pmos"):
        return
    listing.mos_levels[name] = _mos_level(params)
    family, _, number = name.rpartition(".")
    if number.isdigit():
        listing.bins[family] = name
