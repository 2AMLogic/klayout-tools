"""Reading the flip-flops out of the Yosys JSON export for the
``"yosys-sequential"`` engine's register-transition check (issue #8185):
which cells are state this proof models, and which public names identify a
register across two netlists. :mod:`klayout_tools.equiv_transition_map`
pairs what this returns.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from functools import cached_property
from itertools import product
from typing import Any

from .equiv_transition_inversion import _CELLS
from .equiv_transition_miter import FF_TYPE_RE, Register, StateBit

#: State this proof does not model, formal cells and identity cells, coarse
#: and ``simplemap`` form alike: their presence makes the pair unsupported.
_UNSUPPORTED_RE = re.compile(
    r"^\$(?:dff|adff|sdff|aldff|dlatch|adlatch|sr|ff|mem|fsm|any|all|assert|"
    r"assume|cover|live|fair|check|initstate|specify|tribuf|equiv|_DLATCH|"
    r"_ADLATCH|_DLATCHSR|_SR_|_TBUF)"
)

#: An auto-generated hierarchy component, e.g. the ``_34_`` of
#: ``xycontroller._34_.IQ``: an instance index the mapper assigns, which a
#: different mapping renumbers.
_AUTO_COMPONENT_RE = re.compile(r"^_\d+_$")

#: The hierarchy separator a flattened netlist's names commonly carry (P&R
#: tools write ``u_c/q``), read as this engine's own ``.`` when the exact
#: names leave the register map unusable (issue #11218).
_FLAT_SEPARATOR = "/"
_FLATTEN_SEPARATOR = "."


def _stable_keys(
    module: dict[str, Any], *, normalise_separator: bool = False
) -> dict[int, set[tuple[str, int]]]:
    """``{bit id: {(public stable name, bit index)}}`` for one module. A
    private name, a name with whitespace, or one with an auto-generated
    component identifies nothing across two netlists. With
    ``normalise_separator``, every ``/`` of a name reads as ``.`` first, so
    ``u_c/q`` and ``u_c.q`` are one name and the auto-generated-component
    rule judges the normalised name (``u_c/_34_/q`` identifies nothing)."""

    keys: dict[int, set[tuple[str, int]]] = {}
    for name, info in module["netnames"].items():
        unstable = bool(info.get("hide_name")) or name.startswith("$")
        if normalise_separator:
            name = name.replace(_FLAT_SEPARATOR, _FLATTEN_SEPARATOR)
        if unstable or name.split() != [name]:
            continue
        if any(_AUTO_COMPONENT_RE.match(part) for part in name.split(".")):
            continue
        for index, bit in enumerate(info["bits"]):
            if isinstance(bit, int):
                keys.setdefault(bit, set()).add((name, index))
    return keys


def _ports_of(directions: dict[str, str], way: str) -> list[str]:
    return [port for port, value in directions.items() if value == way]


def _register(
    cell: dict[str, Any], name: str, keys: dict[int, set[tuple[str, int]]]
) -> Register | None:
    """The flip-flop ``cell`` as a :class:`Register`, or ``None`` when its
    ports are not one single-bit output ``Q`` and single-bit inputs."""

    directions = cell.get("port_directions", {})
    connections = cell["connections"]
    if _ports_of(directions, "output") != ["Q"] or len(connections["Q"]) != 1:
        return None
    if set(directions.values()) - {"input", "output"}:
        return None
    inputs: dict[str, Any] = {}
    for port in _ports_of(directions, "input"):
        bits = connections.get(port)
        if not isinstance(bits, list) or len(bits) != 1:
            return None
        inputs[port] = bits[0]
    q = connections["Q"][0]
    if isinstance(q, int):
        return Register(name, cell["type"], q, inputs, frozenset(keys.get(q, ())))
    return None


def _registers(module: dict[str, Any]) -> tuple[list[Register], str | None]:
    """Every flip-flop of ``module``, or the reason the module is outside
    this proof's scope (any unsupported state, formal or identity cell, or a
    flip-flop whose ports are not the expected single-bit shape)."""

    keys = _stable_keys(module)
    registers: list[Register] = []
    for name, cell in module["cells"].items():
        kind = cell["type"]
        if kind == "$scopeinfo":
            continue
        if FF_TYPE_RE.match(kind):
            register = _register(cell, name, keys)
            if register is None:
                return [], f"flip-flop {name!r} ({kind}) has an unexpected port shape"
            registers.append(register)
        elif _UNSUPPORTED_RE.match(kind):
            return [], f"cell {name!r} of type {kind} is not modelled"
    return registers, None


def _normalised(registers: list[Register], module: dict[str, Any]) -> list[Register]:
    """``registers`` keyed by their stable names with every ``/`` read as
    ``.`` (issue #11218); the cells are unchanged, so only the keys move."""

    keys = _stable_keys(module, normalise_separator=True)
    return [
        replace(register, keys=frozenset(keys.get(register.q, ())))
        for register in registers
    ]


_SET_RESET = re.compile(r"\$_DFFSR_([NP])([NP])([NP])_")
_ASYNC = re.compile(r"\$_DFF_([NP])([NP])[01]_")


class AsyncControls:
    """Read a dual-control flip-flop as its single-control counterpart when
    one pin is permanently inactive. Only already paired registers need this
    comparison. Two matching dual-control cells still compare both pins, and
    a duplicate proof compares the original cells as stored.
    """

    def __init__(self, module: dict[str, Any]) -> None:
        self.module = module

    @cached_property
    def constants(self) -> dict[Any, int]:
        """Defined constants through one-bit gates, independent of every
        input and stored bit. Try each Boolean value for each unknown pin
        independently (including x/z and two pins on the same wire). A gate
        is constant only if every assignment gives the same value. For example,
        0 AND NOT x is 0, while x XOR x stays unknown. Revisit consumers
        only as their inputs become known. Other cell types are boundaries.
        """
        known: dict[Any, int] = {"0": 0, "1": 1}
        readers: dict[Any, list[tuple[Any, str, list[Any]]]] = defaultdict(list)
        for cell in self.module["cells"].values():
            kind = cell["type"]
            if kind not in _CELLS:
                continue
            pins = cell["connections"]
            output = pins["Y"][0]
            if not isinstance(output, int):
                continue  # Only wire IDs can acquire a value from a driver.
            inputs = [pins[p][0] for p in "ABS" if p in pins]
            gate = (output, kind, inputs)
            for bit in set(inputs):
                readers[bit].append(gate)
        pending = list(known)
        while pending:
            for output, kind, inputs in readers.get(pending.pop(), ()):
                if output in known:
                    continue
                choices = [(known[b],) if b in known else (0, 1) for b in inputs]
                # The shared gate functions evaluate packed words. Read bit zero.
                values = {_CELLS[kind](*args) & 1 for args in product(*choices)}
                if len(values) == 1:
                    known[output] = values.pop()
                    pending.append(output)
        return known

    def reduced(self, state: StateBit, mate: StateBit) -> StateBit:
        """Express the surviving control at the mate's R polarity. The miter
        complements the pin when their active levels differ. D, C, Q, init
        and the keys identifying the cell are those of the original register.
        """
        dual = _SET_RESET.fullmatch(state.type)
        single = _ASYNC.fullmatch(mate.type)
        if not dual or not single or dual[1] != single[1]:
            return state
        if any(
            r.type != state.type or set(r.inputs) != {"C", "D", "S", "R"}
            for r in state.members
        ):
            return state
        clock, set_level, reset_level = dual.groups()
        for drop, inactive, keep, level, value in (
            ("S", int(set_level == "N"), "R", reset_level, 0),
            ("R", int(reset_level == "N"), "S", set_level, 1),
        ):
            if all(
                self.constants.get(r.inputs[drop]) == inactive for r in state.members
            ):
                return StateBit(
                    tuple(
                        replace(
                            r,
                            type=f"$_DFF_{clock}{single[2]}{value}_",
                            inputs={
                                "C": r.inputs["C"],
                                "D": r.inputs["D"],
                                "R": r.inputs[keep],
                            },
                            inactive_control=drop,
                            invert_reset=level != single[2],
                        )
                        for r in state.members
                    )
                )
        return state
