"""Per-module instance counts of a gate-level netlist (issue #11917), on the
statement grammar of :mod:`._verilog_netlist_parse`.
"""

from __future__ import annotations

from collections import Counter

from ._verilog_netlist_expr import _IGNORED_DECL_KEYWORDS, VerilogNetlistError
from ._verilog_netlist_parse import (
    _DIRECTION_KEYWORDS,
    _module_chunks,
    _parse_header,
    _parse_instance_statement,
)
from ._verilog_text import split_top_level

_NOT_INSTANCES = {*_DIRECTION_KEYWORDS, *_IGNORED_DECL_KEYWORDS, "assign"}


def _is_array(statement: str) -> bool:
    """Whether a parsed instance statement declares a range (``u[3:0] (``).
    Brackets in an escaped identifier are part of one instance's name."""
    head = statement[: statement.index("(")]
    _cell, name = split_top_level(head, seps=" \t\n")
    return name.endswith("]") and not name.startswith("\\")


def gate_level_module_cells(text: str) -> dict[str, Counter[str]]:
    """``{module: {cell: direct instance count}}``, by unescaped Verilog names.

    Reads only module headers and instance statements, so an ``assign`` that
    the netlist converters do not model (yosys writes
    ``assign { a, b } = { c, d };``) hides no instance. Raises
    :class:`VerilogNetlistError` when the counts would not be exact.
    """
    cells: dict[str, Counter[str]] = {}
    for chunk in _module_chunks(text):
        header, *body = split_top_level(chunk, seps=";") or [""]
        module, _ports = _parse_header(header)
        if module in cells:
            raise VerilogNetlistError(f"duplicate module definition {module!r}")
        counts = cells[module] = Counter()
        for statement in body:
            if statement.split(maxsplit=1)[0] in _NOT_INSTANCES:
                continue
            counts[_parse_instance_statement(statement).cell] += 1
            if _is_array(statement):
                raise VerilogNetlistError("instance arrays require elaboration")
    return cells
