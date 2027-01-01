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
- :func:`paired_clock_nets` finds combinational logic on the way to a gate
  clock. On a retry the gate can then read its own enable. The search
  crosses latches and stops at flip-flops. Both kinds of storage keep their
  pairing because induction needs their values to agree while they hold.
  Output ports also stay paired. :func:`clock_port_diagnostics` names those
  in the clock path when stage 1 ends unproven.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from ._yosys_script import yosys_path_token

#: The gate module as stage 1 pairs it, written beside the stage's netlist.
GATE_DESIGN = "equiv_seq_gate.json"

#: Marks the ``$eqx`` cells the designs bring themselves, which keep their type.
_SOURCE_EQX = "klt_source_eqx"

_PAIRED_RE = re.compile(r"^Presumably equivalent wires: .* -> (\S+)$", re.MULTILINE)


def _design_path(netlist_path: str) -> str:
    return os.path.join(os.path.dirname(netlist_path), GATE_DESIGN)


def gate_export_lines(netlist_path: str, encfile: str | None) -> list[str]:
    """Export the ``gate`` module for :func:`paired_clock_nets`, under a map."""

    if not encfile:
        return []
    path = yosys_path_token(_design_path(netlist_path))
    return ["select gate", f"write_json -selected {path}", "select -clear"]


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


def _gate_module(netlist_path: str) -> dict[str, Any]:
    """The exported module, or an empty one when there is no readable export:
    nothing is unpaired then, which can only leave a pair unproven."""

    try:
        with open(_design_path(netlist_path), encoding="utf-8") as handle:
            module = json.load(handle)["modules"]["gate"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return module if isinstance(module, dict) else {}


def clock_fanin(clocks: list[Any], sources: dict[Any, list[Any]]) -> set[Any]:
    """Follow the drivers of clock bits, visiting each bit once even in a loop.

    The reset check supplies drivers through flip-flops too. Stage 1 stops
    there to preserve the induction's register correspondences.
    """

    pending = clocks.copy()
    cone: set[Any] = set()
    while pending:
        bit = pending.pop()
        if bit not in cone:
            cone.add(bit)
            pending.extend(sources.get(bit, ()))
    return cone


def _clock_nets(module: dict[str, Any], *, include_latches: bool = False) -> set[str]:
    """Named nets driven by logic on a gate clock path. Include latch
    outputs for port diagnostics only, never to unpair them as clock logic."""

    sources: dict[Any, list[Any]] = {}
    clock_bits: list[Any] = []
    held: set[Any] = set()
    for cell in module.get("cells", {}).values():
        ports = cell.get("connections", {})
        ways = cell.get("port_directions", {})
        # Elsewhere ``C`` is a data input, as on ``$_AOI3_``.
        clocks = [port for port in ("CLK", "C") if "Q" in ports and port in ports]
        clocks += [port for port in ("WR_CLK", "RD_CLK") if port in ports]
        if clocks:
            clock_bits.extend(bit for port in clocks for bit in ports[port])
            continue
        # A latch can pass an undefined enable while transparent, but its
        # Q is state while closed. Follow its inputs even when keeping Q.
        if not include_latches:
            held.update(ports.get("Q", ()))
        inputs = [
            bit for port in ports if ways.get(port) == "input" for bit in ports[port]
        ]
        for port in ports:
            if ways.get(port) == "output":
                sources.update(dict.fromkeys(ports[port], inputs))
    cone = clock_fanin(clock_bits, sources)
    cone.intersection_update(sources)
    cone.difference_update(held)
    return {
        name
        for name, net in module.get("netnames", {}).items()
        if not net.get("hide_name") and not cone.isdisjoint(net.get("bits", ()))
    }


def paired_clock_nets(netlist_path: str, stdout: str) -> set[str]:
    """Paired combinational nets that feed a clock, even through a latch.
    The caller protects ports and mapped registers from refinement."""

    return _clock_nets(_gate_module(netlist_path)) & set(_PAIRED_RE.findall(stdout))


def clock_port_diagnostics(
    netlist_path: str, encfile: str | None
) -> list[dict[str, str]]:
    """Name the output ports that reach a gate clock, for a map-based stage 1
    that left cells unproven: they stay paired, so the limit may be the cause."""

    module = {} if not encfile else _gate_module(netlist_path)
    ports = sorted(
        _clock_nets(module, include_latches=True) & module.get("ports", {}).keys()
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
