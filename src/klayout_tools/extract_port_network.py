"""Standalone SPICE export of the declared ports' resistor network (issue #10677).

``klt extract --resistance-subcircuit PATH`` writes one resistor-only
``.SUBCKT`` for every net that carries ``--resistance-port`` ports, so a
testbench can ``.include`` the solved rail network beside the schematic
cell's own netlist and instantiate the two in series. The pins are the
declared ports in declaration order -- the formal pin order -- and the body
is the Kron reduction (:func:`~klayout_tools.extract_resistance_network.
reduce_terminal_network`) of the ``pair_resistance_ohm`` matrix the port
report carries, so every pin-to-pin resistance of the deck equals the JSON
value. Writing each pair value as a resistor of its own would not: a
three-port series chain would then read its end-to-end pair through the
parallel path the third card adds.

What the deck holds:

- ``.SUBCKT <net>_RAIL <port> <port> ...``, one per net in
  ``parasitics.nets[]`` order, then plain ``R<n> <a> <b> <value>`` cards at
  12 significant digits. No device, capacitor or model reference, and no
  resistor floor: the PEX emission's 1 mohm minimum would fail verification
  on a 0.5 mohm segment, so the reduction runs with ``minimum_ohm=0.0`` and
  ngspice accepts the small card.
- Two names on one electrode (0 ohm apart) stay two pins joined by a 0 ohm
  card: their pair value is 0 ohm and each reads the same to every other
  port.
- Nothing else. A net whose matrix is not complete and solved -- a port that
  reached no metal (a ``null`` pair), a skipped or unsupported graph, a
  matrix the reduction refuses -- is ``not_written`` with a ``reason``, and
  so is a name SPICE would not keep distinct from a subcircuit of this
  extraction or from another exported net (ngspice keeps the first
  ``.subckt`` of a name and silently ignores the next). Each refusal also
  appends to the report's ``warnings[]``; no card stands in for a missing
  network.

:func:`check_pin_names` vets the port names before any geometry is read.
SPICE is case-insensitive and splits a name at whitespace, and ``0`` and
``gnd`` are global ground whatever the instance connects (measured on
ngspice-47: a formal pin named ``gnd`` read 0 V instead of the divider), so
a name that is not ``[A-Za-z_][A-Za-z0-9_]*`` or that folds onto another
port of the same net is an error naming it. The measurement report keeps
accepting such names; only the export refuses them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ._provenance import sha256_file
from .env_provenance import render_path_field
from .extract_base import ExtractError, spice_safe_net_name
from .extract_declared_ports import ResistancePort
from .extract_netlist_target import OutputPathError, create_output_directory
from .extract_network_mapping import electrical_nodes
from .extract_resistance_network import (
    NetworkResistor,
    _pair_matrix_unavailable,
    _verify_pair_resistances,
    reduce_terminal_network,
)
from .spice_safe_names import safe_spice_name

FLAG = "--resistance-subcircuit"
NAME_SUFFIX = "_RAIL"
_DIGITS = ".12g"
_PIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_REASON_TEXT = {
    "pair_resistance_unavailable": (
        "the pair matrix has a null, non-finite or negative entry, so it is "
        "not a complete measurement"
    ),
    "singular_system": (
        "the pair matrix is degenerate: not a valid resistance matrix, or "
        "terminals the reduction cannot tell apart"
    ),
    "rounded_verification_failed": (
        "the resistor cards, as written at 12 significant digits, do not "
        "reproduce every pair value within 1e-6"
    ),
}


def check_pin_names(ports: Sequence[ResistancePort]) -> None:
    """Refuse, naming it, a port that cannot be a distinct ordinary SPICE
    pin: not one ``[A-Za-z_][A-Za-z0-9_]*`` token, spelled ``gnd``, or
    differing from another port of the same net only by case."""
    folded: dict[tuple[str, str], str] = {}
    for port in ports:
        name = port.name
        if _PIN_NAME.fullmatch(name) is None or name.lower() == "gnd":
            raise ExtractError(
                f"{FLAG}: port {name!r} is not a usable SPICE pin name -- use "
                "letters, digits and underscores starting with a letter or an "
                "underscore; '0' and 'gnd' are SPICE ground, and whitespace "
                "splits a name into two tokens"
            )
        first = folded.setdefault((port.net, name.lower()), name)
        if first != name:
            raise ExtractError(
                f"{FLAG}: ports {first!r} and {name!r} on net {port.net!r} "
                "differ only by case; SPICE is case-insensitive, so the two "
                "pins would be one node -- rename one"
            )


def require_port_pins(path: str | None, ports: Sequence[ResistancePort]) -> None:
    """The ``--resistance-subcircuit`` request check, run before any geometry
    is read: the flag needs declared ports, and each name must be a SPICE
    pin. Nothing is checked when the flag was not given."""
    if path is None:
        return
    if not ports:
        raise ExtractError(f"{FLAG} requires --resistance-port")
    check_pin_names(ports)


def _port_cards(
    graph: Mapping[str, Any],
) -> tuple[list[tuple[int, int, float]] | None, str | None]:
    """The ``(a, b, ohm)`` cards of one solved port matrix by terminal index,
    or the reason no deck can be written for it.

    Ports 0 ohm apart are one node: the matrix is reduced on one
    representative per node and every other member gets a 0 ohm card to its
    representative. The reduction takes no resistor floor, and the cards are
    verified again at the precision they are written."""
    matrix = graph["pair_resistance_ohm"]
    if _pair_matrix_unavailable(matrix):
        return None, "pair_resistance_unavailable"
    finite = [[float(value) for value in row] for row in matrix]
    nodes = electrical_nodes(finite, [(i,) for i in range(len(finite))])
    if nodes is None:
        return None, "singular_system"
    keep = [node[0][0] for node in nodes]
    cards: list[tuple[int, int, float]] = []
    if len(keep) > 1:
        projected = [[finite[i][j] for j in keep] for i in keep]
        reduced, reason = reduce_terminal_network(projected)
        if reduced is None:
            return None, reason
        cards = [
            (r.terminal_a, r.terminal_b, float(format(r.resistance_ohm, _DIGITS)))
            for r in reduced.resistors
        ]
        check = [NetworkResistor(a, b, ohm) for a, b, ohm in cards]
        if _verify_pair_resistances(check, projected):
            return None, "rounded_verification_failed"
    shorts = [(node[0][0], member[0], 0.0) for node in nodes for member in node[1:]]
    return [(keep[a], keep[b], ohm) for a, b, ohm in cards] + shorts, None


def _graph_refusal(graph: Mapping[str, Any]) -> tuple[str, str]:
    """``(reason, message)`` for a graph whose status is not ``ok``: its
    first diagnostic, else the status itself."""
    diagnostics = graph.get("diagnostics") or []
    if diagnostics:
        return str(diagnostics[0]["code"]), str(diagnostics[0]["message"])
    status = str(graph.get("status") or "not_measured")
    return status, f"its resistance graph status is {status}"


def _refuse_name_clashes(
    results: list[dict[str, Any]], circuit_names: Sequence[str]
) -> None:
    """Mark a written subcircuit ``not_written`` whose name SPICE would not
    keep distinct: it already names a subcircuit of this extraction, or
    another exported net derives the same name."""
    derived: dict[str, int] = {}
    for result in results:
        if result["status"] == "written":
            folded = result["name"].lower()
            derived[folded] = derived.get(folded, 0) + 1
    cells = {cell.lower() for cell in circuit_names}
    for result in results:
        if result["status"] != "written":
            continue
        taken = []
        if result["name"].lower() in cells:
            taken.append("a subcircuit of this extraction")
        if derived[result["name"].lower()] > 1:
            taken.append("another exported net")
        if taken:
            result.update(
                status="not_written",
                reason="name_collision",
                resistors=[],
                message=(
                    f"subcircuit name {result['name']!r} is also "
                    f"{' and '.join(taken)}; SPICE is case-insensitive and "
                    "keeps only the first definition of a name"
                ),
            )


def port_network_subcircuits(
    nets: Sequence[Mapping[str, Any]],
    ports: Sequence[ResistancePort],
    circuit_names: Sequence[str],
) -> list[dict[str, Any]]:
    """One entry per ``parasitics.nets[]`` row that carries declared ports,
    in that order: the subcircuit's name and pins, and either the resistors
    written or the ``reason`` and ``message`` why none were."""
    by_net: dict[str, list[ResistancePort]] = {}
    for port in ports:
        by_net.setdefault(port.net, []).append(port)
    results: list[dict[str, Any]] = []
    for entry in nets:
        net_ports = by_net.get(spice_safe_net_name(entry["net"]))
        if not net_ports:
            continue
        graph = entry.get("resistance_graph") or {}
        pins = [port.name for port in net_ports]
        name = safe_spice_name(spice_safe_net_name(entry["net"])) + NAME_SUFFIX
        cards = None
        if graph.get("status") == "ok":
            cards, reason = _port_cards(graph)
            message = _REASON_TEXT.get(reason) if reason else None
            detail = ((graph.get("diagnostics") or [{}])[0]).get("message")
            if message and detail:
                message = f"{detail} -- {message}"
        else:
            reason, message = _graph_refusal(graph)
        results.append(
            {
                "net": entry["net"],
                "name": name,
                "pins": pins,
                "status": "written" if cards is not None else "not_written",
                "reason": reason,
                "message": message,
                "resistors": [
                    {"a": pins[a], "b": pins[b], "resistance_ohm": ohm}
                    for a, b, ohm in cards or ()
                ],
                "instance_line": " ".join([f"X{name}", *pins, name]),
            }
        )
    _refuse_name_clashes(results, circuit_names)
    return results


def deck_text(
    subcircuits: Sequence[Mapping[str, Any]], temperature_note: str = ""
) -> str:
    """The deck: a comment header (its first line, which SPICE reads as the
    title), then every written subcircuit with its resistor cards."""
    lines = [
        f"* klt extract {FLAG}: the declared ports' resistor network (issue #10677)",
        "* one .SUBCKT per net; pins in --resistance-port declaration order",
        "* see docs/cli/extract.md, section: Declared-port resistor network export",
    ]
    if temperature_note:
        lines.append(temperature_note)
    for sub in subcircuits:
        lines.append(f".SUBCKT {sub['name']} {' '.join(sub['pins'])}")
        lines.extend(
            f"R{index} {r['a']} {r['b']} {format(r['resistance_ohm'], _DIGITS)}"
            for index, r in enumerate(sub["resistors"], 1)
        )
        lines.append(f".ENDS {sub['name']}")
    return "\n".join(lines) + "\n"


def write_port_network_deck(
    path: str | None,
    parasitic_nets: Any,
    ports: Sequence[ResistancePort],
    netlist: Any,
    warnings: list[str],
    *,
    temperature_note: str = "",
) -> dict[str, Any] | None:
    """Write the deck at ``path`` and return the report's
    ``resistance_subcircuit`` block, or ``None`` when the flag was not given.

    ``parasitic_nets`` is the parasitics pass's result, whose first member
    holds the measured ``parasitics.nets[]`` ground entries (``None`` without
    ``--parasitics``, which the flag needs), and ``netlist`` the extracted
    netlist, whose circuit names the derived subcircuit names are checked
    against. Every net not written appends one line to ``warnings`` in place.
    When no net qualifies no file is written and the block's ``path`` and
    ``sha256`` are ``None``."""
    if path is None:
        return None
    # parasitic_nets is set here: the flag requires --resistance-port, which
    # requires --resistance-graph, which requires --parasitics.
    subcircuits = port_network_subcircuits(
        parasitic_nets[0], ports, [circuit.name for circuit in netlist.each_circuit()]
    )
    for sub in subcircuits:
        if sub["status"] != "written":
            warnings.append(
                f"{FLAG}: net {sub['net']!r} not written "
                f"({sub['reason']}) -- {sub['message']}"
            )
    block: dict[str, Any] = {
        "path": None,
        "sha256": None,
        "subcircuits": subcircuits,
    }
    written = [sub for sub in subcircuits if sub["status"] == "written"]
    if not written:
        return block
    create_output_directory(path)
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(deck_text(written, temperature_note))
    except OSError as exc:
        raise OutputPathError(
            f"could not write the port network deck '{path}': {exc}", path, str(exc)
        ) from exc
    block.update(path=path, sha256=sha256_file(path))
    return block


def port_network_text(block: Mapping[str, Any] | None) -> list[str]:
    """Text-mode lines for the ``resistance_subcircuit`` block, none when the
    flag was not given."""
    from .cli._stdout_encoding import escaped

    if block is None:
        return []
    path = block.get("path")
    lines = [
        f"resistance_subcircuit: {render_path_field(path) if path else 'not written'}"
    ]
    for sub in block["subcircuits"]:
        head = f"  {escaped(sub['name'])} (net {escaped(sub['net'])})"
        lines.append(f"{head}: {sub['status']}")
        if sub["status"] == "written":
            pins = " ".join(escaped(pin) for pin in sub["pins"])
            lines.append(f"    pins: {pins}  resistors: {len(sub['resistors'])}")
            lines.append(f"    {escaped(sub['instance_line'])}")
        else:
            lines.append(f"    {sub['reason']}: {escaped(sub['message'])}")
    return lines
