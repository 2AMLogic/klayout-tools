"""How each bit of the ``klt equiv`` opaque cut's instance is fed, on each side
(issue #10869).

``expose -evert`` turns the instance's inputs into outputs the two-state proof
compares. Inspect the elaborated design before the cut can hide an open pin,
a conditional high-impedance or unknown value, or a second driver.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD

#: Cells that drive their output only while enabled.
_TRISTATE_CELLS = ("$tribuf", "$_TBUF_")


def check_output_drivers(
    top_module: dict[str, Any],
    instance: str,
    ports: dict[str, Any],
    connections: dict[str, list[Any]],
    label: str,
) -> None:
    """Each connected macro output must be the sole driver of its net."""
    drivers = Counter(
        bit
        for cell in top_module.get("cells", {}).values()
        for bit in _cell_bits(cell)[2]
    )
    drivers.update(_top_inputs(top_module))
    for name, port in ports.items():
        if port["direction"] == "output":
            for index, bit in enumerate(connections.get(name, ())):
                # JSON shares bit IDs for aliases and uses strings for
                # constants. Count before expose or opt can lose a driver.
                if isinstance(bit, str) or drivers[bit] > 1:
                    raise EquivError(
                        f"{CUT_FIELD} '{instance}': output '{name}' bit {index} "
                        f"on {label} shares its net with another driver; "
                        "the cut needs the macro to drive this net alone"
                    )


def _top_inputs(top_module: dict[str, Any]) -> set[Any]:
    return {
        bit
        for port in top_module.get("ports", {}).values()
        if port.get("direction") != "output"
        for bit in port["bits"]
    }


def pin_states(
    top_module: dict[str, Any],
    connections: dict[str, list[Any]],
    declared: dict[str, int],
    opaque: frozenset[str],
) -> dict[str, tuple[str, ...]]:
    """How each declared bit of the instance is fed: ``"driven"`` (a constant
    0/1, a top input or some cell's output), ``"x"``, ``"open"`` (not
    connected, ``z``, or a net nothing drives), ``"floating"`` (logic that
    a ``z``, an undriven net or a tristate buffer feeds), or ``"unknown"``
    (logic that can receive an ``x``).

    ``opaque`` names the blackbox module types, which neither float nor pass
    floating on: their outputs are not functions of anything known.
    """
    inputs = _top_inputs(top_module)
    cells = [_cell_bits(cell) for cell in top_module.get("cells", {}).values()]
    driven = {bit for _, _, outputs in cells for bit in outputs}
    transparent = [cell for cell in cells if cell[0] not in opaque]
    floating = _affected_bits(transparent, driven | inputs, top_module, "z")
    unknown = _affected_bits(transparent, driven | inputs, top_module, "x")

    def state(bit: Any) -> str:
        if bit in ("0", "1"):
            return "driven"
        if bit in floating:
            return "floating"
        if bit in unknown:
            return "unknown"
        if bit in driven or bit in inputs:
            return "driven"
        return "x" if bit == "x" else "open"

    pins: dict[str, tuple[str, ...]] = {}
    for name, width in declared.items():
        bits = list(connections.get(name, ()))[:width]
        pins[name] = tuple(map(state, bits)) + ("open",) * (width - len(bits))
    return pins


def _cell_bits(cell: dict[str, Any]) -> tuple[str, list[Any], list[Any]]:
    """A cell's ``(type, input bits, driven bits)``; constants drive nothing."""
    directions = cell.get("port_directions", {})
    connections = cell.get("connections", {})
    parameters = cell.get("parameters", {})
    kind = str(cell.get("type"))
    read: list[Any] = []
    written: list[Any] = []
    for name, bits in connections.items():
        if directions.get(name) == "input":
            read += bits
        else:
            written += [bit for bit in bits if isinstance(bit, int)]
    # Memory read clocks and their stored reset/init words may contain
    # placeholders for inactive features. Ordinary flop reset values are
    # treated conservatively as possible data.
    if kind == "$mem_v2":
        read = _memory_inputs(connections, directions, parameters)
    stored = parameters.get("ARST_VALUE", "") + parameters.get("SRST_VALUE", "")
    read.extend(value for value in ("x", "z") if value in stored)
    return kind, read, written


def _memory_inputs(
    connections: dict[str, list[Any]],
    directions: dict[str, str],
    parameters: dict[str, str],
) -> list[Any]:
    """Include memory contents and the values of active clock and reset ports."""
    clocks = {
        "RD_CLK": parameters["RD_CLK_ENABLE"],
        "WR_CLK": parameters["WR_CLK_ENABLE"],
    }
    read = [
        bit
        for name, bits in connections.items()
        if directions[name] == "input"
        for index, bit in enumerate(bits)
        if name not in clocks or clocks[name][-1 - index] == "1"
    ]
    width = int(parameters["WIDTH"], 2)
    stored = parameters["INIT"]
    for name, enables in (
        ("RD_INIT_VALUE", reversed(clocks["RD_CLK"])),
        ("RD_ARST_VALUE", connections["RD_ARST"]),
        ("RD_SRST_VALUE", connections["RD_SRST"]),
    ):
        words = parameters[name]
        for index, enable in enumerate(enables, start=1):
            if enable != "0":
                end = len(words) - (index - 1) * width
                stored += words[end - width : end]
    read.extend(value for value in ("x", "z") if value in stored)
    if "1" in parameters["RD_COLLISION_X_MASK"]:
        read.append("x")
    return read


def _initial_bits(module: dict[str, Any], state: str) -> set[Any]:
    """Yosys puts a register's initial value on its Q net, MSB first."""
    return {
        bit
        for net in module.get("netnames", {}).values()
        for bit, value in zip(
            net["bits"],
            reversed(net.get("attributes", {}).get("init", "")),
            strict=False,
        )
        if value == state
    }


def _affected_bits(
    cells: list[tuple[str, list[Any], list[Any]]],
    sourced: set[Any],
    top_module: dict[str, Any],
    state: str,
) -> set[Any]:
    """Propagate possible high impedance or unknown values through logic."""
    affected = _initial_bits(top_module, state)
    readers: dict[Any, list[int]] = {}
    pending: list[int] = []
    for index, (kind, read, _) in enumerate(cells):
        if (state == "z" and kind in _TRISTATE_CELLS) or any(
            bit == state
            or bit in affected
            or (state == "z" and isinstance(bit, int) and bit not in sourced)
            for bit in read
        ):
            pending.append(index)
        for bit in read:
            readers.setdefault(bit, []).append(index)
    while pending:
        for bit in cells[pending.pop()][2]:
            if bit not in affected:
                affected.add(bit)
                pending += readers.get(bit, ())
    return affected


def match_pins(
    instance: str,
    ports: dict[str, tuple[str, int]],
    gold: dict[str, tuple[str, ...]],
    gate: dict[str, tuple[str, ...]],
) -> None:
    """Refuse conditional floating or unknown pins and mismatched static drives."""
    for name, (direction, width) in sorted(ports.items()):
        if direction != "input":
            continue
        states = zip(gold[name][:width], gate[name][:width], strict=True)
        for bit, (gold_state, gate_state) in enumerate(states):
            where = f"{CUT_FIELD} '{instance}': input '{name}' bit {bit}"
            for label, state in (("gold", gold_state), ("gate", gate_state)):
                if state == "floating":
                    raise EquivError(
                        f"{where} is fed on {label} through a tristate, 'z' or "
                        "undriven net -- the two-state proof cannot tell when "
                        "it floats, so it cannot compare the pin. Drive it "
                        "with logic that always has a value"
                    )
                if state == "unknown":
                    raise EquivError(
                        f"{where} is fed on {label} through logic that can "
                        "produce an unknown 'x' -- the two-state proof cannot "
                        "compare the pin. Drive it with a defined value"
                    )
            if gold_state != gate_state:
                raise EquivError(
                    f"{where} is {gold_state} on gold but {gate_state} on gate "
                    "-- the cut would tie an open or x input to a constant and "
                    "hide the difference. Connect the pin the same way on both "
                    "sides"
                )
