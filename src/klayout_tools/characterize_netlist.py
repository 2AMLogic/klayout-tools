"""Classify the shared ``.GLOBAL`` nodes in a characterization deck (#12337).

Follow voltage sources and hard resistors through instance port bindings to
find nodes held by the testbench rails. Only add a 0 V tie when every DC path
out of the group is a high-resistance anchor to ground and only 0 V sources
join its nodes. A device with unknown drive, an unresolved instance or an
unread model file leaves the circuit intact and produces a warning.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ._spice_number import parse as parse_spice_number
from ._spice_tokens import spice_nodes, split_spice_tokens
from .characterize_netlist_reader import ModelInputs, Netlist, positional

#: A resistor to ground at or below this holds the node: a 1 ohm tie still
#: reproduces the source-tied leakage to within a fraction of a pW, and
#: ``klt extract --substrate-tie-ohms 0`` writes 1 mohm.
HARD_TIE_MAX_OHM = 1.0

#: A resistor to ground at or above this is a DC anchor only. Equal to
#: ``klt extract``'s default substrate tie
#: (``extract_base.SUBSTRATE_DC_TIE_RESISTANCE_OHM``).
DC_ANCHOR_MIN_OHM = 1e12

#: ngspice's two spellings of the ground node.
_GROUND = frozenset({"0", "gnd"})

#: Global names the testbench itself drives (its ground and ``Vdd`` rail).
_DECK_DRIVEN = _GROUND | {"vdd"}

#: Element letters whose first two nodes a voltage source fixes.
_VOLTAGE_SOURCES = frozenset("veh")

#: Nodes the testbench holds at a fixed potential: ground and its supply rail.
_FIXED = frozenset({"0", "vdd"})

#: Prefix of the node on a signal terminal of the cell, which the testbench
#: drives or loads. No netlist token holds a control character.
_TERMINAL = "\x1e"


@dataclass(frozen=True)
class GlobalNodes:
    """The cell netlist's ``.GLOBAL`` nodes that no source or hard tie holds."""

    #: Nodes every generated deck ties to ground with a 0 V source.
    tie: tuple[str, ...] = ()
    #: ``(node, why)`` for nodes left floating, to be warned about.
    floating: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _Branch:
    """A two-terminal element that can carry DC into a node."""

    a: str
    b: str
    ohm: float | None  # 0 for a voltage source, None when it cannot be told
    name: str
    offset: bool = False  # a source that is not known to be 0 V

    @property
    def stiff(self) -> bool:
        return self.ohm is not None and self.ohm <= HARD_TIE_MAX_OHM


def _number(text: str) -> float | None:
    """A value that is a plain number, whether or not it is braced or quoted."""
    return parse_spice_number(text.strip("{}'\""))


def _resistance(tokens: list[str]) -> float | None:
    """A resistor card's effective DC value, ``value * scale / m``; ``None``
    when that cannot be told: a model-based or expression-valued resistor, an
    unknown multiplier, or a temperature coefficient."""
    ohm: float | None = None
    scale = multiplier = 1.0
    for token in tokens[3:]:
        name, separator, value = token.partition("=")
        name = name.lower() if separator else ""
        number = _number(value if separator else token)
        if name in ("", "r", "resistance"):
            ohm = number if ohm is None else ohm
        elif name in ("m", "scale"):
            if number is None or number <= 0:
                return None
            if name == "m":
                multiplier = number
            else:
                scale = number
        elif name in ("tc", "tc1", "tc2", "tce") and number != 0:
            return None
    return None if ohm is None or ohm < 0 else ohm * scale / multiplier


def _multiplied(card: str) -> bool:
    """Does an ``X`` card carry a multiplier other than 1? ngspice pushes it
    onto the devices inside, by precedence rules this reader does not model."""
    for token in split_spice_tokens(card):
        name, separator, value = token.partition("=")
        if separator and name.lower() == "m" and _number(value) != 1:
            return True
    return False


def _element_tokens(card: str) -> list[str]:
    """Unpack node lists without splitting the expressions following them."""
    name, *fields = split_spice_tokens(card)
    if name[0].lower() == "x":
        args = positional(fields)
        return [name, *spice_nodes(args[:-1]), *args[-1:]]
    # Sources and passives take two output nodes before their value/model.
    # ngspice accepts (a b), (a) (b), and comma separators in this position.
    pins: list[str] = []
    for index, token in enumerate(fields):
        pins.extend(spice_nodes([token]))
        if len(pins) >= 2:
            return [name, *pins, *fields[index + 1 :]]
    return [name, *pins]


def _is_source(tokens: list[str]) -> bool:
    letter = tokens[0][0].lower()
    if letter == "b":
        return any(token.lower().startswith("v=") for token in tokens[3:])
    return letter in _VOLTAGE_SOURCES


def _constant_volts(tokens: list[str]) -> float | None:
    """A ``V`` card's plain DC value, ``None`` for any other source."""
    if tokens[0][0].lower() != "v":
        return None
    values = [token.lower() for token in tokens[3:]]
    if not values:
        return 0.0
    if values[0] == "dc":
        values = values[1:]
    if len(values) != 1:
        return None
    return parse_spice_number(values[0].removeprefix("dc="))


def _may_drive_below_ground(tokens: list[str], node: Callable[[str], str]) -> bool:
    """Can this source put an NMOS channel below a grounded substrate?"""
    letter = tokens[0][0].lower()
    if letter != "v":
        return letter in "befghi"  # A current or controlled source can do so.
    dc = _constant_volts(tokens)
    if dc is None:
        return True
    if dc == 0:
        return False
    # A constant source with its lower-potential pin grounded is nonnegative.
    lower_pin = tokens[2] if dc > 0 else tokens[1]
    return node(lower_pin) != "0"


@dataclass
class _Deck:
    """The flattened circuit a deck holds around one instance of the cell."""

    netlist: Netlist
    branches: list[_Branch] = field(default_factory=list)
    used: set[str] = field(default_factory=set)  # global names on any card

    # Node -> element whose DC drive depends on a condition or device model.
    uncertain: dict[str, str] = field(default_factory=dict)
    nmos_bulks: dict[str, str] = field(default_factory=dict)
    possible_negative_supply: str | None = None
    unresolved: set[str] = field(default_factory=set)

    def expand(
        self,
        name: str,
        prefix: str = "",
        binding: dict[str, str] | None = None,
        conditional: bool = False,
        parents: frozenset[str] = frozenset(),
        scaled: bool = False,
    ) -> None:
        """Add ``name``'s cards, its ports bound to the nodes in ``binding``."""
        definition = self.netlist.definitions[name]
        bound = binding or {}

        def node(token: str) -> str:
            # As ngspice translates: ground and globals win over a port name.
            key = token.lower()
            if key in _GROUND:
                return "0"
            if key in self.netlist.declared:
                return key
            return bound.get(key, prefix + key)

        for card, in_if in definition.cards:
            tokens = _element_tokens(card)
            unsure = conditional or in_if or definition.redefined
            words = {token.lower() for token in tokens[1:]}
            self.used |= words & self.netlist.declared.keys()
            letter = tokens[0][0].lower()
            if letter == "x":
                self._instance(
                    tokens[1:],
                    f"{prefix}{tokens[0].lower()}\x1f",
                    node,
                    unsure,
                    parents | {name},
                    scaled or _multiplied(card),
                )
            else:
                if _may_drive_below_ground(tokens, node):
                    self.possible_negative_supply = tokens[0]
                self._element(tokens, node, unsure, scaled)

    def _element(
        self,
        tokens: list[str],
        node: Callable[[str], str],
        conditional: bool,
        scaled: bool,
    ) -> None:
        """Record a known DC branch, or the pins an uncertain device can drive."""
        letter = tokens[0][0].lower()
        if letter in "ck":
            return  # Capacitors and mutual inductance add no DC branch.
        pins = tokens[1:3]
        if len(pins) == 2 and (letter == "r" or _is_source(tokens)):
            if not conditional:
                ohm: float | None = 0.0
                offset = False
                if letter == "r":
                    ohm = None if scaled else _resistance(tokens)
                else:
                    offset = _constant_volts(tokens) != 0
                self.branches.append(
                    _Branch(node(pins[0]), node(pins[1]), ohm, tokens[0], offset)
                )
                return
            why = f"whether `{tokens[0]}` is active cannot be told"
        else:
            if letter in "djlmnoqtuz":
                # Multi-terminal primitive or semiconductor. Its model
                # determines which of its positional pins conduct.
                pins = self._device_pins(tokens, node)
            elif letter not in "bfgisw":
                # Code models, for example, group pins in expressions such as
                # %vd([a b]). Recognize a named global even inside a group,
                # while treating the device's direction and drive as unknown.
                ports = " ".join(tokens[1:]).lower()
                for key in self.netlist.declared:
                    if re.search(
                        rf"(?:^|[\s(\[,~]){re.escape(key)}(?:$|[\s)\],])", ports
                    ):
                        self.used.add(key)
                self.unresolved.add(f"device `{tokens[0]}`")
                return
            # Switches and current sources conduct on their output pair.
            why = f"the DC drive through `{tokens[0]}` cannot be told from the netlist"
        for pin in pins:
            self.uncertain.setdefault(node(pin), why)

    def _device_pins(self, tokens: list[str], node: Callable[[str], str]) -> list[str]:
        """Pins that could carry a DC bias into the substrate."""
        fields = spice_nodes(positional(tokens[1:]))
        if tokens[0][0].lower() != "m" or len(fields) != 5:
            return fields
        drain, _gate, source, bulk, model = fields
        model = model.lower()
        if model in self.netlist.nmos_models and model not in self.netlist.other_models:
            # The substrate biases an NMOS body. Its channel can drive a net
            # through drain/source, including when either is shorted to bulk.
            self.nmos_bulks.setdefault(node(bulk), tokens[0])
            return [drain, source]
        return [drain, source, bulk]

    def _instance(
        self,
        positional: list[str],
        prefix: str,
        node: Callable[[str], str],
        conditional: bool,
        parents: frozenset[str],
        scaled: bool,
    ) -> None:
        """Expand one ``X`` card: ``positional`` is its actuals, then the name."""
        if not positional:
            return
        *actuals, callee = positional
        callee = callee.lower()
        definition = self.netlist.definitions.get(callee)
        if definition is None or callee in parents:
            # Its body can reference a global even without an explicit port.
            self.unresolved.add(f"subcircuit `{callee}`")
            return
        binding = dict(zip(definition.ports, map(node, actuals), strict=False))
        if len(actuals) != len(definition.ports) or definition.redefined:
            self.unresolved.add(f"subcircuit `{callee}`")
            conditional = True
        self.expand(callee, prefix, binding, conditional, parents, scaled)

    def joined(self, node: str) -> set[str]:
        """The nodes sources and hard resistors make one with ``node``."""
        links: dict[str, list[str]] = {}
        for branch in self.branches:
            if branch.stiff:
                links.setdefault(branch.a, []).append(branch.b)
                links.setdefault(branch.b, []).append(branch.a)
        found, pending = {node}, [node]
        while pending:
            for other in links.get(pending.pop(), ()):
                if other not in found:
                    found.add(other)
                    pending.append(other)
        return found


def _classify(node: str, deck: _Deck) -> tuple[str, str]:
    """``(verdict, why)`` for one global node (lowercased), the verdict being
    ``"held"``, ``"tie"`` or ``"floating"``."""
    group = deck.joined(node)
    if group & _FIXED:
        return "held", ""
    if any(member.startswith(_TERMINAL) for member in group):
        return "floating", "it is shorted to a signal terminal of the cell"
    for pin, why in deck.uncertain.items():
        if pin in group:
            return "floating", why
    if deck.unresolved:
        names = ", ".join(sorted(deck.unresolved))
        return "floating", f"the connections of {names} cannot be told"
    if deck.netlist.unread:
        files = ", ".join(deck.netlist.unread)
        return "floating", f"an include could not be read ({files}) and may drive it"
    return _resistive_bias(deck, node, group)


def _tie_hazard(deck: _Deck, group: set[str]) -> str | None:
    """Why grounding one of the anchored nodes would still change the circuit."""
    if deck.possible_negative_supply and group.intersection(deck.nmos_bulks):
        return (
            f"source `{deck.possible_negative_supply}` may forward-bias "
            "an NMOS body junction if the substrate is grounded"
        )
    # Grounding one side of an offset moves the other. Which side the anchor
    # holds is not told apart here, so neither is grounded.
    for branch in deck.branches:
        if branch.offset and branch.a in group:
            return (
                f"source `{branch.name}` is not a plain 0 V source, so which "
                "of the nodes it joins should be grounded cannot be told"
            )
    return None


def _resistive_bias(deck: _Deck, node: str, group: set[str]) -> tuple[str, str]:
    """Assess every branch leaving the joined nodes before offering a tie."""
    ground: list[float] = []
    for branch in deck.branches:
        if (branch.a in group) == (branch.b in group):
            continue
        if "0" not in (branch.a, branch.b):
            value = "" if branch.ohm is None else f" ({branch.ohm:g} ohm)"
            return (
                "floating",
                f"resistor `{branch.name}`{value} connects to a non-ground node",
            )
        if branch.ohm is None:
            return (
                "floating",
                f"the resistance of `{branch.name}` to ground is not a known number",
            )
        ground.append(branch.ohm)
    if ground:
        lowest = min(ground)
        if lowest < DC_ANCHOR_MIN_OHM:
            return "floating", f"its smallest resistor to ground is {lowest:g} ohm"
        hazard = _tie_hazard(deck, group)
        return ("floating", hazard) if hazard else ("tie", "")
    if any(b.a in group for b in deck.branches):
        return (
            "floating",
            "its connected voltage sources or resistors have no path to a rail",
        )
    if node in deck.nmos_bulks:
        return (
            "floating",
            f"the bulk of `{deck.nmos_bulks[node]}` has no DC bias connection",
        )
    name = deck.netlist.declared[node]
    return "floating", (
        "no DC bias connection was found. For a ground substrate, append "
        f"`Vtie {name} 0 0` to the cell netlist or re-extract with "
        "`klt extract --substrate-tie-ohms 0`. For a supply, connect its source"
    )


def resolve_global_nodes(
    netlist_path: str,
    subckt: str,
    rails: dict[str, str],
    models: ModelInputs | None = None,
) -> GlobalNodes:
    """Classify every ``.GLOBAL`` node that instantiating ``subckt`` from
    ``netlist_path`` brings into a deck. ``rails`` maps each power terminal of
    the cell to the testbench net (``vdd`` or ``0``) it is bound to."""
    netlist = Netlist()
    netlist.read(netlist_path, [])
    if models is not None:
        netlist.include_models(models.netlist)
    # The request's model and parameter files can declare globals too.
    declared = {
        key: name for key, name in netlist.declared.items() if key not in _DECK_DRIVEN
    }
    if not declared:
        return GlobalNodes()
    deck = _Deck(netlist)
    deck.expand("")
    bound = {terminal.lower(): net for terminal, net in rails.items()}
    cell = netlist.definitions.get(subckt.lower())
    if cell is None or cell.redefined:
        deck.unresolved.add(f"subcircuit `{subckt}`")
    if cell is not None:
        binding = {port: bound.get(port, _TERMINAL + port) for port in cell.ports}
        deck.expand(subckt.lower(), "dut\x1f", binding)
    tie: list[str] = []
    floating: list[tuple[str, str]] = []
    for key, name in declared.items():
        if key not in deck.used:
            continue
        verdict, why = _classify(key, deck)
        if verdict == "tie":
            tie.append(name)
            # The tie holds whatever it is joined to: no second one on it.
            deck.branches.append(_Branch(key, "0", 0.0, f"Vklt_gtie{len(tie) - 1}"))
        elif verdict == "floating":
            floating.append((name, why))
    return GlobalNodes(tuple(tie), tuple(floating))


def netlist_lines(cell: dict[str, Any]) -> list[str]:
    """The cards every generated deck opens the cell with: its ``.include``,
    then a 0 V source for each global node to be tied."""
    nodes = cell.get("global_nodes") or GlobalNodes()
    return [
        f".include {cell['netlist_path']}",
        *(f"Vklt_gtie{i} {node} 0 DC 0" for i, node in enumerate(nodes.tie)),
    ]


def tie_report(cell: dict[str, Any]) -> dict[str, list[str]]:
    """The cell's additive ``simulation`` field, absent when nothing was tied."""
    nodes = cell.get("global_nodes") or GlobalNodes()
    return {"tied_global_nodes": list(nodes.tie)} if nodes.tie else {}


def warning_report(cells: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The response's additive ``warnings`` field (the shared entry shape of
    ``docs/json-contract.md``), absent when no global node was left floating.
    One entry per distinct node and reason, however many cells share it."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for cell in cells:
        nodes = cell.get("global_nodes") or GlobalNodes()
        for found in nodes.floating:
            grouped.setdefault(found, []).append(cell["name"])
    warnings = []
    for (node, why), names in grouped.items():
        named = ", ".join(names[:5])
        if len(names) > 5:
            named += f", +{len(names) - 5} more"
        warnings.append(
            {
                "category": "floating_global_node",
                "count": len(names),
                "text": (
                    f"global node '{node}' of cell(s) {named} was not tied: "
                    f"{why}. All instances share this node. Verify its intended "
                    "DC bias before relying on the measured leakage, energy and timing."
                ),
            }
        )
    return {"warnings": warnings} if warnings else {}
