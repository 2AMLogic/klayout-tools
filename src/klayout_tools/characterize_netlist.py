"""What ``klt characterize`` reads lexically from a cell netlist: the
``.subckt`` terminal order, and the ``.GLOBAL`` nodes no source holds
(issue #12337).

Every grid point, leakage state and pin probe of a cell shares one deck, so a
``.GLOBAL`` node with no stiff path to ground is **one** floating node all of
those instances share: switching in one couples into the others. ``klt extract
--parasitics`` writes exactly that by default -- ``.GLOBAL vsubs`` plus a
1 Tohm DC anchor, which gives the DC solve a reference and nothing more.

Per global node the cell references, one of three things happens:

* a voltage source drives it, or a resistor of at most :data:`HARD_TIE_MAX_OHM`
  takes it to ground: left alone, nothing reported;
* its only resistors are DC anchors to ground (at least
  :data:`DC_ANCHOR_MIN_OHM`): the netlist says it sits at ground potential, so
  every generated deck adds a 0 V source, and the response reports the tie;
* anything else (a resistive tie in between, or no resistor to ground at all):
  left as written, with a warning -- the netlist's own model is not replaced,
  and a node that may be a supply is not grounded on a guess.

The netlist and the files it ``.include``\\ s are read; ``.lib`` model
libraries are not. A tie is never added when an include could not be read,
since the unread file may already hold a source on the node.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ._spice_number import parse as parse_spice_number
from ._spice_text import (
    circuit_lines,
    fold_spice_continuations,
    logical_lines,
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

_SUBCKT_RE = re.compile(r"^\s*\.subckt\s+(\S+)((?:\s+\S+)*)\s*$", re.IGNORECASE)

#: ngspice's two spellings of the ground node.
_GROUND = frozenset({"0", "gnd"})

#: Global names the testbench itself drives (its ground and ``Vdd`` rail).
_DECK_DRIVEN = _GROUND | {"vdd"}

#: Element letters whose first two nodes a voltage source fixes.
_VOLTAGE_SOURCES = frozenset("veh")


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
        match = _SUBCKT_RE.match(strip_spice_inline_comment(line))
        if match is None:
            continue
        if match.group(1) != subckt:
            continue
        terminals = tuple(
            token
            for token in match.group(2).split()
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


@dataclass
class _Netlist:
    """The cards of a netlist and its includes, grouped by the lowercased name
    of the ``.subckt`` that holds them (``""`` for top level)."""

    cards: dict[str, list[str]]  # element cards, tokenized only if needed
    declared: dict[str, str]  # lowercased global name -> spelling
    unread: list[str]  # include targets that could not be read

    def read(self, path: str, stack: list[str], active: set[str]) -> None:
        real = os.path.realpath(path)
        if real in active:
            return
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as handle:
                text = handle.read()
        except OSError:
            self.unread.append(path)
            return
        active.add(real)
        for line in circuit_lines(logical_lines(text)):
            word = line.split(None, 1)[0].lower()
            if word in (".include", ".inc"):
                target = line[len(word) :].strip().strip("\"'")
                target = os.path.expanduser(os.path.expandvars(target))
                self.read(os.path.join(os.path.dirname(path), target), stack, active)
                continue
            if not word.startswith("."):
                self.cards.setdefault(stack[-1] if stack else "", []).append(line)
                continue
            fields = line.split()
            if word == ".subckt" and len(fields) > 1:
                stack.append(fields[1].lower())
            elif word == ".ends" and stack:
                stack.pop()
            elif word == ".global":
                for name in fields[1:]:
                    self.declared.setdefault(name.lower(), name)
        active.remove(real)

    def cards_of(self, subckt: str) -> Iterator[list[str]]:
        """Top-level cards plus those of ``subckt`` and every subcircuit it
        instantiates: what a deck instantiating ``subckt`` actually holds."""
        pending, seen = ["", subckt.lower()], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            for card in self.cards.get(name, ()):
                tokens = split_spice_tokens(card)
                yield tokens
                if tokens[0][0].lower() == "x":
                    pending.append(_callee(tokens))


def _callee(tokens: list[str]) -> str:
    """The subcircuit an ``X`` card instantiates: the last positional token."""
    positional = tokens[1:]
    for index, token in enumerate(positional):
        if "=" in token or token.lower() == "params:":
            positional = positional[:index]
            break
    return positional[-1].lower() if positional else ""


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


def _classify(
    node: str, cards: list[list[str]], ground: frozenset[str]
) -> tuple[str, str]:
    """``(verdict, why)`` for one global node (lowercased), the verdict being
    ``"held"``, ``"tie"`` or ``"floating"``."""
    to_ground: list[float | None] = []
    elsewhere = False
    for tokens in cards:
        pair = [token.lower() for token in tokens[1:3]]
        if node not in pair or len(pair) < 2:
            continue
        if _is_source(tokens):
            return "held", ""
        if tokens[0][0].lower() != "r":
            continue
        other = pair[1] if pair[0] == node else pair[0]
        if other in ground:
            to_ground.append(_resistance(tokens))
        elif other != node:
            elsewhere = True
    known = [value for value in to_ground if value is not None]
    if any(value <= HARD_TIE_MAX_OHM for value in known):
        return "held", ""
    anchored = to_ground and len(known) == len(to_ground)
    if anchored and not elsewhere and min(known) >= DC_ANCHOR_MIN_OHM:
        return "tie", ""
    if known:
        return "floating", f"it reaches ground only through {min(known):g} ohm"
    return "floating", "no voltage source or resistor to ground is on it"


def resolve_global_nodes(netlist_path: str, subckt: str, gnd: str) -> GlobalNodes:
    """Classify every ``.GLOBAL`` node that instantiating ``subckt`` from
    ``netlist_path`` brings into a deck. ``gnd`` is the cell's ground
    terminal, which the testbench holds at 0 V."""
    netlist = _Netlist({}, {}, [])
    netlist.read(netlist_path, [], set())
    declared = {
        key: name for key, name in netlist.declared.items() if key not in _DECK_DRIVEN
    }
    if not declared:
        return GlobalNodes()
    cards = list(netlist.cards_of(subckt))
    used = {token.strip("()").lower() for tokens in cards for token in tokens[1:]}
    ground = _GROUND | {gnd.lower()}
    tie: list[str] = []
    floating: list[tuple[str, str]] = []
    for key, name in declared.items():
        if key not in used:
            continue
        verdict, why = _classify(key, cards, ground)
        if verdict == "tie" and netlist.unread:
            verdict = "floating"
            why = (
                "it was not tied because an include could not be read "
                f"({', '.join(netlist.unread)}) and may already drive it"
            )
        if verdict == "tie":
            tie.append(name)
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
                    f"global node '{node}' of cell(s) {named} is left floating: "
                    f"{why}. All instances of a characterization deck share it, "
                    "so they couple through it and the results, leakage power "
                    "most of all, are unreliable. If it is a substrate or ground "
                    f"node, append `Vtie {node} 0 0` to the cell netlist (or "
                    "re-extract with `klt extract --substrate-tie-ohms 0`); if "
                    "it is a supply, drive it from the netlist."
                ),
            }
        )
    return {"warnings": warnings} if warnings else {}
