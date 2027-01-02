"""A gate clock that is undefined in a map-based ``"yosys-sequential"`` proof
(issue #12502).

A map-based stage 1 models undefined values (``-undef``), and ``equiv_make``
makes the gate's readers of a paired net read the gold's value. Where the
gold leaves a clock enable undefined (a don't-care), the gate's clock gate
therefore reads ``x``. ``clk2fflogic`` detects a clock edge with an ``$eqx``,
which an ``x`` never matches: the model's flip-flop silently holds where the
netlist may load, and a wrong gate proves.

Two changes, for map-based runs only:

- :func:`clocked_model_lines` turns the edge detectors ``clk2fflogic`` adds
  into ``$eq``. A flip-flop whose clock is undefined is then undefined
  unless holding and loading agree, and a defined gold bit never equals an
  undefined gate bit. This is what makes the proof sound, whatever is paired
  and however the ``x`` reaches the clock.
- :func:`paired_clock_nets` finds the paired nets that can pass the gold's
  ``x`` to the clock of a gate register whose comparison failed: logic on the
  way to the clock in the gate, which an ``x`` can reach in the gold. On a
  retry the gate then reads its own. A failure that no such clock can explain
  unpairs none of them, so an unrelated retry leaves the clock alone. Every
  other net stays paired, and so does one that stores a value on either side:
  induction needs stored values to agree, and a netlist can hold the
  complement of a register, whose name is then on an inverter's output.
  Output ports also stay paired. :func:`clock_port_diagnostics` names those
  in the clock path when stage 1 ends unproven.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from typing import Any

from ._yosys_script import yosys_path_token
from .equiv_fsm_encoding import yosys_signal_name

#: The two modules as stage 1 pairs them, written beside the stage's netlist.
PAIR_DESIGN = "equiv_seq_pair.json"

#: Marks the ``$eqx`` cells the designs bring themselves, which keep their type.
_SOURCE_EQX = "klt_source_eqx"

_DIVISIONS = frozenset({"$div", "$mod", "$divfloor", "$modfloor"})

_PAIRED_RE = re.compile(r"^Presumably equivalent wires: .* -> (\S+)$", re.MULTILINE)


def _design_path(netlist_path: str) -> str:
    return os.path.join(os.path.dirname(netlist_path), PAIR_DESIGN)


def pair_export_lines(netlist_path: str, encfile: str | None) -> list[str]:
    """Export both modules for :func:`paired_clock_nets`, under a map."""

    if not encfile:
        return []
    path = yosys_path_token(_design_path(netlist_path))
    return ["select gold gate", f"write_json -selected {path}", "select -clear"]


def clocked_model_lines(encfile: str | None) -> list[str]:
    """``clk2fflogic``, and under a map its edge detectors made ``$eq``.

    ``clk2fflogic`` adds an ``$eqx`` per flip-flop and per memory write port
    and nowhere else, so every ``$eqx`` that was not there before it is one.
    Its other controls (latch enables, asynchronous resets) are muxes, which
    already leave the output undefined for an undefined select.
    """

    if not encfile:
        return ["clk2fflogic"]
    return [
        f"setattr -set {_SOURCE_EQX} 1 t:$eqx",
        "clk2fflogic",
        f"chtype -map $eqx $eq t:$eqx a:{_SOURCE_EQX} %d",
    ]


def _module(netlist_path: str, side: str) -> dict[str, Any]:
    """An exported module, or an empty one when there is no readable export:
    nothing is unpaired then, which can only leave a pair unproven."""

    try:
        with open(_design_path(netlist_path), encoding="utf-8") as handle:
            module = json.load(handle)["modules"][side]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return module if isinstance(module, dict) else {}


def reachable(start: Iterable[Any], edges: Mapping[Any, Iterable[Any]]) -> set[Any]:
    """``start`` and all that ``edges`` lead to, each once even in a loop."""

    pending = list(start)
    found: set[Any] = set()
    while pending:
        node = pending.pop()
        if node not in found:
            found.add(node)
            pending.extend(edges.get(node, ()))
    return found


def _clock_ports(ports: dict[str, Any]) -> list[str]:
    """The clock inputs of a flip-flop or a memory, none for another cell."""

    # Elsewhere ``C`` is a data input, as on ``$_AOI3_``.
    clocks = [port for port in ("CLK", "C") if "Q" in ports and port in ports]
    return clocks + [port for port in ("WR_CLK", "RD_CLK") if port in ports]


def _port_bits(cell: dict[str, Any], way: str) -> list[Any]:
    """The bits on the cell's ports of one direction."""

    ways = cell.get("port_directions", {})
    ports = cell.get("connections", {})
    return [bit for port in ports if ways.get(port) == way for bit in ports[port]]


def _clock_logic(
    module: dict[str, Any], registers: Iterable[str] | None = None
) -> set[Any]:
    """Bits that logic or a latch drives on the way to a clock of the cells
    named in ``registers``, or of any cell. A latch's inputs count because it
    passes them on while it is open."""

    sources: dict[Any, list[Any]] = {}
    clock_bits: list[Any] = []
    for name, cell in module.get("cells", {}).items():
        ports = cell.get("connections", {})
        if clocks := _clock_ports(ports):
            if registers is None or name in registers:
                clock_bits.extend(bit for port in clocks for bit in ports[port])
            continue
        inputs = _port_bits(cell, "input")
        sources.update(dict.fromkeys(_port_bits(cell, "output"), inputs))
    return reachable(clock_bits, sources).intersection(sources)


def _cells_behind(
    module: dict[str, Any], nets: Iterable[str], paired: set[Any]
) -> set[str] | None:
    """The cells that the gate's own value of ``nets`` depends on, through
    registers too. The search ends at a ``paired`` bit, as its readers read
    the gold's value. ``None`` if a net is not in the module, or none is
    given: the cells are then unknown."""

    named = [module.get("netnames", {}).get(name) for name in nets]
    if not named or None in named:
        return None
    inputs: dict[Any, list[Any]] = {}
    driver: dict[Any, list[Any]] = {}
    for name, cell in module.get("cells", {}).items():
        inputs["cell", name] = _port_bits(cell, "input")
        driver.update(dict.fromkeys(_port_bits(cell, "output"), [("cell", name)]))
    start = [
        node for net in named for bit in net["bits"] for node in driver.get(bit, ())
    ]
    own = {bit: node for bit, node in driver.items() if bit not in paired}
    return {node[1] for node in reachable(start, inputs | own) if node in inputs}


def _makes_x(cell: dict[str, Any]) -> bool:
    """Whether the output can be ``x`` while every input is defined: a select
    that can be out of range, or a division that can be by zero."""

    ports = cell.get("connections", {})
    operand = ports.get("B", ())
    if cell.get("type") in _DIVISIONS:
        return "1" not in operand
    if cell.get("type") != "$shiftx":
        return False
    signed = "1" in str(cell.get("parameters", {}).get("B_SIGNED", 0))
    if signed and operand[-1:] != ["0"]:  # It can be negative.
        return True
    highest = sum(1 << place for place, bit in enumerate(operand) if bit != "0")
    return highest + len(ports.get("Y", ())) > len(ports.get("A", ()))


def _undefined_bits(module: dict[str, Any]) -> set[Any]:
    """Bits that an ``x`` can reach through logic and latches: from a
    constant, a bit nothing drives, or a cell that makes one. The search
    stops at flip-flops and memories, as their outputs stay paired."""

    edges: dict[Any, list[Any]] = {}
    start: set[Any] = {"x", "z"}
    undriven = {
        bit
        for net in module.get("netnames", {}).values()
        for bit in net.get("bits", ())
        if isinstance(bit, int)
    }
    for port in module.get("ports", {}).values():
        if port.get("direction") != "output":
            undriven.difference_update(port.get("bits", ()))
    for name, cell in module.get("cells", {}).items():
        ports = cell.get("connections", {})
        outputs = _port_bits(cell, "output")
        undriven.difference_update(outputs)
        if "port_directions" not in cell:  # Any port may be an output.
            undriven.difference_update(*ports.values())
        if _clock_ports(ports):
            continue
        if _makes_x(cell):
            start.update(outputs)
        # Through a node per cell, as a wide cell has inputs x outputs edges.
        edges["cell", name] = outputs
        for bit in _port_bits(cell, "input"):
            edges.setdefault(bit, []).append(("cell", name))
    return reachable(start | undriven, edges)


def _held_bits(module: dict[str, Any]) -> set[Any]:
    """Bits that a flip-flop or a latch stores."""

    cells = module.get("cells", {}).values()
    return {bit for cell in cells for bit in cell.get("connections", {}).get("Q", ())}


def paired_clock_nets(netlist_path: str, stdout: str, failed: set[str]) -> set[str]:
    """Paired nets that can pass the gold's ``x`` to the clock of a gate
    register that a comparison in ``failed`` depends on, without those that
    pair stored values. The caller protects ports and mapped registers."""

    gold, gate = (_module(netlist_path, side) for side in ("gold", "gate"))
    gold_held, gate_held = _held_bits(gold), _held_bits(gate)
    undefined = _undefined_bits(gold) - gold_held
    pairs = {}
    for name in _PAIRED_RE.findall(stdout):
        key = yosys_signal_name(name)
        nets = [module.get("netnames", {}).get(key, {}) for module in (gold, gate)]
        if not any(net.get("hide_name", 1) for net in nets):
            pairs[name] = [net.get("bits", ()) for net in nets]
    read_from_gold = {bit for _, right in pairs.values() for bit in right}
    registers = _cells_behind(gate, failed, read_from_gold)
    clock_logic = _clock_logic(gate, registers) - gate_held
    # The modules number their bits separately.
    held = {("gold", bit) for bit in gold_held} | {("gate", bit) for bit in gate_held}
    # equiv_make blacklists entire wires. Keep a mixed bus unless every
    # stored bit in it also has a pair outside the candidates.
    candidates = {}
    for name, (left, right) in pairs.items():
        bits = {("gold", bit) for bit in left} | {("gate", bit) for bit in right}
        if any(
            a in undefined and b in clock_logic
            for a, b in zip(left, right, strict=False)
        ):
            candidates[name] = bits
        else:
            held -= bits
    return {name for name, bits in candidates.items() if held.isdisjoint(bits)}


def clock_port_diagnostics(
    netlist_path: str, encfile: str | None
) -> list[dict[str, str]]:
    """Name the output ports that reach a gate clock, for a map-based stage 1
    that left cells unproven: they stay paired, so the limit may be the cause."""

    module = {} if not encfile else _module(netlist_path, "gate")
    clock_logic = _clock_logic(module)
    ports = sorted(
        name
        for name, port in module.get("ports", {}).items()
        if port.get("direction") == "output"
        and not clock_logic.isdisjoint(port.get("bits", ()))
    )
    if not ports:
        return []
    return [
        {
            "severity": "warning",
            "code": "fsm_clock_reads_output_port",
            "message": (
                f"output port(s) {', '.join(ports)} reach the clock of a gate "
                "flip-flop. An output port stays paired, so the gate's clock "
                "logic reads the gold design's value of it, and while that "
                "value is undefined (a don't-care) the flip-flop is undefined "
                "in the proof and cannot be proven equal. If the gold design "
                "never leaves the port undefined, this is not why stage 1 "
                "left cells unproven."
            ),
        }
    ]
