"""Identify concatenated input bits on which Icarus can misplace an SDF delay."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from functools import cache

from ._verilog_netlist_parse import GateLevelModule
from ._verilog_text import split_top_level
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf_instance import _non_ansi_gate_level_chunk
from .functional_verification_sdf_rename import _split_sdf_path

_VECTOR_INPUT = re.compile(
    r"input\b\s*(?:(?:wire|logic|reg|signed|unsigned)\s+)*"
    r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]\s*(.+)",
    re.S,
)


def _input_ranges(definition: str | None, cell: str) -> dict[str, range]:
    """Literal packed ranges in the cell interface, in declared MSB-first order."""
    normalized = _non_ansi_gate_level_chunk(definition, cell) if definition else None
    if normalized is None:
        return {}
    _, *statements = split_top_level(normalized[0], seps=";")
    ranges = {}
    for statement in statements:
        # Read the declaration section only. An input inside a task or
        # function in the model body is not a port of the instantiated cell.
        if not re.match(
            r"(?:input|output|inout|wire|reg|logic|parameter|localparam)\b", statement
        ):
            break
        match = _VECTOR_INPUT.fullmatch(statement)
        if match:
            left, right = int(match[1]), int(match[2])
            step = 1 if left < right else -1
            indices = range(left, right + step, step)
            for name in split_top_level(match[3]):
                ranges[name.removeprefix("\\")] = indices
    return ranges


def _concat_vector_inputs(
    module: GateLevelModule, definitions: dict[str, str]
) -> Iterator[tuple[str, str, range, list[str], str]]:
    """Yield width-matched vector input concatenations in declared bit order.

    Keep the expression spelling: the parser also expands whole buses and
    part-selects to lists, but Icarus routes them differently.
    """

    @cache
    def input_ranges(cell: str) -> dict[str, range]:
        return _input_ranges(definitions.get(cell), cell)

    for inst in module.instances:
        for port, nets in inst.connections.items():
            expr = inst.expressions[port]
            if not isinstance(nets, list) or len(nets) < 2 or not expr.startswith("{"):
                continue
            indices = input_ranges(inst.cell).get(port)
            if indices is None or len(indices) != len(nets):
                continue
            yield inst.name, port, indices, nets, expr


def unsafe_concat_input_bits(
    module: GateLevelModule, definitions: dict[str, str]
) -> set[tuple[str, str, int]]:
    """Return (instance, input, index) for the three measured shapes (#12254)."""
    inputs = list(_concat_vector_inputs(module, definitions))
    if not inputs:
        return set()

    # Count each port once per wire, and assigns by their RHS, before alias
    # resolution erases the distinction between a read and a write.
    readers = Counter(net for _, _, _, nets, _ in inputs for net in set(nets))
    assigned_from = set(module.aliases.values())
    internal_buses = {
        bit: bus
        for bus, bits in module.net_widths.items()
        if len(bits) > 1
        for bit in bits
    }
    for port_bit in module.ports:
        internal_buses.pop(port_bit, None)

    unsafe = set()
    for instance, port, indices, nets, expr in inputs:
        bus = internal_buses.get(nets[0])
        same_bus_selects = (
            bus is not None
            and all(internal_buses.get(net) == bus for net in nets)
            # One explicit operand per bit excludes {nb} and {nb[1:0]}.
            and len(split_top_level(expr[1:-1])) == len(nets)
        )
        for index, net in zip(indices, nets, strict=True):
            scalar = module.net_widths.get(net) == [net]
            if same_bus_selects or (
                scalar and (net in assigned_from or readers[net] > 1)
            ):
                unsafe.add((instance, port, index))
    return unsafe


def is_unsafe_concat_sink(
    token: str, divider: str, unsafe: set[tuple[str, str, int]]
) -> bool:
    """Match a direct instance input bit, preserving literal brackets in names."""
    parts = _split_sdf_path(token, divider)
    if len(parts) != 2:
        return False
    bit = re.fullmatch(r"((?:\\.|[^\\])+)\[(-?\d+)\]", parts[1])
    if bit is None:
        return False
    instance = re.sub(r"\\(.)", r"\1", parts[0])
    port = re.sub(r"\\(.)", r"\1", bit[1])
    return (instance, port, int(bit[2])) in unsafe


def describe_concat_delay_arcs(arcs: list[str]) -> str:
    more = f" (+{len(arcs) - 5} more)" if len(arcs) > 5 else ""
    return (
        f"{len(arcs)} non-zero INTERCONNECT arc(s) into a "
        f"concatenated vector input: {', '.join(arcs[:5])}{more}"
    )


def concat_delay_error(arcs: list[str]) -> FunctionalVerificationError:
    return FunctionalVerificationError(
        f"options.sdf: {describe_concat_delay_arcs(arcs)}. "
        "Icarus can silently drop these delays or apply them to another bit "
        "or port. The run was refused before the build (issue #12254).",
        carried=tuple(arcs[:5]),
    )
