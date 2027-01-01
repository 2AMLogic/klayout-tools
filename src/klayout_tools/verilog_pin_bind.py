"""Bind a gate-level Verilog instance's named port connections to the pins of
the cell/module it calls (split out of :mod:`verilog_netlist`; the size
ratchet, issue #4815)."""

from __future__ import annotations

import re

from ._verilog_netlist_expr import (
    ParsedVerilogInstance,
    ParsedVerilogModule,
    VerilogNetlistError,
)


def _port_bit_pins(
    port: str, pins: list[str], *, library_cell: str | None
) -> list[str]:
    """Return ``port``'s per-bit pins MSB-first (issues #2657, #12464).

    A parsed sub-module's ports are already in declared order, including
    ascending ranges. Only library pins can use angle brackets for the
    index. Their header order is arbitrary, so bind by numeric index while
    retaining each pin's original name for SPICE emission.
    """
    square = re.compile(rf"{re.escape(port)}\[(-?\d+)\]")
    if library_cell is None:
        return [pin for pin in pins if square.fullmatch(pin)]

    angle = re.compile(rf"{re.escape(port)}<(-?\d+)>")
    by_index: dict[int, str] = {}
    for pin in pins:
        match = square.fullmatch(pin) or angle.fullmatch(pin)
        if match is None:
            continue
        index = int(match[1])
        if index in by_index:
            raise VerilogNetlistError(
                f"library cell '{library_cell}' port '{port}' has duplicate "
                f"pins '{by_index[index]}' and '{pin}' for bit {index}"
            )
        by_index[index] = pin
    return [by_index[index] for index in sorted(by_index, reverse=True)]


def _case_fold_pin(
    instance: ParsedVerilogInstance,
    port: str,
    pins: list[str],
    port_case_folds: list[dict[str, str]] | None,
) -> list[str]:
    """``[<pin>]`` when exactly one pin differs from scalar ``port`` only by
    letter case (recorded in ``port_case_folds`` when given), else ``[]``
    (no match, or ambiguous case-twins)."""
    folded = [pin for pin in pins if pin.casefold() == port.casefold()]
    if len(folded) != 1:
        return []
    if port_case_folds is not None:
        port_case_folds.append(
            {
                "cell": str(instance["cell"]),
                "instance": str(instance["name"]),
                "from": port,
                "to": folded[0],
            }
        )
    return folded


def _bind_connections(
    instance: ParsedVerilogInstance,
    pins: list[str],
    *,
    library: bool,
    port_case_folds: list[dict[str, str]] | None = None,
) -> tuple[dict[str, str], set[str]]:
    """``({<real pin>: <net>}, {<unknown port>, ...})`` for one instance
    calling a cell/module with declared ``pins``.

    A scalar connection binds to its pin by name, as it always has. A
    multi-bit one (issue #2657) is zipped MSB-first onto the port's per-bit
    pins (:func:`_port_bit_pins`) -- or onto a scalar pin of that name, when
    one bit wide. A bit-count mismatch either way is an error naming the
    instance, port and both widths, never a silent truncate or pad. A port
    with no pin at all is returned as unknown for the caller to report (a
    library cell's error aggregates every such port across every instance
    of the cell type).

    Issue #4815: for a library cell only, a scalar port that is not an exact
    pin binds to the one pin differing from it only by letter case (synthesis
    emits the Liberty spelling, the CDL supplying pin order may spell it
    differently), recorded in ``port_case_folds`` when given. An exact match
    always wins; a pin list with two case-twins of the port is ambiguous and
    the port stays unknown.
    """
    pin_set = set(pins)
    pin_nets: dict[str, str] = {}
    unknown: set[str] = set()
    connections: dict[str, str | list[str]] = instance["connections"]
    for port, net in connections.items():
        if isinstance(net, str) and port in pin_set:
            bit_pins = [port]
        else:
            bit_pins = _port_bit_pins(
                port, pins, library_cell=instance["cell"] if library else None
            )
            if not bit_pins and port in pin_set:
                bit_pins = [port]
            if not bit_pins and library and isinstance(net, str):
                bit_pins = _case_fold_pin(instance, port, pins, port_case_folds)
        if not bit_pins:
            unknown.add(port)
            continue
        bits = net if isinstance(net, list) else [net]
        if len(bits) != len(bit_pins):
            raise VerilogNetlistError(
                f"instance '{instance['name']}' ('{instance['cell']}') port "
                f"'{port}' is {len(bit_pins)} bit(s) wide ({bit_pins[0]} .. "
                f"{bit_pins[-1]}) but its connection is {len(bits)} bit(s) wide"
            )
        for pin, bit in zip(bit_pins, bits, strict=True):
            if pin in pin_nets:
                raise VerilogNetlistError(
                    f"instance '{instance['name']}' ('{instance['cell']}') "
                    f"connects pin '{pin}' twice"
                )
            pin_nets[pin] = bit
    return pin_nets, unknown


def _bind_all_instances(
    modules: list[ParsedVerilogModule],
    real_orders: dict[str, list[str]],
    *,
    port_case_folds: list[dict[str, str]] | None = None,
) -> tuple[list[list[dict[str, str]]], dict[str, list[str]]]:
    """``(bound, stub_pin_order)``: every instance's ``{<pin>: <net>}``
    binding (:func:`_bind_connections`), per module, in instance order; and
    each library cell's black-box stub pin list -- the union of the pins
    actually connected across every instance of that cell type, in the
    real PDK declared order. A connection to a pin the library cell does
    not declare is an error naming every such pin across the cell type."""
    bound: list[list[dict[str, str]]] = []
    used_pins: dict[str, set[str]] = {cell: set() for cell in real_orders}
    unknown_pins: dict[str, set[str]] = {cell: set() for cell in real_orders}
    for module in modules:
        module_bound: list[dict[str, str]] = []
        for instance in module["instances"]:
            cell = instance["cell"]
            library = cell in real_orders
            pins: list[str] = (
                real_orders[cell]
                if library
                else _sub_module_by_name(modules, cell)["ports"]
            )
            pin_nets, unknown = _bind_connections(
                instance,
                pins,
                library=library,
                port_case_folds=port_case_folds,
            )
            if library:
                used_pins[cell].update(pin_nets)
                unknown_pins[cell].update(unknown)
            module_bound.append(pin_nets)
        bound.append(module_bound)

    stub_pin_order: dict[str, list[str]] = {}
    for cell, real_order in real_orders.items():
        if unknown_pins[cell]:
            raise VerilogNetlistError(
                f"library cell '{cell}' is instantiated with connection(s) to "
                f"pin(s) {sorted(unknown_pins[cell])!r} that are not in its "
                f"resolved PDK pin list {real_order!r}"
            )
        stub_pin_order[cell] = [pin for pin in real_order if pin in used_pins[cell]]
    return bound, stub_pin_order


def _sub_module_by_name(
    modules: list[ParsedVerilogModule], name: str
) -> ParsedVerilogModule:
    for module in modules:
        if module["name"] == name:
            return module
    raise VerilogNetlistError(f"module '{name}' is not defined")  # pragma: no cover
