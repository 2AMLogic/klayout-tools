"""A validated plan's declared constraints for verified compaction (issue #11307).

:func:`compaction_inputs` maps what a ``klt.layout_plan.request/1`` says about
placement onto the placement solver's vocabulary: each ``rows[]`` entry's
``align`` holds its groups' edges together, every ``abutment[]`` entry keeps
its exact ``gap_um``, a ``device_groups[].encloses`` id is held at its
baseline offset inside the enclosing group, and each generated group's
``drc_hints`` clearance is its floor from foreign footprints. The request has
no symmetry input, so no symmetry group is derived; a plan's row order is
read off the baseline placement by the solver itself.
"""

from __future__ import annotations

from typing import Any

from .placement_compaction import Abutment, Alignment, Containment
from .verified_compaction_problem import CompactionInputs


def compaction_inputs(
    validated: dict[str, Any], clearance_um: dict[str, float]
) -> CompactionInputs:
    """The solver's declared constraints of a validated plan whose groups'
    generated clearances are ``clearance_um``."""
    return CompactionInputs(
        clearance_um=clearance_um,
        alignments=tuple(
            Alignment(members=tuple(row["order"]), axis="y", mode=row["align"])
            for row in validated["rows"]
            if len(row["order"]) > 1
        ),
        abutments=tuple(
            Abutment(a["a"], a["b"], a["edge"], a["gap_um"])
            for a in validated["abutment"]
        ),
        containments=tuple(
            Containment(group["id"], inner)
            for group in validated["device_groups"]
            for inner in group["encloses"]
        ),
    )
