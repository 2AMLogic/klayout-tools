"""Tie the undriven bits of a structural Verilog netlist to a tie cell (issue
#12094): the write side of the ``undriven_nets`` findings of
:mod:`netlist_connectivity_scan`. Each bit a finding names gets one instance
of the tie cell, inserted before its module's ``endmodule``; no other text of
the netlist changes. A bit the module's declarations do not identify exactly is
left alone, so a rescan still reports it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from itertools import count
from typing import Any

from ._netlist_connectivity_lex import _ArrayBounds, _Tok, _tokenize
from ._netlist_connectivity_parse import _Module, parse_modules

_INSTANCE_PREFIX = "_klt_tie_undriven_"


def _module_bodies(netlist_text: str) -> dict[str, tuple[list[_Tok], int]]:
    """``{module name: (its tokens, offset of its endmodule)}``; the first
    definition wins a duplicate name, as it does for the scan."""
    tokens = _tokenize(netlist_text)
    bodies: dict[str, tuple[list[_Tok], int]] = {}
    start: int | None = None
    for i, tok in enumerate(tokens):
        if tok.kind != "ident":
            continue
        if tok.value == "module" and start is None:
            start = i
        elif tok.value == "endmodule" and start is not None:
            bodies.setdefault(tokens[start + 1].value, (tokens[start:i], tok.offset))
            start = None
    return bodies


def _exact_bits(module: _Module, finding: dict[str, Any]) -> list[int | None]:
    """The bits of ``finding`` that name exactly one wire: an index within the
    numeric range of a declared vector, or ``None`` for a declared scalar. A
    finding lists no bits both for a scalar and for a vector whose bounds the
    scan cannot resolve, and a select on a multi-dimensional net names more
    than one wire; a tie written for either could short a driven bit or leave
    one floating, so neither is tied."""
    if finding["net"] not in module.declared:
        return []
    bounds = module.declared[finding["net"]]
    if bounds is None:
        return [] if finding["bits"] else [None]
    if isinstance(bounds, _ArrayBounds) or not bounds:
        return []
    low, high = sorted(bounds)
    return [bit for bit in finding["bits"] if low <= bit <= high]


def _ties_per_module(
    modules: dict[str, _Module], direct: Counter[str]
) -> dict[str, int]:
    """How many of the added cells ONE instance of each module holds, its
    submodules included, given the number added to each module itself."""
    totals: dict[str, int] = {}

    def total(name: str) -> int:
        if name not in totals:
            totals[name] = 0  # ends a recursive hierarchy, which is not legal
            totals[name] = direct[name] + sum(
                total(instance.cell)
                for instance in modules[name].instances
                if instance.cell in modules
            )
        return totals[name]

    for name in modules:
        total(name)
    return totals


def tie_undriven_nets(
    netlist_text: str,
    findings: Sequence[dict[str, Any]],
    *,
    cell: str,
    port: str,
) -> tuple[str, list[dict[str, Any]], dict[str, int]]:
    """``(netlist text, tied bits, cells added per module)``.

    ``findings`` is the ``undriven_nets`` list of
    :func:`~klayout_tools.netlist_connectivity_scan.scan_open_inputs` over
    ``netlist_text``. The returned text has one ``cell`` instance driving,
    from its output ``port``, every bit they name that the module's
    declarations identify (:func:`_exact_bits`). Tied bits are
    ``{"module", "net", "bit"}`` (``bit`` ``None`` for a scalar), in the
    findings' own order: module, net, bit index. The per-module figure
    counts one instance of the module, submodules included.
    """
    modules = parse_modules(netlist_text)
    tied = [
        {"module": finding["module"], "net": finding["net"], "bit": bit}
        for finding in findings
        for bit in _exact_bits(modules[finding["module"]], finding)
    ]
    bodies = _module_bodies(netlist_text)
    direct = Counter(tie["module"] for tie in tied)
    inserts: list[tuple[int, str]] = []
    for name in direct:
        tokens, end = bodies[name]
        taken = {tok.value for tok in tokens}
        escaped = {tok.value for tok in tokens if tok.kind == "escaped"}
        free = (
            instance
            for instance in (f"{_INSTANCE_PREFIX}{n}_" for n in count())
            if instance not in taken
        )
        blocks = []
        for tie in tied:
            if tie["module"] != name:
                continue
            net = f"\\{tie['net']} " if tie["net"] in escaped else tie["net"]
            if tie["bit"] is not None:
                net += f"[{tie['bit']}]"
            blocks.append(f"  {cell} {next(free)} (\n    .{port}({net})\n  );\n")
        inserts.append((end, "".join(blocks)))
    text = netlist_text
    for end, block in sorted(inserts, reverse=True):
        text = text[:end] + block + text[end:]
    return text, tied, _ties_per_module(modules, direct)


__all__ = ["tie_undriven_nets"]
