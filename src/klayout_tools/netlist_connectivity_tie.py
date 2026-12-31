"""Tie the undriven bits of a structural Verilog netlist to a tie cell (issue
#12094), using the ``undriven_nets`` findings of :mod:`netlist_connectivity_scan`.
Each unambiguously undriven bit gets one tie instance before its module's
``endmodule``. Ambiguous findings remain visible on the final scan.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from itertools import count
from typing import Any

from ._netlist_connectivity_lex import _ArrayBounds
from ._netlist_connectivity_parse import _Module, parse_modules
from ._verilog_identifiers import verilog_identifier

_INSTANCE_PREFIX = "_klt_tie_undriven_"
_INSTANCE_NAME = re.compile(rf"{_INSTANCE_PREFIX}[0-9]+_")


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


def _possible_drivers(module: _Module) -> set[str]:
    """Connections whose direction the structural parser did not resolve.
    A possible load can make a diagnostic live, but it cannot justify adding
    a driver. Yosys normally emits explicit, named cell connections."""
    nets = {name for name, _ in module.observed}
    for instance in module.instances:
        if instance.wildcard:
            nets.update(module.declared.keys() - instance.named.keys())
    return nets


def _tie_block(
    bits: Sequence[dict[str, Any]], taken: set[str], cell: str, port: str
) -> str:
    names = (f"{_INSTANCE_PREFIX}{n}_" for n in count())
    available = (name for name in names if name not in taken)
    blocks = []
    for tie in bits:
        target = verilog_identifier(tie["net"])
        if tie["bit"] is not None:
            target += f"[{tie['bit']}]"
        blocks.append(f"  {cell} {next(available)} (\n    .{port}({target})\n  );\n")
    return "".join(blocks)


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
    from its output ``port``, each bit with an exact declaration and no
    possible driver in an unmodelled connection. Tied bits are
    ``{"module", "net", "bit"}`` (``bit`` ``None`` for a scalar), in the
    findings' own order: module, net, bit index. The per-module figure
    counts one instance of the module, submodules included.
    """
    by_module: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in findings:
        by_module[finding["module"]].append(finding)

    modules = parse_modules(netlist_text)
    # A matching name anywhere in the source is enough to reserve it.
    taken = set(_INSTANCE_NAME.findall(netlist_text))
    direct: Counter[str] = Counter()
    chunks: list[str] = []
    start = 0
    tied = []
    for name, module in modules.items():
        end = module.endmodule_offset
        if end is None or name not in by_module:
            continue
        uncertain = _possible_drivers(module)
        bits = [
            {"module": name, "net": finding["net"], "bit": bit}
            for finding in by_module[name]
            if finding["net"] not in uncertain
            for bit in _exact_bits(module, finding)
        ]
        if bits:
            direct[name] = len(bits)
            tied.extend(bits)
            chunks.extend(
                (netlist_text[start:end], _tie_block(bits, taken, cell, port))
            )
            start = end
    chunks.append(netlist_text[start:])
    tied.sort(key=lambda tie: tie["module"])
    return "".join(chunks), tied, _ties_per_module(modules, direct)


__all__ = ["tie_undriven_nets"]
