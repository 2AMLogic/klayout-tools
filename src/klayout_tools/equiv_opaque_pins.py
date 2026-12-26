"""How each bit of the ``klt equiv`` opaque cut's instance is fed, on each side
(issue #10869).

``expose -evert`` turns the instance's inputs into outputs the two-state proof
compares, so anything it cannot tell apart from a driven value -- an open pin,
or a pin that floats only under some condition -- has to be established here,
on the design as elaborated, before the cut.
"""

from __future__ import annotations

from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_parameters import CUT_FIELD

#: Cells that drive their output only while enabled.
_TRISTATE_CELLS = ("$tribuf", "$_TBUF_")


def pin_states(
    top_module: dict[str, Any],
    connections: dict[str, list[Any]],
    declared: dict[str, int],
    opaque: frozenset[str],
) -> dict[str, tuple[str, ...]]:
    """How each declared bit of the instance is fed: ``"driven"`` (a constant
    0/1, a top input or some cell's output), ``"x"``, ``"open"`` (not
    connected, ``z``, or a net nothing drives), or ``"floating"`` (logic that
    a ``z``, an undriven net or a tristate buffer feeds).

    ``opaque`` names the blackbox module types, which neither float nor pass
    floating on: their outputs are not functions of anything known.
    """
    inputs: set[Any] = set()
    for port in top_module.get("ports", {}).values():
        if port.get("direction") != "output":
            inputs.update(port["bits"])
    cells = [_cell_bits(cell) for cell in top_module.get("cells", {}).values()]
    driven = {bit for _, _, outputs in cells for bit in outputs}
    floating = _floating_bits(
        [cell for cell in cells if cell[0] not in opaque],
        driven | inputs,
        _initially_floating(top_module),
    )

    def state(bit: Any) -> str:
        if bit in ("0", "1"):
            return "driven"
        if bit in floating:
            return "floating"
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
    read: list[Any] = []
    written: list[Any] = []
    for name, bits in cell.get("connections", {}).items():
        if directions.get(name) == "input":
            read += bits
        else:
            written += [bit for bit in bits if isinstance(bit, int)]
    kind = str(cell.get("type"))
    # memory_collect joins reads and writes in one cell. Initial contents
    # and clocked read/reset values also feed its outputs, as do the reset
    # values on flops when the frontend expands a memory into registers.
    stored = (
        "INIT",
        "RD_INIT_VALUE",
        "RD_ARST_VALUE",
        "RD_SRST_VALUE",
        "ARST_VALUE",
        "SRST_VALUE",
    )
    if any("z" in cell.get("parameters", {}).get(key, "") for key in stored):
        read.append("z")
    return kind, read, written


def _initially_floating(module: dict[str, Any]) -> set[Any]:
    """Yosys puts a register's initial value on its Q net, MSB first."""
    return {
        bit
        for net in module.get("netnames", {}).values()
        for bit, value in zip(
            net["bits"],
            reversed(net.get("attributes", {}).get("init", "")),
            strict=False,
        )
        if value == "z"
    }


def _floating_bits(
    cells: list[tuple[str, list[Any], list[Any]]], sourced: set[Any], floating: set[Any]
) -> set[Any]:
    """The bits driven by logic that may float: every output of a tristate
    buffer, of a cell reading ``z`` or a net nothing sources, and of any cell
    reading one of those."""
    readers: dict[Any, list[int]] = {}
    pending: list[int] = []
    for index, (kind, read, _) in enumerate(cells):
        if kind in _TRISTATE_CELLS or any(
            bit == "z"
            or bit in floating
            or (isinstance(bit, int) and bit not in sourced)
            for bit in read
        ):
            pending.append(index)
        for bit in read:
            readers.setdefault(bit, []).append(index)
    while pending:
        for bit in cells[pending.pop()][2]:
            if bit not in floating:
                floating.add(bit)
                pending += readers.get(bit, ())
    return floating


def match_pins(
    instance: str,
    ports: dict[str, tuple[str, int]],
    gold: dict[str, tuple[str, ...]],
    gate: dict[str, tuple[str, ...]],
) -> None:
    """Refuse an input pin that floats under some condition on either side, or
    is open (or ``x``) on one side only: the proof has no value for "not
    driven", so either would hide a difference."""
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
            if gold_state != gate_state:
                raise EquivError(
                    f"{where} is {gold_state} on gold but {gate_state} on gate "
                    "-- the cut would tie an open or x input to a constant and "
                    "hide the difference. Connect the pin the same way on both "
                    "sides"
                )
