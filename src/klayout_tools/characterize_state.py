"""``ff``/``latch`` **state** groups for ``klt characterize`` (issue #11269):
the Liberty description of a sequential cell's stored state.

A sequential cell's timing arcs say how fast its outputs move, not what the
cell *is*. Without an ``ff (IQ, IQN)`` group and an output ``function`` that
names ``IQ``/``IQN``, Yosys' ``dfflibmap`` maps no flop from the file, so a
synthesis against the library cannot use the cell. The group is derived from
what the request already states -- each output's ``function`` is its
**next-state expression** over the data pins -- plus, for the async pins,
each output's **measured** forced level
(:mod:`klayout_tools.characterize_async`).

Three rules, all or nothing. When any fails, no group and no sequential
output ``function`` is emitted and the timing arcs are unchanged:

- **one state.** Every output is the stored state or its complement: its
  next-state expression equals the first output's, or its negation, over the
  whole data-pin cube. The first output is ``IQ`` -- or ``IQN`` when its
  expression is a top-level negation, which moves the ``!`` into the role and
  leaves ``next_state`` itself positive.
- **no dangling input.** Every input pin is the clock/enable, a declared
  async pin, or named by the ``next_state`` expression. An input the group
  never names (one tied by ``static_inputs``) is a pin no reader can drive.
- **async pins agree.** Each declared async pin forces *every* output, to
  one level for ``IQ`` (read through the ``IQ``/``IQN`` roles) that matches
  its ``kind``: ``clear`` drives ``IQ`` low, ``preset`` drives it high. An
  output a set/reset spares is not that state, and a declared pin missing
  from the group would describe a flop without that set or reset.

Conditions are strict Boolean expressions, as Yosys reads them: an
active-low pin appears negated (``clear : "!R"``, ``enable : "!G"``,
``clocked_on : "!CLK"``). Set-vs-reset priority is not measured, so
``clear_preset_var1``/``var2`` are never written.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import liberty_writer
from .characterize_arcs import (
    FunctionError,
    _enumerate_assignments,
    _Not,
    parse_function,
)


@dataclass(frozen=True)
class SequentialState:
    """A sequential cell's state group and what it implies for its pins."""

    #: The ``ff``/``latch`` group, or ``None`` when the cell has none.
    group: liberty_writer.StateGroup | None
    #: ``{output pin: "IQ" | "IQN"}``. Empty for a combinational cell, whose
    #: pins keep their own ``function``; an output maps to ``None`` when the
    #: cell is sequential but its state cannot be described.
    functions: Mapping[str, str | None]


def resolve_state(
    cell: dict[str, Any], async_arcs: dict[str, Any] | None = None
) -> SequentialState:
    """Derive a cell's state group and the ``function`` of each output pin.

    ``async_arcs`` is the propagation deck's result
    (``result["async_arcs"]``), whose ``measured`` records carry each
    declared pin's forced level per output.
    """
    clock = cell["clock_pin"]
    if clock is None:
        return SequentialState(None, {})
    outputs = tuple(pin for pin in cell["pins"] if pin["direction"] == "output")
    omitted = SequentialState(None, dict.fromkeys(pin["name"] for pin in outputs))
    async_pins = cell["async_pins"]
    async_names = {spec.pin for spec in async_pins}
    data_pins = tuple(
        name for name in cell["input_pins"] if name != clock and name not in async_names
    )
    allowed = frozenset(data_pins)
    try:
        exprs = tuple(
            parse_function(pin["function"], allowed_pins=allowed) for pin in outputs
        )
    except FunctionError:
        return omitted

    named = tuple(
        name for name in data_pins if any(name in expr.pins for expr in exprs)
    )
    tables = [_truth_table(expr, named) for expr in exprs]
    state, complement = tables[0], _complement(tables[0])
    if any(table not in (state, complement) for table in tables):
        return omitted
    if not set(data_pins) <= exprs[0].pins:
        return omitted

    negated = isinstance(exprs[0], _Not)
    functions = {
        pin["name"]: "IQN" if (table == state) is negated else "IQ"
        for pin, table in zip(outputs, tables, strict=True)
    }
    next_state = outputs[0]["function"].strip()
    if negated:
        next_state = _unnegate(next_state)
    control = clock if cell["clock_edge"] == "rising" else f"!{clock}"
    if cell["latch"]:
        group = liberty_writer.StateGroup(
            kind="latch", enable=control, data_in=next_state
        )
    else:
        conditions = _async_conditions(cell, functions, async_arcs)
        if conditions is None:
            return omitted
        group = liberty_writer.StateGroup(
            kind="ff",
            clocked_on=control,
            next_state=next_state,
            clear=conditions.get("clear"),
            preset=conditions.get("preset"),
        )
    return SequentialState(group, functions)


def _truth_table(expr: Any, pins: tuple[str, ...]) -> tuple[bool, ...]:
    """``expr``'s value at every assignment of ``pins``, in enumeration order."""
    return tuple(
        expr.evaluate(dict(assignment)) for assignment in _enumerate_assignments(pins)
    )


def _complement(table: tuple[bool, ...]) -> tuple[bool, ...]:
    return tuple(not value for value in table)


def _unnegate(text: str) -> str:
    """The operand of a top-level negation: ``"!D"``, ``"D'"`` and ``"(!D)"``
    all give ``"D"``. A parsed root is a negation in exactly these shapes."""
    body = text.strip()
    if body.startswith("!"):
        return body[1:].strip()
    if body.endswith("'"):
        return body[:-1].rstrip()
    return _unnegate(body[1:-1])


def _forced_by(async_arcs: dict[str, Any] | None, pin: str) -> dict[str, set[bool]]:
    """``{output: the levels the deck saw ``pin`` drive it to}``."""
    forced: dict[str, set[bool]] = {}
    for entry in (async_arcs or {}).get("measured") or ():
        if entry["case"].pin == pin:
            forced.setdefault(entry["case"].output_pin, set()).add(entry["out_rising"])
    return forced


def _async_conditions(
    cell: dict[str, Any],
    functions: Mapping[str, str],
    async_arcs: dict[str, Any] | None,
) -> dict[str, str] | None:
    """``{"clear": ..., "preset": ...}`` over the declared async pins, pins of
    one kind OR-ed together; ``None`` unless every pin forces every output to
    the level its ``kind`` says."""
    conditions: dict[str, list[str]] = {}
    for spec in cell["async_pins"]:
        forced = _forced_by(async_arcs, spec.pin)
        iq_high = set()
        for output, role in functions.items():
            levels = forced.get(output, set())
            if len(levels) != 1:
                return None
            # An IQN output is the complement of the state.
            iq_high.add(levels.pop() == (role == "IQ"))
        if len(iq_high) != 1:
            return None
        kind = "preset" if iq_high.pop() else "clear"
        if kind != spec.kind:
            return None
        pin = spec.pin if spec.active_level else f"!{spec.pin}"
        conditions.setdefault(kind, []).append(pin)
    return {kind: " + ".join(pins) for kind, pins in conditions.items()}
