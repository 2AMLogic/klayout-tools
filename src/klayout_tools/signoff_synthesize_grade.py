"""How `klt signoff` grades the ``structural`` block of a `klt synthesize`
report (issue #4015), split out of :mod:`klayout_tools.signoff` once issue
#11674 gave the block two more counts.

A report is structurally clean when every defect count is ``0`` and, for a
custom ABC mapping (``synthesis.abc_script``), no generic combinational
cell survived mapping. The three original counts must be present: a report
without them cannot be graded. The two open-input counts (issue #11674) are
graded when the report records them -- evidence committed before that
issue predates the scan, and is judged on what it does record.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .synthesize_abc import unmapped_comb_cells

_DEFECT_COUNTS = ("unexpected_latches", "comb_loops", "multi_driven")
_OPEN_INPUT_COUNTS = ("open_input_pins", "undriven_nets")


def synthesize_structural_clean(envelope: Mapping[str, Any]) -> bool:
    """Whether a `klt synthesize` envelope's ``structural`` block carries no
    finding: no latch, loop, multiply-driven net, open input pin or
    undriven net, and no residual generic logic under a custom ABC mapping.

    A generic-target report (``target``, issue #12001) is never clean: its
    netlist is not mapped to any standard-cell library, so it is not the
    design netlist of a block."""
    if envelope.get("target") is not None:
        return False
    structural = envelope.get("structural")
    if not isinstance(structural, dict):
        return False
    mapping = envelope.get("synthesis")
    if isinstance(mapping, dict) and mapping.get("abc_script") is not None:
        counts = envelope.get("instance_counts_by_type")
        if not isinstance(counts, dict) or unmapped_comb_cells(counts):
            return False
    if not all(
        type(structural.get(key)) is int and structural[key] == 0
        for key in _DEFECT_COUNTS
    ):
        return False
    return all(structural[key] == 0 for key in _OPEN_INPUT_COUNTS if key in structural)


__all__ = ["synthesize_structural_clean"]
