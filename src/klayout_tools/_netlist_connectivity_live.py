"""Trace structural Verilog assignments backwards from their live loads."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable, Iterator, Sequence
from itertools import chain, islice

from ._netlist_connectivity_lex import (
    NetRef,
    _ArrayBounds,
    _bits_in_order,
    _expr_refs,
    _is_indexed_select,
    _is_name,
    _select_refs,
    _skip_matched,
    _split_top_level,
    _Tok,
)
from ._netlist_connectivity_parse import _Module


def _net_bits(module: _Module, tokens: Sequence[_Tok]) -> Iterator[NetRef]:
    """One wire or static select, least significant bit first."""
    name = tokens[0].value
    bounds = module.declared.get(name)
    # An array select may name a word, and a constant's or string's width is
    # not established.
    if not _is_name(tokens[0]) or isinstance(bounds, _ArrayBounds):
        raise ValueError
    if len(tokens) == 1:
        if bounds == ():
            raise ValueError
        if bounds:
            yield from ((name, i) for i in _bits_in_order(bounds[1], bounds[0]))
        else:
            yield name, None
        return
    if tokens[1].value != "[" or _skip_matched(tokens, 1, "[") != len(tokens):
        raise ValueError
    select = tokens[2:-1]
    refs = _select_refs(name, select)
    if refs == [(name, None)]:
        raise ValueError
    # _select_refs lists an indexed part-select in increasing index order.
    if _is_indexed_select(select):
        if not bounds:
            raise ValueError
        if bounds[0] >= bounds[1]:
            yield from refs
            return
    yield from reversed(refs)


def _constant_width(literal: str) -> int:
    size = re.match(r"[\d_]+", literal)
    if size is None or "'" not in literal:
        raise ValueError
    width = int(size[0])
    if width <= 0:
        raise ValueError
    return width


def _unparenthesized(tokens: Sequence[_Tok]) -> Sequence[_Tok]:
    while (
        len(tokens) >= 2
        and tokens[0].value == "("
        and _skip_matched(tokens, 0, "(") == len(tokens)
    ):
        tokens = tokens[1:-1]
    return tokens


def _wire_bits(
    module: _Module, tokens: Sequence[_Tok], *, rhs: bool
) -> Iterator[NetRef | None]:
    """A wiring expression in LSB order. None occupies a constant's bit slot.
    Other expressions fall back to the scan's ordinary RHS references."""
    tokens = _unparenthesized(tokens)
    if not tokens:
        raise ValueError
    first = tokens[0]
    if first.value == "{" and _skip_matched(tokens, 0, "{") == len(tokens):
        items = _split_top_level(tokens[1:-1])
        if not items:
            raise ValueError
        for item in reversed(items):
            if (
                rhs
                and len(item) > 2
                and item[0].kind == "number"
                and item[1].value == "{"
            ):
                count = int(item[0].value)
                if count <= 0:
                    raise ValueError
                for _ in range(count):
                    yield from _wire_bits(module, item[1:], rhs=True)
            else:
                yield from _wire_bits(module, item, rhs=rhs)
    elif rhs and first.kind == "number" and len(tokens) == 1:
        yield from (None for _ in range(_constant_width(first.value)))
    else:
        yield from _net_bits(module, tokens)


def input_reads(
    module: _Module, expression: Sequence[_Tok], width: int | None
) -> Iterable[NetRef]:
    """The nets an input connection loads. A formal of known ``width`` takes
    only the low bits of a wider actual."""
    if width is not None:
        try:
            bits = list(islice(_wire_bits(module, expression, rhs=True), width))
            return [bit for bit in bits if bit is not None]
        except (ValueError, RecursionError):
            pass
    return _expr_refs(expression, read_selectors=True)


def _dependencies(
    module: _Module, lhs: Sequence[_Tok], rhs: Sequence[_Tok]
) -> Iterator[tuple[Sequence[NetRef], Sequence[NetRef]]]:
    """Target bits and the source reads they activate. Align plain wiring
    bit for bit. For operators or unresolved widths, a live target retains
    the reads of the entire expression."""
    reads = _expr_refs(rhs, read_selectors=True)
    if not reads:
        return
    try:
        targets = list(_wire_bits(module, lhs, rhs=False))
        sources = list(islice(_wire_bits(module, rhs, rhs=True), len(targets)))
    except (ValueError, RecursionError):
        yield _expr_refs(lhs), reads
        return
    # Assignment truncates at the MSB, and widens with zeros except when
    # the RHS is a signed net. Selects and concatenations are unsigned.
    rhs = _unparenthesized(rhs)
    sign = sources[-1] if len(rhs) == 1 and rhs[0].value in module.signed else None
    sources.extend([sign] * (len(targets) - len(sources)))
    for target, source in zip(targets, sources, strict=True):
        if target is not None and source is not None:
            yield (target,), (source,)


def _drivers(by_bit: dict[int | None, list[int]], bit: int | None) -> Iterable[int]:
    """A whole-net read reaches every assigned slice. A selected read also
    reaches any whole-net assignment whose width was unresolved."""
    if bit is None:
        return chain.from_iterable(by_bit.values())
    return chain(by_bit.get(bit, ()), by_bit.get(None, ()))


def live_reads(module: _Module) -> dict[NetRef, int]:
    """The first live read of each net reference. Output and inout ports, and
    nets on connections of unknown direction, activate their assignments
    without becoming findings just by being there."""
    drivers: dict[str, dict[int | None, list[int]]] = {}
    groups: dict[int, tuple[Sequence[NetRef], int]] = {}
    for lhs, rhs in module.assignments:
        for targets, sources in _dependencies(module, lhs, rhs):
            group = len(groups)
            groups[group] = sources, lhs[0].line
            for name, bit in targets:
                drivers.setdefault(name, {}).setdefault(bit, []).append(group)

    reads = module.read.copy()
    pending = deque(reads)
    pending.extend(module.observed)
    pending.extend(
        (name, None)
        for name, role in module.directions.items()
        if role in {"output", "inout"}
    )
    while pending:
        name, bit = pending.popleft()
        for group in _drivers(drivers.get(name, {}), bit):
            if group not in groups:
                continue
            sources, line = groups.pop(group)
            for source in sources:
                if source not in reads:
                    pending.append(source)
                reads[source] = min(line, reads.get(source, line))
    return reads
