"""What a map-based ``"yosys-sequential"`` proof reads from the paired design
(issue #10176): the Yosys JSON export of ``equiv_make -encfile``'s module.

:func:`plan_proof` decides from it what
:mod:`klayout_tools.equiv_fsm_reset` has to prove, and adds to the export
what that proof needs:

- **The substitution.** ``equiv_make -encfile`` makes the gate's own logic
  read ``<signal>_encoded`` -- the state register decoded to the RTL's code
  and encoded again -- in place of the register. That is only the same
  circuit where the two agree. The decoder and encoder cells are copied into
  a module of their own, :data:`MAP_MODULE`, whose inputs are the gate
  register bits, so every register value can be tried.
- **The start.** The gold design's external reset contract -- the primary
  inputs that reset its flip-flops, with their active levels. Every other
  asynchronous reset net (the gate's own, or one computed by logic) is left
  for the proof to show that the contract implies it: holding such a net
  active would constrain the ordinary inputs behind it. Without any
  asynchronous reset, whether any register declares an initial value to
  start from.
- **Names.** Each net the proof addresses gets an alias net of its own
  (``klt_reset_0``), so a bit of a bus, an escaped identifier or a
  generate-block path never has to be spelled on a ``sat`` command line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: The paired module of the analysis.
MODULE = "equiv_reset"
#: The decoder/encoder alone, added to the export for the faithfulness proof.
MAP_MODULE = "klt_fsm_map"

#: The gate-level asynchronous-reset flip-flops the liberty reader and
#: ``simplemap`` emit (``$_DFF_PN0_``, ``$_DFFE_PP1N_``, ...): after the
#: clock letter comes the reset's polarity (``P`` active high, ``N`` low),
#: then the value it forces, then an enable's polarity when there is one.
_GATE_ASYNC_RE = re.compile(r"^\$_DFFE?_(?:P|N)(P|N)(?:0|1)(?:P|N)?_$")

#: Cells a reset may pass through between a primary input and a flip-flop,
#: and whether each inverts it. Any other cell is logic, not the input itself.
_WIRE_CELLS = {
    "$pos": False,
    "$_BUF_": False,
    "$not": True,
    "$_NOT_": True,
    "$logic_not": True,
}

#: Flip-flops with an asynchronous control this check does not read: a
#: separate set and reset, or an asynchronous load.
_UNREAD_RESET_RE = re.compile(r"^\$(?:dffsr|aldff|_DFFSR|_ALDFF)")


@dataclass(frozen=True)
class ProofPlan:
    """What to prove for one map-based pair."""

    signals: list[str]
    """The state registers the pairing re-encodes."""
    resets: dict[str, str]
    """``{reset input as a reader knows it: active level}``."""
    reset_nets: dict[str, str]
    """The same inputs by the alias the proof holds active."""
    state_nets: list[str]
    """Alias of each re-encoded register's gold side."""
    faithful: list[tuple[str, str]]
    """``(re-encoded, gate register)`` alias pairs of :data:`MAP_MODULE`."""
    implied_nets: dict[str, str]
    """``{alias: active level}`` of every other asynchronous reset net, which
    the proof must show is active whenever :attr:`reset_nets` are."""


#: Why there is no plan: ``("inconclusive", reason)``.
NoPlan = tuple[str, str]


def _netname(bits: list[Any]) -> dict[str, Any]:
    return {"hide_name": 0, "bits": bits, "attributes": {}}


def _int_bits(bits: list[Any]) -> list[int]:
    """``bits`` without the constant ones (``"0"``, ``"1"``, ``"x"``)."""

    return [bit for bit in bits if isinstance(bit, int)]


def _bits(module: dict[str, Any], net: str) -> set[int]:
    info = module["netnames"].get(net)
    return set() if info is None else set(_int_bits(info["bits"]))


def _compared(module: dict[str, Any], signal: str) -> bool:
    """Whether a ``$eqx`` compares the gold register with the gate register's
    decode."""

    gold, gate = _bits(module, f"{signal}_gold"), _bits(module, f"{signal}_decoded")
    return bool(gold and gate) and any(
        cell["type"] == "$eqx"
        and gold <= set(cell["connections"]["A"])
        and gate <= set(cell["connections"]["B"])
        for cell in module["cells"].values()
    )


def _port_bits(cell: dict[str, Any], direction: str) -> list[int]:
    return [
        bit
        for port, way in cell.get("port_directions", {}).items()
        if way == direction
        for bit in _int_bits(cell["connections"][port])
    ]


def _drivers(module: dict[str, Any]) -> dict[int, str]:
    """``{bit: name of the cell that drives it}``."""

    return {
        bit: name
        for name, cell in module["cells"].items()
        for bit in _port_bits(cell, "output")
    }


def _cone(
    module: dict[str, Any], roots: list[int], stops: set[int]
) -> dict[str, Any] | None:
    """The cells that compute ``roots`` from ``stops``, or ``None`` when some
    bit on the way has no driver -- the value then depends on something other
    than the state register."""

    drivers = _drivers(module)
    cells: dict[str, Any] = {}
    pending = list(roots)
    while pending:
        bit = pending.pop()
        if bit in stops:
            continue
        name = drivers.get(bit)
        if name is None:
            return None
        if name not in cells:
            cells[name] = module["cells"][name]
            pending.extend(_port_bits(cells[name], "input"))
    return cells


def _map_module(
    module: dict[str, Any], signals: list[str]
) -> tuple[dict[str, Any], list[tuple[str, str]]] | None:
    """:data:`MAP_MODULE` and the pairs to prove in it, or ``None`` when the
    re-encoded value cannot be isolated from the rest of the design."""

    netnames: dict[str, Any] = {}
    pairs: list[tuple[str, str]] = []
    state: list[int] = []
    roots: list[int] = []
    for index, signal in enumerate(signals):
        gate = module["netnames"][f"{signal}_gate"]["bits"]
        encoded = module["netnames"][f"{signal}_encoded"]["bits"]
        pair = (f"klt_encoded_{index}", f"klt_gate_{index}")
        netnames[pair[0]], netnames[pair[1]] = _netname(encoded), _netname(gate)
        pairs.append(pair)
        state += _int_bits(gate)
        roots += _int_bits(encoded)
    free = list(dict.fromkeys(state))
    cells = _cone(module, roots, set(free))
    if cells is None or not free:
        return None
    netnames["klt_state"] = _netname(free)
    ports = {"klt_state": {"direction": "input", "bits": free}}
    return {"ports": ports, "cells": cells, "netnames": netnames}, pairs


def _reset_nets(module: dict[str, Any]) -> dict[int, str] | str:
    """``{bit id of an asynchronous reset net: active level}``, or the reason
    the reset of some flip-flop cannot be read."""

    resets: dict[int, str] = {}
    for cell in module["cells"].values():
        kind = cell["type"]
        if _UNREAD_RESET_RE.match(kind):
            return f"a flip-flop of type {kind} has a reset this check does not read"
        if kind in ("$adff", "$adffe"):
            port, level = "ARST", cell["parameters"]["ARST_POLARITY"][-1]
        else:
            match = _GATE_ASYNC_RE.match(kind)
            if match is None:
                continue
            port, level = "R", "1" if match.group(1) == "P" else "0"
        bits = cell["connections"].get(port, [])
        if len(bits) == 1 and isinstance(bits[0], int):
            if resets.setdefault(bits[0], level) != level:
                return "two flip-flops reset from one net with opposite polarity"
    return resets


def _selected(name: str, info: dict[str, Any], bit: int) -> str:
    """``name``, with the declared index of ``bit`` when it is one of a bus."""

    bits = info["bits"]
    if len(bits) == 1:
        return name
    position = bits.index(bit)
    if info.get("upto"):
        position = len(bits) - 1 - position
    return f"{name}[{info.get('offset', 0) + position}]"


def _inputs(module: dict[str, Any]) -> dict[int, str]:
    """``{primary input bit: its port}``."""

    return {
        bit: name
        for name, info in module["ports"].items()
        if info["direction"] == "input"
        for bit in _int_bits(info["bits"])
    }


def _net_name(module: dict[str, Any], bit: int) -> str:
    """How a reader knows an input bit: by its port. ``equiv_make`` drops a
    port's declared index range, which its ``<port>_gold`` copy keeps."""

    name = _inputs(module)[bit]
    declared = module["netnames"].get(f"{name}_gold", module["ports"][name])
    return _selected(name, declared, bit)


def _from_input(module: dict[str, Any], bit: int, level: str) -> tuple[int, str] | None:
    """``(input bit, level)`` holding net ``bit`` at ``level``, when the net is
    a primary input directly or through inverters and buffers alone."""

    inputs, drivers = _inputs(module), _drivers(module)
    seen: set[int] = set()
    while bit not in inputs:
        if bit in seen or bit not in drivers:
            return None
        seen.add(bit)
        cell = module["cells"][drivers[bit]]
        inverts = _WIRE_CELLS.get(cell["type"])
        if inverts is None:
            return None
        source, out = cell["connections"]["A"], cell["connections"]["Y"]
        if len(source) != len(out) or not isinstance(source[out.index(bit)], int):
            return None
        bit = source[out.index(bit)]
        if inverts:
            level = "0" if level == "1" else "1"
    return bit, level


def _reset_contract(module: dict[str, Any]) -> dict[int, str] | str:
    """The gold design's external asynchronous reset, ``{primary input bit:
    active level}``, or the reason it cannot be read. A gate's own reset and a
    reset computed by logic are never part of it."""

    gold = {
        name: cell for name, cell in module["cells"].items() if name.endswith("_gold")
    }
    resets = _reset_nets({"cells": gold})
    if isinstance(resets, str):
        return resets
    contract: dict[int, str] = {}
    for bit, level in resets.items():
        source = _from_input(module, bit, level)
        if source is not None and contract.setdefault(*source) != source[1]:
            return "two gold flip-flops reset on opposite levels of one input"
    return contract


def _initialized(module: dict[str, Any]) -> bool:
    return any(
        {"0", "1"} & set(str(info.get("attributes", {}).get("init", "")))
        for info in module["netnames"].values()
    )


def _start(module: dict[str, Any]) -> tuple[dict[int, str], dict[int, str]] | str:
    """``(contract, resets)``: the reset inputs to hold and every asynchronous
    reset net of the pair; or why no corresponding start can be established."""

    resets = _reset_nets(module)
    if isinstance(resets, str):
        return resets
    contract = _reset_contract(module)
    if isinstance(contract, str):
        return contract
    if resets and not contract:
        return (
            "no reset contract can be established: no asynchronous reset of the "
            "gold design is a primary input (directly or inverted), and holding "
            "an internal reset net active could exclude legal input values"
        )
    if not resets and not _initialized(module):
        return (
            "no corresponding start can be established: no flip-flop has an "
            "asynchronous reset and no register declares an initial value (a "
            "synchronous reset is folded into the next-state logic and cannot "
            "be identified)"
        )
    return contract, resets


def plan_proof(
    document: dict[str, Any], signals: tuple[str, ...], encoders: list[str]
) -> ProofPlan | NoPlan:
    """The proof plan for the analysis export ``document``, which gains the
    alias nets and :data:`MAP_MODULE` the plan refers to; or why there is
    none. ``encoders`` lists the encoders Yosys reported creating."""

    module = document["modules"][MODULE]
    recoded = [
        signal for signal in signals if f"{signal}_encoded" in module["netnames"]
    ]
    if set(encoders) != set(recoded):
        return "inconclusive", (
            "the encoders reported by equiv_make do not match the encoding map "
            "and the paired design"
        )
    if not recoded:
        return "inconclusive", (
            "the encoding map re-encoded no state register of the flattened "
            "pair, so nothing establishes that the two correspond from their "
            "start (a state machine in a submodule keeps its bare signal name "
            "in the map, while the flattened netlists carry the "
            "instance-qualified one)"
        )
    if not all(_compared(module, signal) for signal in recoded):
        return "inconclusive", (
            "the pairing re-encodes a state register it does not compare with "
            "the gold's"
        )
    start = _start(module)
    if isinstance(start, str):
        return "inconclusive", start
    contract, resets = start
    isolated = _map_module(module, recoded)
    if isolated is None:
        return "inconclusive", (
            "the re-encoded state cannot be isolated from the rest of the design"
        )
    named: dict[str, str] = {}
    reset_nets: dict[str, str] = {}
    for index, (bit, level) in enumerate(contract.items()):
        alias = f"klt_reset_{index}"
        module["netnames"][alias] = _netname([bit])
        reset_nets[alias] = level
        named[_net_name(module, bit)] = level
    others = [item for item in resets.items() if item not in contract.items()]
    implied: dict[str, str] = {}
    for index, (bit, level) in enumerate(others):
        alias = f"klt_implied_{index}"
        module["netnames"][alias] = _netname([bit])
        implied[alias] = level
    state_nets = [f"klt_state_{index}" for index in range(len(recoded))]
    for alias, signal in zip(state_nets, recoded, strict=True):
        module["netnames"][alias] = _netname(
            list(module["netnames"][f"{signal}_gold"]["bits"])
        )
    document["modules"][MAP_MODULE] = isolated[0]
    return ProofPlan(recoded, named, reset_nets, state_nets, isolated[1], implied)
