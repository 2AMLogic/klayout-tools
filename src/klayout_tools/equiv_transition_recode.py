"""Re-encoding one side's state register per an FSM encoding map, on the
Yosys JSON export of the register-transition check (issue #12355; see
:mod:`klayout_tools.equiv_transition_fsm`).

:func:`parse_rows` reads one signal's ``.map`` rows and :func:`recode_signal`
replaces that register's flip-flops in a module by one per code bit, with the
gate cells (:class:`Logic`) that decode the old bits from the new ones and
encode the next state.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .equiv_transition_inversion import inverted_type, not_cell, reset_value
from .equiv_transition_latch import _gate
from .equiv_transition_map import _init_index
from .equiv_transition_miter import FF_TYPE_RE, LATCH_TYPE, _max_bit


@dataclass(frozen=True)
class _Row:
    """One ``.map`` line, both patterns least significant bit first."""

    gold: str
    gate: str

    @property
    def code(self) -> str:
        """The gate value encoding :attr:`gold`: a wildcard reads ``0``, as
        ``equiv_make``'s own encoder fills it."""

        return self.gate.replace("-", "0")

    def covers(self, code: str) -> bool:
        return all(p in ("-", c) for p, c in zip(self.gate, code, strict=True))


def parse_rows(entries: tuple[tuple[str, str], ...]) -> list[_Row] | str:
    """The map's rows for one signal, or why they cannot re-encode it."""

    rows = [_Row(gold[::-1], gate[::-1]) for gold, gate in entries]
    if any("-" in row.gold for row in rows):
        return "the map has a gold code with a wildcard"
    if len({row.gold for row in rows}) != len(rows):
        return "the map lists one gold code twice"
    for row in rows:
        if [other for other in rows if other.covers(row.code)] != [row]:
            return (
                f"the gate code {row.code[::-1]} of gold state {row.gold[::-1]} "
                "is not matched by that row alone"
            )
    return rows


class Logic:
    """Gate cells added to one module of the export, on fresh bits."""

    def __init__(self, module: dict[str, Any]) -> None:
        self.module = module
        self._next = _max_bit(module) + 1
        self._cells = 0

    def bit(self) -> int:
        bit, self._next = self._next, self._next + 1
        self.module["netnames"][f"$klt_fsm${bit}"] = {"hide_name": 1, "bits": [bit]}
        return bit

    def _add(self, cell: dict[str, Any]) -> None:
        self.module["cells"][f"$klt_fsm${self._cells}"] = cell
        self._cells += 1

    def cell(self, kind: str, inputs: dict[str, Any], output: int | None = None) -> int:
        output = self.bit() if output is None else output
        self._add(_gate(kind, inputs, output))
        return output

    def invert(self, bit: Any) -> int:
        output = self.bit()
        self._add(not_cell(bit, output))
        return output

    def _chain(self, kind: str, bits: list[Any], empty: str) -> Any:
        if not bits:
            return empty
        found = bits[0]
        for bit in bits[1:]:
            found = self.cell(kind, {"A": found, "B": bit})
        return found

    def all_of(self, bits: list[Any]) -> Any:
        return self._chain("$_AND_", bits, "1")

    def any_of(self, bits: list[Any]) -> Any:
        return self._chain("$_OR_", bits, "0")

    def match(self, bits: list[Any], pattern: str) -> Any:
        """Whether ``bits`` match ``pattern``, ``-`` matching anything."""

        return self.all_of(
            [
                bit if want == "1" else self.invert(bit)
                for bit, want in zip(bits, pattern, strict=True)
                if want != "-"
            ]
        )

    def only_one(self, bits: list[Any]) -> Any:
        seen, twice = bits[0], "0"
        for bit in bits[1:]:
            twice = self.any_of([twice, self.all_of([seen, bit])])
            seen = self.any_of([seen, bit])
        return self.all_of([seen, self.invert(twice)])


def _family(kind: str) -> str:
    """``kind`` with its reset value, if it names one, read as ``0``."""

    return str(inverted_type(kind)) if reset_value(kind) == 1 else kind


def _with_reset(kind: str, value: str) -> str:
    """The type of ``kind``'s family resetting to ``value``, or ``kind``
    itself for a type without a reset value."""

    zero = _family(kind)
    return str(inverted_type(zero)) if value == "1" else zero


def _controls(cell: dict[str, Any]) -> dict[str, Any]:
    return {
        port: bits[0]
        for port, bits in cell["connections"].items()
        if port not in ("D", "Q")
    }


def _state_flip_flops(
    module: dict[str, Any], signal: str, bits: list[Any]
) -> list[tuple[str, dict[str, Any]]] | str:
    """``(name, cell)`` of the flip-flop holding each bit of ``signal``, or why
    they are not one register."""

    flip_flops = {
        cell["connections"]["Q"][0]: (name, cell)
        for name, cell in module["cells"].items()
        if FF_TYPE_RE.match(cell["type"])
    }
    if signal in module["ports"]:
        return "it is a top-level port"
    if any(bit not in flip_flops for bit in bits):
        return "not every bit of it is a flip-flop output"
    if len(set(bits)) != len(bits):
        return "two of its bits are one flip-flop"
    found = [flip_flops[bit] for bit in bits]
    shapes = [(_family(cell["type"]), _controls(cell)) for _, cell in found]
    if any(shape != shapes[0] for shape in shapes):
        return "its flip-flops differ in type, clock or reset"
    if shapes[0][0] == LATCH_TYPE:
        return "it is held in latches"
    return found


def _encoded(rows: list[_Row], value: str) -> str | None:
    return next((row.code for row in rows if row.gold == value), None)


def _start_codes(
    rows: list[_Row], kinds: list[str], inits: list[set[str]]
) -> tuple[str | None, str | None] | str:
    """``(reset code, init code)`` of the re-encoded register from gold's reset
    values and declared initial values (``None`` where it has none), or why
    they have no code."""

    reset = initial = None
    values = [reset_value(kind) for kind in kinds]
    if values[0] is not None:
        value = "".join(str(v) for v in values)
        reset = _encoded(rows, value)
        if reset is None:
            return f"it resets to {value[::-1]}, which the map does not list"
    declared = [values - {"x"} for values in inits]
    if any(declared):
        if any(len(values) != 1 for values in declared):
            return "it declares an initial value on only some bits"
        value = "".join(next(iter(values)) for values in declared)
        initial = _encoded(rows, value)
        if initial is None:
            return f"it starts at {value[::-1]}, which the map does not list"
    return reset, initial


def recode_signal(
    logic: Logic, signal: str, rows: list[_Row]
) -> tuple[list[str], Any] | str:
    """Re-encode ``signal`` in ``logic``'s module: ``(new flip-flop cell names
    by code bit, "the state is a listed code")``, or why it cannot be."""

    module = logic.module
    bits = module["netnames"][signal]["bits"]
    if len(bits) != len(rows[0].gold):
        return f"it has {len(bits)} bit(s), the map's gold codes {len(rows[0].gold)}"
    found = _state_flip_flops(module, signal, bits)
    if isinstance(found, str):
        return found
    index = _init_index(module)
    kinds = [cell["type"] for _, cell in found]
    codes = _start_codes(rows, kinds, [index.get(bit, set()) for bit in bits])
    if isinstance(codes, str):
        return codes
    reset, initial = codes
    width = len(rows[0].gate)
    state = [logic.bit() for _ in range(width)]
    held = [logic.match(state, row.gate) for row in rows]
    data = [cell["connections"]["D"][0] for _, cell in found]
    matches = [logic.match(data, row.gold) for row in rows]
    listed = logic.any_of(matches)
    controls = _controls(found[0][1])
    for name, _ in found:
        del module["cells"][name]
    for position, bit in enumerate(bits):
        ones = [
            m for m, row in zip(held, rows, strict=True) if row.gold[position] == "1"
        ]
        logic.cell("$_BUF_", {"A": logic.any_of(ones)}, bit)
    names = []
    for position, q in enumerate(state):
        ones = [
            m for m, row in zip(matches, rows, strict=True) if row.code[position] == "1"
        ]
        value = logic.cell("$_MUX_", {"A": "x", "B": logic.any_of(ones), "S": listed})
        kind = kinds[0] if reset is None else _with_reset(kinds[0], reset[position])
        flip_flop = _gate(kind, {**controls, "D": value}, q)
        # `_gate` calls its output Y; a flip-flop's is Q.
        flip_flop["connections"]["Q"] = flip_flop["connections"].pop("Y")
        flip_flop["port_directions"]["Q"] = flip_flop["port_directions"].pop("Y")
        names.append(f"klt_fsm.{signal}.{position}")
        module["cells"][names[-1]] = flip_flop
    attributes = {} if initial is None else {"init": initial[::-1]}
    module["netnames"][signal] = {
        "hide_name": 0,
        "bits": state,
        "attributes": attributes,
    }
    return names, logic.only_one(held)
