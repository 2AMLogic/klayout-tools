"""Level-sensitive latches in the ``"yosys-sequential"`` engine's
register-transition check (issue #12095).

:func:`model_latches` rewrites every ``$_DLATCH_N_`` / ``$_DLATCH_P_`` cell of
the analysis export, in place, into a stored value and a next value:

* the latch's own Q bit, which keeps its names and ``init``, becomes the
  *stored* value, held by a state cell of type :data:`LATCH_TYPE` with inputs
  ``D`` and ``E``. ``E`` is the active-high transparency condition: an
  active-low latch gets an inverter on its enable, so both polarities are one
  type and are compared on when they are open;
* a new net, ``E ? D : stored``, is the latch's *output*, and everything that
  read Q (cells, other latches, flip-flop data, clock and reset, primary
  outputs) reads it instead. Logic is therefore compared with the latch
  transparent wherever it is open, gated clocks included.

The rest of the check then treats the state cell as it treats a flip-flop: it
is removed, the stored value is one shared input per mapped pair, and ``D`` and
``E`` are asserted equal.

Soundness. A latch's next stored value is the output it has now. With ``D``
and ``E`` proven equal for every stored value, flip-flop state and input, the
two sides' latch outputs are equal in every state, hence so is every net
computed from them, every flip-flop input and every next stored value: the
check's induction over flip-flops covers latches unchanged, from equal initial
states. The claim is as untimed as the rest of ``klt equiv``.

That argument needs each latch output to be a *function* of state and inputs.
A combinational path from a latch's output back to its own ``D`` or ``E``
breaks that: ``q = E ? ~q : stored`` has no solution while ``E`` is high, and a
solver given constraints nothing satisfies reports every assertion proven. So a
loop in the rewritten netlist makes the pair unsupported. This also refuses
loops that are never open all the way round (two latches of opposite phases
feeding each other): the check does not reason about which latches are open
together.

Only those two cell types are modelled. Latches with a set or reset
(``$_DLATCH_PP0_``, ``$_DLATCHSR_*``) and ``$_SR_*`` latches are left as they
are for the register map to refuse.
"""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from itertools import count
from typing import Any

from .equiv_transition_miter import FF_TYPE_RE, LATCH_TYPE, StateBit, _max_bit

#: The latch cells modelled, and whether each one's enable is active low.
_ACTIVE_LOW = {"$_DLATCH_N_": True, "$_DLATCH_P_": False}

#: State that stays unmodelled; it holds a value, so it closes no loop.
_OTHER_LATCHES = ("$_DLATCH", "$_SR_")


def _gate(kind: str, inputs: dict[str, Any], output: int) -> dict[str, Any]:
    """The Yosys JSON cell of one gate driving ``output``."""

    return {
        "hide_name": 1,
        "type": kind,
        "parameters": {},
        "port_directions": {**dict.fromkeys(inputs, "input"), "Y": "output"},
        "connections": {**{p: [b] for p, b in inputs.items()}, "Y": [output]},
    }


def _latches(module: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        name: cell
        for name, cell in module["cells"].items()
        if cell["type"] in _ACTIVE_LOW and isinstance(cell["connections"]["Q"][0], int)
    }


def _public_names(module: dict[str, Any]) -> dict[Any, str]:
    """``{bit: "name[index]"}``, the first public net name of each bit."""

    names: dict[Any, str] = {}
    for net, info in sorted(module["netnames"].items()):
        if not info.get("hide_name"):
            for index, bit in enumerate(info["bits"]):
                names.setdefault(bit, f"{net}[{index}]")
    return names


def _rewrite(
    module: dict[str, Any], latches: dict[str, dict[str, Any]]
) -> dict[str, tuple[str, int]]:
    """Split each of ``latches`` into its state cell and its output gate;
    returns ``{output gate's cell name: (latch cell name, Q bit)}``."""

    fresh = count(_max_bit(module) + 1)
    outputs = {cell["connections"]["Q"][0]: next(fresh) for cell in latches.values()}

    def read(bits: list[Any]) -> list[Any]:
        return [outputs.get(bit, bit) for bit in bits]

    for cell in module["cells"].values():
        directions = cell.get("port_directions", {})
        for port, bits in cell["connections"].items():
            if directions.get(port) != "output":
                cell["connections"][port] = read(bits)
    for port_info in module["ports"].values():
        if port_info["direction"] != "input":
            port_info["bits"] = read(port_info["bits"])

    added: dict[str, Any] = {}
    split: dict[str, tuple[str, int]] = {}
    for name, cell in latches.items():
        pins = cell["connections"]
        stored, data, enable = pins["Q"][0], pins["D"][0], pins["E"][0]
        if _ACTIVE_LOW[cell["type"]]:
            inverted = next(fresh)
            added[f"$klt_latch_enable.{name}"] = _gate(
                "$_NOT_", {"A": enable}, inverted
            )
            enable = inverted
        output = f"$klt_latch_output.{name}"
        added[output] = _gate(
            "$_MUX_", {"A": stored, "B": data, "S": enable}, outputs[stored]
        )
        split[output] = (name, stored)
        cell["type"] = LATCH_TYPE
        pins["E"] = [enable]
    module["cells"].update(added)
    return split


def _loop(module: dict[str, Any]) -> list[str] | None:
    """The cell names of one combinational loop of ``module``, or ``None``.
    Dependencies are per cell, so a multi-bit cell can only add a loop."""

    logic = {
        name: cell
        for name, cell in module["cells"].items()
        if cell["type"] != "$scopeinfo"
        and not FF_TYPE_RE.match(cell["type"])
        and not cell["type"].startswith(_OTHER_LATCHES)
    }
    driver: dict[int, str] = {}
    read: dict[str, list[Any]] = {name: [] for name in logic}
    for name, cell in logic.items():
        directions = cell.get("port_directions", {})
        for port, bits in cell["connections"].items():
            if directions.get(port) == "output":
                driver.update((bit, name) for bit in bits if isinstance(bit, int))
            else:
                read[name] += bits
    graph = {
        name: {driver[bit] for bit in bits if bit in driver}
        for name, bits in read.items()
    }
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        return exc.args[1]
    return None


def model_latches(document: dict[str, Any]) -> str | None:
    """Rewrite the latches of every module of the analysis export ``document``
    in place (see the module docstring); returns why the pair is unsupported,
    or ``None``. A module without a modelled latch is not touched."""

    try:
        found = [
            (side, module, _latches(module))
            for side, module in document["modules"].items()
        ]
    except (KeyError, TypeError, AttributeError, IndexError):
        return None  # nothing rewritten: `plan` reports what the export lacks
    for side, module, latches in found:
        if not latches:
            continue
        split = _rewrite(module, latches)
        loop = _loop(module)
        if loop:
            public = _public_names(module)
            members = [split[name] for name in loop if name in split]
            names = sorted({public.get(bit, latch) for latch, bit in members})
            through = f"transparent latch {', '.join(names[:4])}" if names else "logic"
            return (
                f"a combinational loop runs through {through} in {side}, so a "
                "latch output is not a function of the stored state"
            )
    return None


def input_kind(pairs: list[tuple[StateBit, StateBit, str]]) -> str:
    """Whose input bits the proof of ``pairs`` compared, for its message."""

    latched = any(left.type == LATCH_TYPE for left, _, _ in pairs)
    return "flip-flop and latch" if latched else "flip-flop"
