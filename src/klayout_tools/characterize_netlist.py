"""What ``klt characterize`` reads lexically from a cell netlist: the
``.subckt`` terminal order, and the ``.GLOBAL`` nodes no source holds
(issue #12337).

Every grid point, leakage state and pin probe of a cell shares one deck, so a
``.GLOBAL`` node with no stiff path to ground is **one** floating node all of
those instances share: switching in one couples into the others. ``klt extract
--parasitics`` writes exactly that by default -- ``.GLOBAL vsubs`` plus a
1 Tohm DC anchor, which gives the DC solve a reference and nothing more.

The deck is read as flattened: the netlist's top-level cards plus one
instance of the cell, every ``X`` card's ports bound to its actual nodes. Per
global node the cell references, one of three things happens:

* a voltage source, or a resistor of at most :data:`HARD_TIE_MAX_OHM`, leads
  from it (directly or through more of the same) to ground or a supply rail:
  left alone, nothing reported;
* its only resistors are DC anchors to ground (at least
  :data:`DC_ANCHOR_MIN_OHM`): the netlist says it sits at ground potential, so
  every generated deck adds a 0 V source, and the response reports the tie. A
  source whose other end floats (a 0 V probe) holds nothing: the node it leads
  to is judged together with the global one;
* anything else (a resistive tie in between, no resistor to ground at all, or
  a connection that cannot be decided lexically, such as a card inside an
  ``.if`` block): left as written, with a warning -- the netlist's own model is
  not replaced, and a node that may be driven is not grounded on a guess.

The netlist, the files it ``.include``\\ s and the sections it selects with
``.lib <file> <section>`` are read; the request's own ``models`` library is
not. A tie is never added when one of those could not be read, since the unread
text may already hold a source on the node. An ``X`` card whose subcircuit is
not defined in what was read is taken for a model-library device, which drives
none of its pins.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ._spice_number import parse as parse_spice_number
from ._spice_text import (
    circuit_lines,
    fold_spice_continuations,
    logical_lines,
    spice_lib_section,
    spice_lib_tokens,
    strip_spice_inline_comment,
)
from ._spice_tokens import split_spice_tokens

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


def read_subckt_terminals(
    netlist_path: str, subckt: str, error_cls: type[Exception]
) -> tuple[str, ...]:
    """Return ``subckt``'s terminal names, in declaration order.

    The order is load-bearing: a SPICE ``X`` instance line is positional, so
    the generated testbench binds nodes by the position each terminal appears
    in here, never by the order the request happens to list pins in."""
    try:
        with open(netlist_path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        raise error_cls(f"could not read '{netlist_path}': {exc}") from exc

    for line in fold_spice_continuations(lines):
        fields = strip_spice_inline_comment(line).split()
        if fields[1:2] != [subckt] or fields[0].lower() != ".subckt":
            continue
        terminals = tuple(
            token
            for token in fields[2:]
            if "=" not in token and token.lower() != "params:"
        )
        if not terminals:
            raise error_cls(
                f"subcircuit '{subckt}' in '{netlist_path}' declares no terminals"
            )
        return terminals
    raise error_cls(
        f"no `.subckt {subckt}` found in '{netlist_path}' -- set "
        "the cell's `subckt` field if the subcircuit name differs from "
        "its `name`"
    )


def _positional(tokens: list[str]) -> list[str]:
    """The tokens ahead of a card's ``name=value``/``PARAMS:`` tail."""
    for index, token in enumerate(tokens):
        if "=" in token or token.lower() == "params:":
            return tokens[:index]
    return tokens


@dataclass
class _Definition:
    """One ``.subckt`` (or the top level): its ports and element cards."""

    ports: tuple[str, ...] = ()
    cards: list[tuple[str, bool]] = field(default_factory=list)  # card, in `.if`
    redefined: bool = False


@dataclass
class _Netlist:
    """A netlist with its includes and selected ``.lib`` sections."""

    definitions: dict[str, _Definition] = field(
        default_factory=lambda: {"": _Definition()}
    )  # by lowercased name, "" for the top level
    declared: dict[str, str] = field(default_factory=dict)  # lowercased -> spelling
    unread: list[str] = field(default_factory=list)  # what could not be read
    done: set[tuple[str, str | None, str, bool]] = field(default_factory=set)

    def read(
        self,
        path: str,
        stack: list[str],
        section: str | None = None,
        conditional: bool = False,
    ) -> None:
        """Read ``path``: the cards outside every ``.lib`` definition, or with
        ``section`` those inside that one."""
        scope = stack[-1] if stack else ""
        key = (os.path.realpath(path), section, scope, conditional)
        if key in self.done:
            return
        self.done.add(key)
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                text = handle.read()
        except OSError:
            self.unread.append(path)
            return
        inside: str | None = None  # the `.lib` definition being passed over
        found, depth = section is None, 0
        for line in circuit_lines(logical_lines(text)):
            word = line.split(None, 1)[0].split("(", 1)[0].lower()
            if word in (".lib", ".endl"):
                args = _lib_args(line) if word == ".lib" else []
                if len(args) < 2:  # a definition opens or closes
                    inside = spice_lib_section(args[0]) if args else None
                    found = found or inside == section
                elif inside == section:  # a reference to another section
                    self.read(
                        _beside(path, args[0]),
                        stack,
                        spice_lib_section(args[1]),
                        conditional or depth > 0,
                    )
            elif inside != section:
                continue
            elif word in (".if", ".endif"):
                depth += 1 if word == ".if" else -1
            else:
                self._card(path, line, stack, conditional or depth > 0)
        if not found:
            self.unread.append(f"{path} section {section}")

    def _card(self, path: str, line: str, stack: list[str], conditional: bool) -> None:
        """Take one active card of the file ``path``."""
        word = line.split(None, 1)[0].lower()
        if not word.startswith("."):
            scope = stack[-1] if stack else ""
            self.definitions[scope].cards.append((line, conditional))
            return
        if word in (".include", ".inc"):
            target = line[len(word) :].strip().strip("\"'")
            self.read(_beside(path, target), stack, conditional=conditional)
            return
        fields = split_spice_tokens(line)
        if word == ".subckt" and len(fields) > 1:
            name = fields[1].lower()
            if name in self.definitions:
                self.definitions[name].redefined = True
            else:
                ports = tuple(port.lower() for port in _positional(fields[2:]))
                self.definitions[name] = _Definition(ports)
            stack.append(name)
        elif word == ".ends" and stack:
            stack.pop()
        elif word == ".global":
            for name in fields[1:]:
                self.declared.setdefault(name.lower(), name)


def _beside(path: str, target: str) -> str:
    """``target`` as a card of the file ``path`` names it."""
    target = os.path.expanduser(os.path.expandvars(target))
    return os.path.join(os.path.dirname(path), target)


def _lib_args(line: str) -> list[str]:
    return [token.group().strip("\"'") for _, token in spice_lib_tokens([line], 0)]


@dataclass(frozen=True)
class _Branch:
    """A two-terminal element that can carry DC into a node."""

    a: str
    b: str
    ohm: float | None  # 0 for a voltage source, None when not a plain number
    conditional: bool  # whether it is really there cannot be decided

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


def _is_source(tokens: list[str]) -> bool:
    letter = tokens[0][0].lower()
    if letter == "b":
        return any(token.lower().startswith("v=") for token in tokens[3:])
    return letter in _VOLTAGE_SOURCES


@dataclass
class _Deck:
    """The flattened circuit a deck holds around one instance of the cell."""

    netlist: _Netlist
    branches: list[_Branch] = field(default_factory=list)
    used: set[str] = field(default_factory=set)  # global names on any card

    def expand(
        self,
        name: str,
        prefix: str = "",
        binding: dict[str, str] | None = None,
        conditional: bool = False,
        parents: frozenset[str] = frozenset(),
    ) -> None:
        """Add ``name``'s cards, its ports bound to the nodes in ``binding``."""
        definition = self.netlist.definitions.get(name)
        if definition is None or name in parents:
            return
        bound = binding or {}

        def node(token: str) -> str:
            # As ngspice translates: ground and globals win over a port name.
            key = token.strip("()").lower()
            if key in _GROUND:
                return "0"
            if key in self.netlist.declared:
                return key
            return bound.get(key, prefix + key)

        for card, in_if in definition.cards:
            tokens = split_spice_tokens(card)
            unsure = conditional or in_if or definition.redefined
            words = {token.strip("()").lower() for token in tokens[1:]}
            self.used |= words & self.netlist.declared.keys()
            letter = tokens[0][0].lower()
            if letter == "x":
                self._instance(
                    _positional(tokens[1:]),
                    f"{prefix}{tokens[0].lower()}\x1f",
                    node,
                    unsure,
                    parents | {name},
                )
            elif len(tokens) > 2 and (letter in "rl" or _is_source(tokens)):
                ohm = _resistance(tokens) if letter == "r" else None
                if _is_source(tokens):
                    ohm = 0.0
                self.branches.append(
                    _Branch(node(tokens[1]), node(tokens[2]), ohm, unsure)
                )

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
        definition = self.netlist.definitions.get(callee.lower())
        if definition is None:
            return
        binding = dict(zip(definition.ports, map(node, actuals), strict=False))
        conditional = conditional or len(actuals) != len(definition.ports)
        self.expand(callee.lower(), prefix, binding, conditional, parents)

    def joined(self, node: str, *, conditional: bool) -> set[str]:
        """The nodes sources and hard resistors make one with ``node``."""
        links: dict[str, list[str]] = {}
        for branch in self.branches:
            if branch.stiff and (conditional or not branch.conditional):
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
    group = deck.joined(node, conditional=False)
    if group & _FIXED:
        return "held", ""
    reach = deck.joined(node, conditional=True)
    if any(b.conditional for b in deck.branches if b.a in reach or b.b in reach):
        return "floating", (
            "whether a source or resistor on it is active cannot be told (an "
            "`.if` block, a redefined subcircuit or a mismatched instance)"
        )
    if any(member.startswith(_TERMINAL) for member in group):
        return "floating", "it is shorted to a signal terminal of the cell"
    leaving = [b for b in deck.branches if (b.a in group) != (b.b in group)]
    to_ground = [b.ohm for b in leaving if "0" in (b.a, b.b)]
    known = [value for value in to_ground if value is not None]
    anchored = to_ground and len(known) == len(leaving)
    if anchored and min(known) >= DC_ANCHOR_MIN_OHM:
        return "tie", ""
    if known:
        return "floating", f"it reaches ground only through {min(known):g} ohm"
    return "floating", "no voltage source or resistor to ground is on it"


def resolve_global_nodes(
    netlist_path: str, subckt: str, rails: dict[str, str]
) -> GlobalNodes:
    """Classify every ``.GLOBAL`` node that instantiating ``subckt`` from
    ``netlist_path`` brings into a deck. ``rails`` maps each power terminal of
    the cell to the testbench net (``vdd`` or ``0``) it is bound to."""
    netlist = _Netlist()
    netlist.read(netlist_path, [])
    declared = {
        key: name for key, name in netlist.declared.items() if key not in _DECK_DRIVEN
    }
    if not declared:
        return GlobalNodes()
    deck = _Deck(netlist)
    deck.expand("")
    bound = {terminal.lower(): net for terminal, net in rails.items()}
    cell = netlist.definitions.get(subckt.lower(), _Definition())
    binding = {port: bound.get(port, _TERMINAL + port) for port in cell.ports}
    deck.expand(subckt.lower(), "dut\x1f", binding)
    tie: list[str] = []
    floating: list[tuple[str, str]] = []
    for key, name in declared.items():
        if key not in deck.used:
            continue
        verdict, why = _classify(key, deck)
        if verdict == "tie" and netlist.unread:
            verdict = "floating"
            why = (
                "it was not tied because an include could not be read "
                f"({', '.join(netlist.unread)}) and may already drive it"
            )
        if verdict == "tie":
            tie.append(name)
            # The tie holds whatever it is joined to: no second one on it.
            deck.branches.append(_Branch(key, "0", 0.0, False))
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
