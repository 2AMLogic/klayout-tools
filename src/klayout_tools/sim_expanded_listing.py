"""The circuit ngspice prints with `listing expand`, shared by terminal reports
and MOS voltage checks, and the calls above each device from `listing logical`.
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
# The cards before flattening, which keep their line numbers through it.
LOGICAL_FILENAME = "netlist.expanded.logical"
LOGICAL_COMMAND = f"listing logical > {LOGICAL_FILENAME}"
_LINE = re.compile(r"^\s*(\d+)\s*:\s*(\S.*)$")
_MODEL_SEPARATORS = re.compile(r"[\s(),=]+")
# ngspice ends a node at any of these, including "=". The second group tells
# whether one follows, as it does after a parameter's name.
_FIELD = re.compile(r"([^\s(),=]+)[\s(),]*(=?)")
# The leading fields that are nodes even if "=" follows. Values, gains and
# controlling source names are not counted. D, M and Q can have more nodes.
# A coupling K references inductors and has no node terminals of its own.
NODE_COUNTS = {
    "k": 0,
    **dict.fromkeys("bcdfhilrvw", 2),
    **dict.fromkeys("jquz", 3),
    **dict.fromkeys("egmosty", 4),
}


@dataclass(slots=True)
class Element:
    kind: str
    #: As flattened, e.g. ``m.x1.m1``.
    name: str
    line: str
    #: Everything after the name, including parameter names and values.
    fields: list[str]
    #: The fields before the first parameter.
    positional: list[str]


@dataclass
class Hierarchy:
    """The ``.subckt`` scopes and X calls. A dot can separate two calls or be
    part of a name, so a flattened name alone does not tell them apart."""

    #: Line number to a device's own name and the ``.subckt`` holding it.
    devices: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: ``.subckt`` to the names of its calls and the scopes they appear in.
    calls: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    #: Every ``.subckt`` defined inside another.
    nested: set[str] = field(default_factory=set)
    _known: dict[tuple[str, str, str], set[tuple[str, ...]]] = field(
        default_factory=dict
    )

    def paths(self, element: Element) -> list[str]:
        """The enclosing calls from the outermost, then the device itself.
        Empty unless there is exactly one way to read the name."""
        name, scope = self.devices.get(element.line, ("", ""))
        if not scope:
            return [name] if name == element.name else []
        kind, _, rest = element.name.partition(".")
        if not rest.endswith(f".{name}"):
            return []
        key = (kind, rest.removesuffix(f".{name}"), scope)
        if key not in self._known:
            self._known[key] = self._chains(*key)
        if len(self._known[key]) != 1:
            return []
        (chain,) = self._known[key]
        parts = (*chain, name)
        return [".".join(parts[: i + 1]) for i in range(len(parts))]

    def _chains(self, kind: str, parent: str, scope: str) -> set[tuple[str, ...]]:
        if not scope:
            return set() if parent else {()}
        found = set()
        parts = parent.split(".")
        for i in range(len(parts)):
            call = ".".join(parts[i:])
            above = [parts[:i]]
            # ngspice flattens a nested definition first and then prefixes the
            # kind again: r.x1.r.x2.r1 is r1 in x2 in x1.
            if scope in self.nested and parts[:i][-1:] == [kind]:
                above.append(parts[: i - 1])
            for outer in self.calls.get(scope, {}).get(call, ()):
                for rest in above:
                    chains = self._chains(kind, ".".join(rest), outer)
                    found |= {(*chain, call) for chain in chains}
        return found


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
    #: Read separately, and only for terminal reports.
    hierarchy: Hierarchy = field(default_factory=Hierarchy)


def _cards(path: str, errors: str) -> list[tuple[str, str]]:
    """The numbered cards of a listing, or none if it is not complete."""
    try:
        with open(path, encoding="utf-8", errors=errors) as handle:
            cards = [(m[1], m[2]) for m in map(_LINE.match, handle) if m]
    except (OSError, UnicodeError):
        return []
    # ngspice can exit successfully after a short write. The generated deck
    # always ends with a numbered .end, even when the subsequent solve fails.
    return cards if cards and cards[-1][1].rstrip().lower() == ".end" else []


def read(path: str, *, errors: str = "strict") -> Expanded:
    """Collect the numbered device and model cards. Models may follow their
    instances. An unreadable file yields no elements, never a partial list."""
    listing = Expanded()
    for line, card in _cards(path, errors):
        _add_card(listing, line, card)
    return listing


def read_hierarchy(path: str) -> Hierarchy:
    """An unreadable file yields a hierarchy that locates no device."""
    hierarchy = Hierarchy()
    scopes = [""]
    definitions: set[str] = set()
    calls: list[tuple[str, list[str], str]] = []
    for line, card in _cards(path, "strict"):
        name, *fields = [token for token, _ in _FIELD.findall(card.lower())] or [""]
        if name == ".subckt" and fields:
            definitions.add(fields[0])
            if scopes[-1]:
                hierarchy.nested.add(fields[0])
            scopes.append(fields[0])
        elif name == ".ends" and len(scopes) > 1:
            scopes.pop()
        elif name.startswith("x"):
            calls.append((name, fields, scopes[-1]))
        elif not name.startswith("."):
            hierarchy.devices[line] = (name, scopes[-1])
    for name, fields, scope in calls:
        # Only parameter values follow the definition. A net can share its name.
        target = next((f for f in reversed(fields) if f in definitions), "")
        hierarchy.calls.setdefault(target, {}).setdefault(name, set()).add(scope)
    return hierarchy


def _add_card(listing: Expanded, line: str, card: str) -> None:
    if card.startswith((".", "*")):
        tokens = _MODEL_SEPARATORS.split(card.lower())
        if len(tokens) >= 3 and tokens[0] == ".model":
            _add_model(listing, tokens[1], tokens[2], tokens[3:])
        return
    matches = _FIELD.findall(card)
    if not matches:
        return
    name, *fields = [token for token, _ in matches]
    kind = name[0].lower()
    listing.has_device_cards = True
    # ngspice lists but ignores a passive without anything after its two nodes.
    if kind in "rcl" and len(fields) < 3:
        return
    # An XSPICE A card has no parameters, only ports and the model.
    nodes = len(fields) if kind == "a" else NODE_COUNTS.get(kind, 0)
    rest = takewhile(lambda match: not match[1], matches[1 + nodes :])
    positional = fields[:nodes] + [token for token, _ in rest]
    # ngspice converts a polynomial source to e.g. a$poly$e.x1.e1.
    instance = name.lower().removeprefix("a$poly$")
    listing.elements.append(Element(kind, instance, line, fields, positional))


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
