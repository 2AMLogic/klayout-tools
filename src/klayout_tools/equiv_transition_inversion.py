"""Registers stored inverted, for the ``"yosys-sequential"`` engine's
register-transition check (issue #12065).

A library with only reset-to-0 flip-flops holds a bit that resets to 1
inverted, with an inverter on D and another on Q. The RTL name then sits on
the second inverter's output or nowhere at all, so no name identifies the
flip-flop. :func:`inverted_type` names the cell that resets to the other value,
and :class:`SimulatedPairing` guesses which flip-flop left over by the name map
is which, by random simulation (signature refinement, as in signal
correspondence). Leftover flip-flops of one shape start as one class holding
one value *relative to reset*; a class splits whenever its members compute
different next values or control inputs under that assumption, until nothing
splits. A true correspondence is never split, since every vector tried
satisfies it, but two registers no vector tells apart stay unpaired.

The pairing is only a hint. The comparison circuit still removes every
flip-flop and asserts every primary output and flip-flop input, inverted where
the pair is, so a wrong guess fails to prove.
"""

from __future__ import annotations

import json
import os
import random
import re
from collections import Counter
from collections.abc import Callable, Hashable, Iterable
from functools import cached_property, partial
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any

from ._yosys_script import yosys_path_token
from .equiv_transition_budget import Budget

if TYPE_CHECKING:
    from .equiv_transition_miter import StateBit

#: Artifacts of the gate-level export the simulation reads.
PAIRING_SCRIPT = "equiv_seq_transition_pairing.ys"
PAIRING_LOG = "equiv_seq_transition_pairing.log"
PAIRING_JSON = "equiv_seq_transition_pairing_design.json"

#: A one-bit flip-flop type that names its reset value: ``$_DFF_PN0_``,
#: ``$_DFFE_PN1P_``, ``$_SDFFCE_PP0N_``, ...
_RESET_TYPE_RE = re.compile(r"^(\$_S?DFF(?:E|CE)?_[NP][NP])([01])([NP]?_)$")

#: Vectors per simulation round (the bits of one Python int), and the rounds
#: in a row that must split nothing before the classes are final.
_WIDTH = 256
_ONES = (1 << _WIDTH) - 1
_QUIET_ROUNDS = 8

#: The gate-level cells ``techmap`` leaves, over ``A``, ``B`` and ``S``.
_CELLS: dict[str, Callable[..., int]] = {
    "$_BUF_": lambda a: a,
    "$_NOT_": lambda a: a ^ _ONES,
    "$_AND_": lambda a, b: a & b,
    "$_NAND_": lambda a, b: (a & b) ^ _ONES,
    "$_OR_": lambda a, b: a | b,
    "$_NOR_": lambda a, b: (a | b) ^ _ONES,
    "$_XOR_": lambda a, b: a ^ b,
    "$_XNOR_": lambda a, b: a ^ b ^ _ONES,
    "$_ANDNOT_": lambda a, b: a & (b ^ _ONES),
    "$_ORNOT_": lambda a, b: a | (b ^ _ONES),
    "$_MUX_": lambda a, b, s: (a & (s ^ _ONES)) | (b & s),
    "$_NMUX_": lambda a, b, s: ((a & (s ^ _ONES)) | (b & s)) ^ _ONES,
}

_Member = tuple[str, "StateBit"]
_Pair = tuple["StateBit", "StateBit", str]


def reset_value(kind: str) -> int | None:
    """The value the flip-flop type ``kind`` resets to, if it names one."""

    match = _RESET_TYPE_RE.match(kind)
    return int(match.group(2)) if match else None


def inverted_type(kind: str) -> str | None:
    """``kind`` with the other reset value: the flip-flop that holds the same
    bit inverted. ``None`` for a type without a reset value."""

    match = _RESET_TYPE_RE.match(kind)
    if not match:
        return None
    head, value, tail = match.groups()
    return f"{head}{1 - int(value)}{tail}"


def not_cell(bit: Any, output: int) -> dict[str, Any]:
    """The Yosys JSON cell driving ``output`` with the complement of ``bit``."""

    return {
        "hide_name": 1,
        "type": "$_NOT_",
        "parameters": {},
        "port_directions": {"A": "input", "Y": "output"},
        "connections": {"A": [bit], "Y": [output]},
    }


def inversion_hint(gold: Iterable[str], gate: Iterable[str]) -> str:
    """What to add to an incomplete map's reason, given the unpaired flip-flop
    types of each side: inversion, when gold has more of them resetting to one
    value than gate does and gate has some resetting to the other."""

    before = Counter(map(reset_value, gold))
    after = Counter(map(reset_value, gate))
    if not any(before[v] > after[v] and after[1 - v] for v in (0, 1)):
        return ""
    return (
        "; a possible cause is inverted storage (a register that resets to 1 "
        "mapped onto a reset-to-0 flip-flop, or the reverse), which can leave "
        "no stable name on the flip-flop's Q"
    )


def _split(items: list[Any], key: Callable[[Any], Hashable]) -> list[list[Any]]:
    groups: dict[Hashable, list[Any]] = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    return list(groups.values())


def _flip(state_bit: StateBit) -> int:
    """What turns a value relative to reset into the flip-flop's own."""

    return _ONES if reset_value(state_bit.type) == 1 else 0


def _shape(member: _Member) -> Hashable:
    state_bit = member[1]
    # The reset value is the polarity, not part of the shape.
    kind = _RESET_TYPE_RE.sub(r"\g<1>0\g<3>", state_bit.type)
    return kind, tuple(sorted(state_bit.inputs))


class _Side:
    """One gate-level module, its cells in evaluation order."""

    def __init__(self, module: dict[str, Any], flip_flops: set[str]) -> None:
        self.cells = module["cells"]
        self.inputs = {
            (name, index): bit
            for name, port in module["ports"].items()
            if port["direction"] == "input"
            for index, bit in enumerate(port["bits"])
        }
        gates = {
            cell["connections"]["Y"][0]: (
                _CELLS[cell["type"]],
                [cell["connections"][p][0] for p in "ABS" if p in cell["connections"]],
            )
            for name, cell in self.cells.items()
            if name not in flip_flops and cell["type"] != "$scopeinfo"
        }
        order = TopologicalSorter(
            {out: [b for b in bits if b in gates] for out, (_, bits) in gates.items()}
        ).static_order()
        self.order = [(out, *gates[out]) for out in order]

    def evaluate(
        self, inputs: dict[Any, int], states: dict[str, int]
    ) -> dict[Any, int]:
        """``{bit: values}`` for one round; ``x`` and undriven bits read 0."""

        values: dict[Any, int] = {"0": 0, "1": _ONES}
        values.update((bit, inputs.get(key, 0)) for key, bit in self.inputs.items())
        for cell, word in states.items():
            values[self.cells[cell]["connections"]["Q"][0]] = word
        for out, function, bits in self.order:
            values[out] = function(*[values.get(bit, 0) for bit in bits])
        return values


def _round(
    sides: dict[str, _Side], classes: list[list[_Member]], draw: Callable[[], int]
) -> dict[str, dict[Any, int]]:
    """Every net of both sides under one value relative to reset per class."""

    inputs = {key: draw() for key in sides["gold"].inputs}
    states: dict[str, dict[str, int]] = {"gold": {}, "gate": {}}
    for members in classes:
        word = draw()
        for side, state_bit in members:
            for register in state_bit.members:
                states[side][register.cell] = word ^ _flip(state_bit)
    return {name: side.evaluate(inputs, states[name]) for name, side in sides.items()}


def _signature(
    sides: dict[str, _Side], values: dict[str, dict[Any, int]], member: _Member
) -> Hashable:
    """``member``'s next value relative to reset and its control inputs."""

    side, state_bit = member
    register = state_bit.representative
    connections = sides[side].cells[register.cell]["connections"]
    return tuple(
        values[side].get(connections[port][0], 0)
        ^ (_flip(state_bit) if port == "D" else 0)
        for port in sorted(register.inputs)
    )


def _draw(rng: random.Random, turn: list[int]) -> int:
    """Uniform, mostly-zero and mostly-one vectors in turn, so that wide ANDs
    and ORs (enables, terminal counts) are exercised too."""

    word = rng.getrandbits(_WIDTH)
    if turn[0] % 3 == 1:
        word &= rng.getrandbits(_WIDTH) & rng.getrandbits(_WIDTH)
    elif turn[0] % 3 == 2:
        word |= rng.getrandbits(_WIDTH) | rng.getrandbits(_WIDTH)
    return word


def _refine(
    sides: dict[str, _Side],
    fixed: list[list[_Member]],
    leftover: list[_Member],
    expired: Callable[[], bool],
) -> list[list[_Member]] | None:
    """Split ``leftover`` into classes simulation cannot tell apart, with the
    name-paired ``fixed`` classes assumed; ``None`` once ``expired``."""

    rng = random.Random(0)  # one report per design, run after run
    turn = [0]
    classes = _split(leftover, _shape)
    quiet = 0
    while quiet < _QUIET_ROUNDS:
        if expired():
            return None
        values = _round(sides, fixed + classes, partial(_draw, rng, turn))
        signature = partial(_signature, sides, values)
        refined = [part for c in classes for part in _split(c, signature)]
        quiet = quiet + 1 if len(refined) == len(classes) else 0
        classes = refined
        turn[0] += 1
    return classes


class SimulatedPairing:
    """The register map's last resort for the flip-flops no name pairs. The
    Yosys run that lowers the analysis export to gates happens on first use
    and is charged to the check's budget with the simulation."""

    def __init__(
        self,
        design_path: str,
        *,
        output_dir: str,
        yosys_binary: str,
        run_yosys: Callable[..., Any],
        budget: Budget,
    ) -> None:
        self._design_path = design_path
        self._output_dir = output_dir
        self._yosys_binary = yosys_binary
        self._run_yosys = run_yosys
        self._budget = budget

    @cached_property
    def _lowered(self) -> dict[str, Any] | None:
        """The modules as gates, or ``None`` when they could not be had."""

        script = os.path.join(self._output_dir, PAIRING_SCRIPT)
        target = os.path.join(self._output_dir, PAIRING_JSON)
        try:
            with open(script, "w", encoding="utf-8") as handle:
                handle.write(
                    f"read_json {yosys_path_token(self._design_path)}\n"
                    f"techmap\nwrite_json {yosys_path_token(target)}\n"
                )
            if self._budget.remaining <= 0:
                return None
            timeout = max(round(self._budget.remaining, 3), 0.001)
            run = self._run_yosys(script, timeout, self._yosys_binary)
            self._budget.record_run(run, os.path.join(self._output_dir, PAIRING_LOG))
            if run.timed_out or run.returncode != 0:
                return None
            with open(target, encoding="utf-8") as handle:
                return json.load(handle)["modules"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def __call__(
        self, named: list[_Pair], gold: list[StateBit], gate: list[StateBit]
    ) -> list[_Pair]:
        """Pairs covering all of ``gold`` and ``gate``, each labelled by its
        gold flip-flop, or none. Only tried when the two are as many, one of
        them names a reset value and none is a latch: the lowered export still
        holds latches as latches, not transparent while open, so a latch is
        never guessed, only paired by name or as stated (issue #12095)."""

        bits = gold + gate
        if len(gold) != len(gate) or all(reset_value(b.type) is None for b in bits):
            return []
        if any(b.type.startswith("$_DLATCH") for b in bits):
            return []
        modules = self._lowered
        if modules is None:
            return []
        fixed = [[("gold", left), ("gate", right)] for left, right, _ in named]
        leftover = [("gold", b) for b in gold] + [("gate", b) for b in gate]
        members = leftover + [member for pair in fixed for member in pair]
        try:
            sides = {
                # Cell names are unique within a side only.
                side: _Side(
                    modules[side],
                    {r.cell for s, bit in members if s == side for r in bit.members},
                )
                for side in ("gold", "gate")
            }
            classes = _refine(sides, fixed, leftover, self._out_of_time)
        except (KeyError, TypeError, IndexError, CycleError):
            return []  # a cell this cannot evaluate: no hint
        if classes is None or any(
            sorted(side for side, _ in members) != ["gate", "gold"]
            for members in classes
        ):
            return []
        pairs = []
        for members in classes:
            found = dict(members)
            label = found["gold"].representative.label
            pairs.append((found["gold"], found["gate"], label))
        labels = [label for _, _, label in named + pairs]
        # Two comparisons under one label would overwrite each other.
        return pairs if len(set(labels)) == len(labels) else []

    def _out_of_time(self) -> bool:
        return self._budget.spent("pairing registers by simulation") is not None
