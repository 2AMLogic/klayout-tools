"""``check="no_overlap"``: a boolean two-layer rule (issue #11665).

The first check kind whose whole result is a plain boolean selection rather
than an edge-pair or area measurement: every whole ``other_layer`` polygon
that shares *area* with the checked region is one violation. Split out of
:mod:`klayout_tools.drc` for its per-file size ratchet, like
:mod:`klayout_tools.drc_antenna`; ``drc._check_non_edge_pair_rule`` calls
:func:`run_no_overlap_check` and records the polygons it returns.
"""

from __future__ import annotations

from typing import Any


def run_no_overlap_check(region: Any, other_region: Any | None, rule: Any) -> Any:
    """The violating polygons of ``rule``: the whole ``other_region``
    polygons that overlap ``region`` (``Region.overlapping``), as a
    ``Region`` with one polygon per drawn shape.

    No ``Region.*_check`` primitive expresses "these two layers must not
    intersect": every other two-layer kind measures a distance between facing
    edges, and a shape wholly inside the other region has no facing edge to
    measure. Whole polygons are reported rather than the clipped overlap, so
    the marker is the offending drawn shape -- gf180mcu's ``MIMTM.10``
    (``mim.no_overlap.via3.1``) marks the ``Via3`` cut, which is what the
    rule asks the designer to move. A polygon that only touches ``region``'s
    boundary shares no area and is not reported, matching the ``.and`` of the
    foundry deck's own ``MIMTM.10``. ``region`` may be a ``DerivedLayer``
    (the MiM virtual bottom plate there); ``threshold_dbu`` is not read.

    Raises :class:`~klayout_tools.drc.DrcError` (imported lazily: ``drc``
    imports this module) when ``other_region`` is ``None`` -- a two-layer
    check kind missing its second layer, the same requirement ``_run_check``
    enforces for the edge-pair kinds.
    """
    from .drc import DrcError  # local: `drc` imports this module

    if other_region is None:
        raise DrcError(f"rule '{rule.id}': check 'no_overlap' requires other_layer")
    return other_region.overlapping(region)
