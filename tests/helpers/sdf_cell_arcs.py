"""The two per-cell SDF arc lookups (issues #2885, #2958), asked about plain
Verilog source texts: each takes one module index per source (issue #12054),
which the drop passes build once and these calls build per question."""

from __future__ import annotations

from klayout_tools import functional_verification_sdf as fvs
from klayout_tools.functional_verification_sdf_module_index import _VerilogModuleIndex


def discarded_arcs(cell: str, texts: list[str]) -> set[tuple[str, str]]:
    """``_verilog_cell_discarded_arcs`` over ``texts``."""
    indexes = [_VerilogModuleIndex(text) for text in texts]
    return fvs._verilog_cell_discarded_arcs(cell, indexes)


def whole_vector_arcs(cell: str, texts: list[str]) -> set[tuple[str, str]]:
    """``_verilog_cell_whole_vector_arcs`` over ``texts``."""
    indexes = [_VerilogModuleIndex(text) for text in texts]
    return fvs._verilog_cell_whole_vector_arcs(cell, indexes)
