"""Write the merged leg's cards onto the runset netlist text (issue #11528).

:func:`klayout_tools.pex_merged_leg.merge_parasitics` builds a matched net's
cards; this module is the text half behind it. :mod:`klayout_tools.
pex_merged_terminals` decides which runset device terminals a curated star's
legs land on, and :func:`plan_resistance` here reads the selected circuit's
cards to check that each mapped device's ``X`` card really carries the nodes
the runset report names (the only cards a terminal may be moved on) and to
find the child-circuit instances whose pins sit on a matched net.
:func:`write_legs` mints the leg nodes and resistor cards,
:func:`move_terminals` rewrites a device card, and :func:`rewrite_netlist`
renames the circuit's nodes, applies those moves, and inserts the cards --
the pieces split out of that module so it stays under the 500-line ratchet.

A net no terminal of which mapped takes one of two forms (issue #12071):
:func:`shielding_resistance`, one lumped R from the net's node to a hub
holding its capacitors -- no signal crosses it at DC, but in AC and transient
analysis it screens the net's own capacitance -- or, when the caller asks,
no R at all with the capacitors on the net's own node.

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .pex_errors import PexError
from .pex_merged_names import fresh_name
from .pex_merged_pins import replace_port_header
from .pex_merged_terminals import (
    NO_RESISTANCE,
    SHIELDING,
    STAR,
    UNWRITTEN,
    NetResistance,
    map_terminals,
)
from .pex_merged_unmapped import CARD_MISMATCH, CHILD_CIRCUIT_PIN
from .pex_netlist_text import _logical_cards

#: The merged leg's resistance statement for ``extraction.model``: the
#: curated model text it replaces describes a star or ladder over
#: ``cut_landings[]``, and this route writes no ladder and emits no such
#: field (issue #11528).
MERGED_MODEL_RESISTANCE = (
    "per matched net, the curated leg's lumped series resistance -- counted "
    "from the sheet resistance of the net's conductor fragments (poly and the "
    "metal stack) only; contact and via (cut) resistance is not included in "
    "this netlist -- written as a star over the runset device terminals the "
    "terminal join mapped, one leg resistor per terminal carrying the curated "
    "star's own per-terminal value (an even share of the group's values for "
    "parallel units paired as a group), or, for a net with no mappable "
    "terminal, either as one lumped R between the net's node and the hub "
    "holding its capacitors, which no signal crosses at DC but which screens "
    "a capacitance to AC ground in AC and transient analysis above "
    "1/(2 pi R C) (coupled loading also depends on the other end), "
    "or -- --unmapped-net-resistance unwritten -- left out, with the "
    "capacitors on the net's own node (extraction.net_correspondence."
    "series_resistance says which, per net); never a distributed ladder on "
    "this route"
)


def _format_number(value: float) -> str:
    """SPICE number formatting in the curated writer's own style
    (``0.055``, ``8.738e-17``)."""
    return f"{value:.6g}"


#: The leg header line the merged writer replaces when it attaches cards.
_HEADER_NO_PARASITICS = (
    "* no parasitics: this engine extracts devices and connectivity only\n"
)


def attachment_source(deck_name: str | None, coefficient_file: str | None) -> str:
    """How the netlist header names what the parasitic cards came from."""
    if coefficient_file is None:
        return f"curated deck '{deck_name}'"
    if deck_name is None:
        return f"parasitics coefficient file '{coefficient_file}'"
    return f"curated deck '{deck_name}' with coefficients from '{coefficient_file}'"


def circuit_bounds(lines: Sequence[str], top: str) -> tuple[int, int]:
    start = None
    for i, line in enumerate(lines):
        words = line.split()
        if not words:
            continue
        if words[0].upper() == ".SUBCKT":
            if start is not None:
                break
            if len(words) > 1 and words[1].casefold() == top.casefold():
                start = i
        elif words[0].upper() == ".ENDS" and start is not None:
            return start, i
    raise PexError(f"merged leg: missing complete .SUBCKT block for '{top}'")


def _rename_nodes(card: str, renames: Mapping[str, str]) -> str:
    """Rewrite node tokens on a KLayout header or device card, across continuations."""
    tokens = [m for m in re.finditer(r"\S+", card) if m[0] != "+"]
    if not tokens or tokens[0][0].startswith("*"):
        return card
    start = 1
    end = next((i for i, token in enumerate(tokens) if "=" in token[0]), len(tokens))
    if tokens[0][0].upper() == ".SUBCKT":
        start = 2  # skip the circuit name
    elif tokens[0][0][0].upper() == "X":
        end -= 1  # the final positional argument is the called circuit
    elif tokens[0][0].startswith("."):
        return card
    chunks: list[str] = []
    offset = 0
    for token in tokens[start:end]:
        chunks.extend((card[offset : token.start()], renames.get(token[0], token[0])))
        offset = token.end()
    return "".join(chunks) + card[offset:]


def rewrite_netlist(
    path: Path,
    lines: list[str],
    top: str,
    renames: Mapping[str, str],
    cards: Sequence[str],
    global_node: str | None,
    source: str,
    report: Mapping[str, Any],
    moves: Mapping[str, Mapping[int, str]] | None = None,
    devices: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """Preserve other circuits byte-for-byte and insert cards at this circuit's end."""
    start, end = circuit_bounds(lines, top)
    i = start
    while i < end:
        following = i + 1
        while following < end and lines[following].lstrip().startswith("+"):
            following += 1
        card = _rename_nodes("".join(lines[i:following]), renames)
        head = card.lstrip()
        if (
            moves
            and devices
            and head[:1].upper() == "X"
            and (name := head.split()[0][1:]) in moves
        ):
            card = move_terminals(card, moves[name], devices[name]["nets"])
        lines[i:following] = card.splitlines(keepends=True)
        i = following
    lines[end:end] = [f"{card}\n" for card in cards]
    if "declared_ports" in report:
        replace_port_header(lines, start, top, report["declared_ports"])
    if global_node:
        lines.insert(start, f".GLOBAL {global_node}\n")
    if cards:
        header = (
            f"* parasitics attached from {source} via "
            f"geometric net correspondence (issue #6606): {len(report['matched'])} "
            f"net(s) matched, {len(report['unmatched_runset_nets'])} unmatched "
            "runset net(s), "
            f"{len(report['disagreements'])} disagreement(s) -- see the report's "
            "extraction.net_correspondence\n"
        )
        if _HEADER_NO_PARASITICS in lines:
            lines[lines.index(_HEADER_NO_PARASITICS)] = header
        else:
            lines.insert(0, header)
    path.write_text("".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------- #
# The star over the mapped terminals
# --------------------------------------------------------------------------- #


def shielding_resistance(
    node: str, resistance: float, cards: list[str], used: set[str], instances: set[str]
) -> str:
    """Write the net's whole R as one card from ``node`` to a fresh hub and
    return the hub: the form that only shields the capacitance (issue
    #11528). No signal crosses the R at DC, but the capacitors' current does
    in AC and transient analysis, so it screens the net's own capacitance
    (issue #12071); the writer reports every net it screens a capacitor of."""
    hub = fresh_name(f"{node}__kltph", used)
    instance = fresh_name(f"R{node}_plr", instances)
    cards.append(f"{instance} {node} {hub} {_format_number(resistance)}")
    return hub


def _x_card(card: str) -> tuple[str, list[str], str] | None:
    """``(instance name, positional node tokens, called circuit)`` of an
    ``X`` card -- a device call onto its class or an instance of another
    circuit -- or ``None`` for any other card. Every positional token before
    the called circuit is a node, in the callee's pin order."""
    tokens = [m[0] for m in re.finditer(r"\S+", card) if m[0] != "+"]
    if not tokens or tokens[0][0].upper() != "X":
        return None
    end = next((i for i, token in enumerate(tokens) if "=" in token), len(tokens))
    if end < 3:
        return None
    return tokens[0][1:], tokens[1 : end - 1], tokens[end - 1]


def _rewritable_devices(
    cards: Sequence[str],
    devices: Mapping[str, Mapping[str, Any]],
    renames: Mapping[str, str],
) -> set[str]:
    """The device names whose ``X`` card carries exactly the nodes the runset
    report gives them, in terminal order -- the cards a terminal can be moved
    on. A card the runset wrote any other way, or a device with a dangling
    terminal, is left exactly as written."""
    rewritable = set()
    for card in cards:
        parsed = _x_card(card)
        if parsed is None or parsed[0] not in devices:
            continue
        nets = devices[parsed[0]]["nets"]
        if None in nets.values():
            continue
        if [renames.get(net, net) for net in parsed[1]] == list(nets.values()):
            rewritable.add(parsed[0])
    return rewritable


def _subcircuit_pin_tables(lines: Sequence[str]) -> dict[str, list[str]]:
    """``{circuit name (case-folded): formal pins}`` in header order, over
    every ``.SUBCKT`` the netlist defines."""
    tables: dict[str, list[str]] = {}
    for card in _logical_cards("".join(lines)):
        tokens = card.split()
        if len(tokens) > 2 and tokens[0].upper() == ".SUBCKT":
            tables.setdefault(tokens[1].casefold(), [])
            for token in tokens[2:]:
                if "=" in token or token.casefold() == "params:":
                    break
                tables[tokens[1].casefold()].append(token)
    return tables


def _child_circuit_pins(
    cards: Sequence[str],
    pin_tables: Mapping[str, Sequence[str]],
    device_names: Mapping[str, Any],
    renames: Mapping[str, str],
) -> dict[str, list[tuple[str, str]]]:
    """``{node: [(instance, pin)]}`` for every node an ``X`` card that
    instantiates another circuit -- not a device -- connects. Its terminal
    sits inside a child circuit the terminal join does not enter."""
    pins: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for card in cards:
        parsed = _x_card(card)
        if parsed is None or parsed[0] in device_names:
            continue
        names = pin_tables.get(parsed[2].casefold(), [])
        for index, node in enumerate(parsed[1]):
            pins[renames.get(node, node)].append(
                (f"X{parsed[0]}", names[index] if index < len(names) else str(index))
            )
    return pins


def plan_resistance(
    lines: Sequence[str],
    start: int,
    end: int,
    nodes: Mapping[int, str],
    renames: Mapping[str, str],
    report_block: Mapping[str, Any],
    parasitic_nets: Sequence[Mapping[str, Any]],
    *,
    runset_devices: Sequence[Mapping[str, Any]] | None,
    runset_nets: Sequence[Mapping[str, Any]] | None,
    curated_devices: Sequence[Mapping[str, Any]] | None,
    curated_nets: Sequence[Mapping[str, Any]],
) -> tuple[dict[int, NetResistance], dict[str, Mapping[str, Any]]]:
    """Join the device terminals of every matched net and drop the legs whose
    device card cannot be rewritten. ``(plan by cluster_id, devices by
    name)``; both empty with no runset ``devices[]`` to join on, which leaves
    every net the form :func:`write_legs` gives a net nothing mapped."""
    if runset_devices is None:
        return {}, {}
    devices = {device["name"]: device for device in runset_devices}
    cards = _logical_cards("".join(lines[start + 1 : end]))
    plan = map_terminals(
        matched=report_block["matched"],
        parasitic_nets=parasitic_nets,
        runset_devices=runset_devices,
        runset_nets=runset_nets or [],
        curated_devices=curated_devices or [],
        curated_nets=curated_nets,
    )
    rewritable = _rewritable_devices(cards, devices, renames)
    for net in plan.values():
        for leg in list(net.legs):
            if leg.device not in rewritable:
                net.demote(leg, CARD_MISMATCH)
    by_node = {nodes[net.cluster_id]: net for net in plan.values()}
    pins = _child_circuit_pins(cards, _subcircuit_pin_tables(lines), devices, renames)
    for node, node_pins in pins.items():
        if (host := by_node.get(node)) is not None and host.resistance_ohm > 0.0:
            host.unmapped.extend(
                {
                    "side": "runset",
                    "device": instance,
                    "terminal": pin,
                    "reason": CHILD_CIRCUIT_PIN,
                    "candidates": [],
                }
                for instance, pin in node_pins
            )
    return plan, devices


def write_legs(
    net: NetResistance,
    node: str,
    devices: Mapping[str, Mapping[str, Any]],
    cards: list[str],
    moves: dict[str, dict[int, str]],
    used: set[str],
    instances: set[str],
    *,
    unmapped: str = SHIELDING,
) -> str:
    """Write one matched net's series R and return its capacitor hub: the
    net's own node under either form with legs to write, a fresh hub when
    the R only shields the capacitance. ``unmapped`` is the form for a net
    nothing mapped (:data:`~klayout_tools.pex_merged_terminals.SHIELDING`
    or :data:`~klayout_tools.pex_merged_terminals.UNWRITTEN`, issue #12071).
    ``moves`` collects, per device, ``{terminal index: leg node}`` for
    :func:`move_terminals`."""
    if net.resistance_ohm <= 0.0:
        net.topology = NO_RESISTANCE
    elif net.legs:
        net.topology = STAR
        for leg in net.legs:
            leg.node = fresh_name(f"{node}__kltt{leg.index}", used)
            instance = fresh_name(f"R{node}_plt{leg.index}", instances)
            cards.append(
                f"{instance} {leg.node} {node} {_format_number(leg.resistance_ohm)}"
            )
            index = list(devices[leg.device]["nets"]).index(leg.terminal)
            moves.setdefault(leg.device, {})[index] = leg.node
    elif unmapped == UNWRITTEN:
        net.topology = UNWRITTEN
    else:
        net.topology = SHIELDING
        return shielding_resistance(node, net.resistance_ohm, cards, used, instances)
    return node


def move_terminals(card: str, legs: Mapping[int, str], nets: Mapping[str, Any]) -> str:
    """Rewrite a renamed device's ``X`` card so each terminal in ``legs``
    (``{terminal index: leg node}``) connects to its leg node instead. The
    card must still carry the nodes the runset report names, in terminal
    order, or it is returned untouched."""
    tokens = [m for m in re.finditer(r"\S+", card) if m[0] != "+"]
    end = next((i for i, token in enumerate(tokens) if "=" in token[0]), len(tokens))
    if [token[0] for token in tokens[1 : end - 1]] != list(nets.values()):
        return card
    chunks: list[str] = []
    offset = 0
    for index, node in sorted(legs.items()):
        token = tokens[1 + index]
        chunks.append(card[offset : token.start()])
        chunks.append(node)
        offset = token.end()
    chunks.append(card[offset:])
    return "".join(chunks)
