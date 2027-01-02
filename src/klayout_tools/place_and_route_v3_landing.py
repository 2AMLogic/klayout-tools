"""ASAP7 ``V3.M4.AUX.2`` measurement of the merged M4 landings
(issue #12601).

The packaged deck's ``V3.M4.AUX.2`` (Table 3.13.1, "V3 must be exactly as
wide as M4 across the M4 length") subtracts the horizontal edges of the
merged M4 from the horizontal edges of every V3 cut overlapping M4: a cut
passes only where the M4 under it is exactly the cut's height. An M3 -> M5
stack whose M4 pad is taller than its 24 nm V3 cut fails it, and nothing
the merge draws changes that:

* :func:`~klayout_tools.place_and_route_m4_grid.repair_m4_grid` is
  grow-only. It refuses a band that would give a clean landing this
  violation, but a landing that already has it keeps it -- the pad was past
  the cut before the band and is past it after -- and the pass still counts
  the pad ``repaired``, because its own ``M4.AUX.1``/``AUX.2``/``W.3``
  markers are gone. A pad already on the grid is no target at all.
* :func:`~klayout_tools.place_and_route_power_stack.repair_power_stack`
  owns V4 enclosure and M3 stub spacing, and never reads this rule.

So the repair counts alone could read ``repaired`` (or ``clean``) for a
stack the deck fails. :func:`check_v3_landings` is the count they do not
carry: the deck's own expression, run once over the whole M4 and V3 layers
as the merge leaves them, reported in cuts. It draws nothing and repairs
nothing -- clearing the rule means removing M4 from a via landing, which no
grow-only pass can do -- and it is kept apart from the grid pass's
``targets``/``repaired``/``left``, which stay a statement about that pass's
own three families.

Counting units: ``cuts`` is merged V3 polygons with at least one failing
horizontal edge, each counted once however many of its edges fail;
``edges`` is the failing edge fragments, the deck's own marker count for
the rule on the same geometry.
"""

from __future__ import annotations

import heapq
from typing import Any

#: The deck rule this module measures.
RULE = "V3.M4.AUX.2"

#: The GDS layer V3 takes when the layer map does not name it, the one the
#: grid repair's own cut lookup assumes.
_V3_DEFAULT_GDS = (35, 0)

#: Cap on ``markers``, as for ``via_pad_trim.tip_check`` (issue #7405): a
#: bounded sample to locate the cuts by, while ``cuts`` and ``edges`` stay
#: full counts. ``markers_truncated`` says when the cap cut the list.
_MARKERS_MAX = 200


def v3_landing_report(status: str, reason: str | None = None) -> dict[str, Any]:
    """The check's report with nothing counted: ``"clean"`` for a layout
    that has no V3 over M4 to measure, ``"skipped"`` (with the ``reason``)
    for one the merge did not measure."""
    return {
        "status": status,
        "reason": reason,
        "rule": RULE,
        "cuts": 0,
        "edges": 0,
        "markers": [],
        "markers_truncated": False,
    }


def _box_um(box: tuple[int, int, int, int], dbu_um: float) -> list[float]:
    return [round(value * dbu_um, 6) for value in box]


def check_v3_landings(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    lef_to_gds: dict[str, tuple[int, int]],
) -> dict[str, Any]:
    """Count the V3 cuts of the merged layout that fail ``V3.M4.AUX.2``.

    ``status`` is ``"violations"`` or ``"clean"``; ``cuts`` and ``edges``
    are the counts described in the module docstring; ``markers`` holds the
    bounding box of each affected cut in microns (``box_um``,
    ``[left, bottom, right, top]`` in top-cell coordinates), sorted and
    capped at 200. The caller decides when the measurement is skipped.
    """
    m4_gds = lef_to_gds.get("M4")
    m4_index = layout.find_layer(*m4_gds) if m4_gds is not None else None
    v3_index = layout.find_layer(*lef_to_gds.get("V3", _V3_DEFAULT_GDS))
    if m4_index is None or v3_index is None:
        return v3_landing_report("clean")
    m4 = kdb.Region(top_cell.begin_shapes_rec(m4_index))
    v3 = kdb.Region(top_cell.begin_shapes_rec(v3_index))
    # The deck's expression, operator for operator:
    # ``horz(v3.overlapping(m4)) - horz(m4)``. Regions keep their merged
    # semantics, so both outlines are the merged layers', and the edge
    # difference drops the parts of a cut's edge that lie on the M4 outline.
    landed = v3.overlapping(m4)
    failing = landed.edges().with_angle(0, False) - m4.edges().with_angle(0, False)
    report = v3_landing_report("clean")
    if failing.is_empty():
        return report
    affected = landed.interacting(failing)
    report["status"] = "violations"
    report["cuts"] = affected.count()
    report["edges"] = failing.count()
    boxes = (
        (box.left, box.bottom, box.right, box.top)
        for box in (cut.bbox() for cut in affected.each())
    )
    report["markers"] = [
        {"box_um": _box_um(box, layout.dbu)}
        for box in heapq.nsmallest(_MARKERS_MAX, boxes)
    ]
    report["markers_truncated"] = report["cuts"] > _MARKERS_MAX
    return report


def v3_landing_warnings(m4_grid_info: dict[str, Any] | None) -> list[str]:
    """The response warning for cuts the check found: the repair reports
    beside it can read ``repaired`` or ``clean`` for the same landings, so
    the residual is said once where every caller looks."""
    check = (m4_grid_info or {}).get("v3_landing_check") or {}
    cuts = check.get("cuts")
    if not cuts:
        return []
    subject = "1 V3 cut fails" if cuts == 1 else f"{cuts} V3 cuts fail"
    markers = "1 marker" if check["edges"] == 1 else f"{check['edges']} markers"
    return [
        f"{subject} {check['rule']} in the merged GDS ({markers} from the "
        "packaged ASAP7 deck): the M4 under each cut is not exactly the "
        "cut's height. No merge pass repairs this rule, and "
        "m4_grid_repair's and power_stack_repair's `repaired` counts do not "
        "cover it; m4_grid_repair.v3_landing_check locates the cuts"
    ]
