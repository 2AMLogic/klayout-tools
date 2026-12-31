"""Classify the shared ``.GLOBAL`` nodes in a characterization deck (#12337).

Follow voltage sources and hard resistors through instance port bindings to
find nodes held by the testbench rails. Only add a 0 V tie when every DC path
out of the group is a high-resistance anchor to ground. A device with unknown
drive, an unresolved instance or an unread model file leaves the circuit
intact and produces a warning.
"""

from __future__ import annotations

from collections.abc import Callable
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
    ohm: float | None  # 0 for a voltage source, None when not a plain number

    @property
    def stiff(self) -> bool:
        return self.ohm is not None and self.ohm <= HARD_TIE_MAX_OHM


def _resistance(tokens: list[str]) -> float | None:
    """A resistor card's plain numeric value, else ``None`` (a model-based or
    expression-valued resistor)."""
    for token in tokens[3:]:
        name, separator, value = token.partition("=")
        if not separator:
            value = name
        elif name.lower() not in ("r", "resistance"):
            continue
        parsed = parse_spice_number(value.strip("{}'\""))
        if parsed is not None:
            return parsed
    return None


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


@dataclass
class _Deck:
    """The flattened circuit a deck holds around one instance of the cell."""

    netlist: Netlist
    branches: list[_Branch] = field(default_factory=list)
    used: set[str] = field(default_factory=set)  # global names on any card

    # Node -> element whose DC drive depends on a condition or device model.
    uncertain: dict[str, str] = field(default_factory=dict)
    unresolved: set[str] = field(default_factory=set)

    def expand(
        self,
        name: str,
        prefix: str = "",
        binding: dict[str, str] | None = None,
        conditional: bool = False,
        parents: frozenset[str] = frozenset(),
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
                )
            else:
                self._element(tokens, node, unsure)

    def _element(
        self, tokens: list[str], node: Callable[[str], str], conditional: bool
    ) -> None:
        """Record a known DC branch, or the pins an uncertain device can drive."""
        letter = tokens[0][0].lower()
        if letter in "ck":
            return  # Capacitors and mutual inductance add no DC branch.
        pins = tokens[1:3]
        if len(pins) == 2 and (letter == "r" or _is_source(tokens)):
            if not conditional:
                ohm = _resistance(tokens) if letter == "r" else 0.0
                self.branches.append(_Branch(node(pins[0]), node(pins[1]), ohm))
                return
            why = f"whether `{tokens[0]}` is active cannot be told"
        else:
            if letter in "djlmnoqtuz":
                # Multi-terminal primitive or semiconductor. Its model
                # determines which of its positional pins conduct.
                pins = spice_nodes(positional(tokens[1:]))
            elif letter not in "bfgisw":
                # Code models, for example, group pins in expressions such as
                # %vd(a b). We cannot rule out a drive on any particular net.
                self.unresolved.add(f"device `{tokens[0]}`")
                return
            # Switches and current sources conduct on their output pair.
            why = f"the DC drive through `{tokens[0]}` cannot be told from the netlist"
        for pin in pins:
            self.uncertain.setdefault(node(pin), why)

    def _instance(
        self,
        positional: list[str],
        prefix: str,
        node: Callable[[str], str],
        conditional: bool,
        parents: frozenset[str],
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
        self.expand(callee, prefix, binding, conditional, parents)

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
    leaving = [b for b in deck.branches if (b.a in group) != (b.b in group)]
    to_ground = [b.ohm for b in leaving if "0" in (b.a, b.b)]
    known = [value for value in to_ground if value is not None]
    anchored = to_ground and len(known) == len(leaving)
    if anchored and min(known) >= DC_ANCHOR_MIN_OHM:
        if deck.netlist.unread:
            files = ", ".join(deck.netlist.unread)
            return (
                "floating",
                f"an include could not be read ({files}) and may drive it",
            )
        return "tie", ""
    if known:
        return "floating", f"it reaches ground only through {min(known):g} ohm"
    return "floating", "no voltage source or resistor to ground is on it"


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
    declared = {
        key: name for key, name in netlist.declared.items() if key not in _DECK_DRIVEN
    }
    if not declared:
        return GlobalNodes()
    if models is not None:
        netlist.include_models(models.netlist)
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
        if key not in deck.used and not deck.unresolved:
            continue
        verdict, why = _classify(key, deck)
        if verdict == "tie":
            tie.append(name)
            # The tie holds whatever it is joined to: no second one on it.
            deck.branches.append(_Branch(key, "0", 0.0))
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


def warning_report(results: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The response's additive ``warnings`` field (the shared entry shape of
    ``docs/json-contract.md``), absent when no global node was left floating.
    One entry per distinct node and reason, however many cells share it."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for result in results:
        nodes = result["cell"].get("global_nodes") or GlobalNodes()
        for found in nodes.floating:
            grouped.setdefault(found, []).append(result["cell"]["name"])
    warnings = []
    for (node, why), cells in grouped.items():
        named = ", ".join(cells[:5])
        if len(cells) > 5:
            named += f", +{len(cells) - 5} more"
        warnings.append(
            {
                "category": "floating_global_node",
                "count": len(cells),
                "text": (
                    f"global node '{node}' of cell(s) {named} was not tied: "
                    f"{why}. All instances of a characterization deck share it, "
                    "so unless a source holds it they couple through it and the "
                    "results, leakage power most of all, are unreliable. If it "
                    "is a substrate or ground node that nothing drives, append "
                    f"`Vtie {node} 0 0` to the cell netlist (or "
                    "re-extract with `klt extract --substrate-tie-ohms 0`); if "
                    "it is a supply, drive it from the netlist."
                ),
            }
        )
    return {"warnings": warnings} if warnings else {}
