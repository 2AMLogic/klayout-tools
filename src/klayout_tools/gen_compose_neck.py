"""The same-net *width* neck decision for ``klt gen-compose`` (issue #11063).

A leg that starts where a same-net wire *ends* and leaves perpendicular to it
merges into a conductor narrower than either: both ends are flat, so the metal
lacks the outer corner square. No ``"space"`` check reads that; a rule deck's
``"width"`` rule does.

* :func:`introduced_neck` -- the decision: the narrowest sub-rule neck a
  candidate *adds* to the same net's metal, ``None`` when it adds none;
* :func:`neck_conflict` -- the ``RouteConflict`` naming the measured width, the
  rule and the junction;
* :func:`neck_meets` -- what that rejection says the candidate meets.

:class:`~.gen_compose_same_net.SameNetLegLedger` gathers the conductor and
calls in. Depends on ``klayout.db`` and :class:`RouteConflict` -- no other
``gen_compose`` names.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .gen_compose_plane_change import RouteConflict


def _neck_edge_pairs(region: Any, width_dbu: int) -> list[Any]:
    """Every neck of ``region`` narrower than ``width_dbu``, as edge pairs.

    ``width_check`` is the primitive ``klt drc`` runs for a ``"width"`` rule,
    on the region merged first, exactly as here.
    """
    return list(region.merged().width_check(width_dbu))


def _lies_on(part: Any, whole: Any) -> bool:
    return whole.contains(part.p1) and whole.contains(part.p2)


def _survives(pair: Any, before: list[Any]) -> bool:
    """Whether the neck ``pair`` is all, or what is left, of one in ``before``:
    each of its edges lies along the matching edge of that older pair."""
    return any(
        (_lies_on(pair.first, old.first) and _lies_on(pair.second, old.second))
        or (_lies_on(pair.first, old.second) and _lies_on(pair.second, old.first))
        for old in before
    )


def introduced_neck(accepted: Any, candidate: Any, width_dbu: int) -> Any | None:
    """The narrowest sub-``width_dbu`` neck that drawing ``candidate`` merged
    with the same net's already-accepted metal ``accepted`` *adds* -- a
    ``kdb.EdgePair``, or ``None`` when it adds none (#11063).

    A ``"width"`` rule reads one merged conductor, so only metal that merges
    can grow a neck: the same whole-polygon selection and before/after
    attribution :func:`~.gen_compose_same_net.introduced_gap_um` makes, with
    ``width_check`` in place of ``space_check``. #11063's shape is a wire
    ending flat where a perpendicular same-net leg begins; merged, the two
    reentrant corners face each other across the missing corner square. A
    straight continuation, a T, a corner drawn as one leg, and either wire
    run half a width past the other all merge without one.

    A neck the candidate only shortens or splits, by covering part of a wire
    that was already too thin, is not one it adds.
    """
    touched = accepted.interacting(candidate)
    if touched.is_empty():
        return None
    before = _neck_edge_pairs(touched, width_dbu)
    before += _neck_edge_pairs(candidate, width_dbu)
    after = _neck_edge_pairs((touched + candidate).merged(), width_dbu)
    added = [pair for pair in after if not _survives(pair, before)]
    return min(added, key=lambda pair: pair.distance()) if added else None


def _neck_site_um(
    pair: Any, points_um: list[tuple[float, float]], dbu: float
) -> tuple[float, float]:
    """Where to name a neck: the leg's own point inside it when there is one
    -- the junction the caller chose, exactly as ``points_um`` reports it --
    else the neck's own centre."""
    box = pair.bbox()
    grown = box.enlarged(2, 2)
    centre = box.center()
    inside = [
        (x_um, y_um)
        for x_um, y_um in points_um
        if grown.contains(int(round(x_um / dbu)), int(round(y_um / dbu)))
    ]
    if inside:
        return min(
            inside,
            key=lambda point: (
                (point[0] - centre.x * dbu) ** 2 + (point[1] - centre.y * dbu) ** 2
            ),
        )
    return (centre.x * dbu, centre.y * dbu)


def _grid_text(value_um: float, dbu: float) -> str:
    """``value_um`` at the layout grid's own precision, however far from the
    origin it is, with trailing zeros dropped."""
    decimals = max(0, -int(Decimal(f"{dbu:.6g}").as_tuple().exponent))
    text = f"{round(value_um, decimals) + 0.0:.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def neck_conflict(
    pair: Any,
    layer: tuple[int, int] | None,
    rule_id: str,
    meets: str,
    points_um: list[tuple[float, float]],
    dbu: float,
) -> RouteConflict:
    """The rejection a neck ``pair`` earns: the measured width, the rule and
    the junction (#11063)."""
    x_um, y_um = _neck_site_um(pair, points_um, dbu)
    return RouteConflict(
        f"leaves a {pair.distance() * dbu:.4g}um-wide neck at "
        f"({_grid_text(x_um, dbu)}, {_grid_text(y_um, dbu)}) where it meets "
        f"{meets} on layer {layer} "
        f"-- narrower than the resolved deck's own '{rule_id}' minimum width "
        "rule (the metal is one conductor, so no short, but a real `klt drc` "
        "finding on the composed layout, issue #11063). The two wires meet "
        "end-to-end with no corner between them: run one of them half a route "
        "width past the point where the other begins (legs[].waypoints_um, or "
        "the block's own wire), or route this net on another plane "
        "(connectivity[].layer_role)",
        climbable=True,
    )


def neck_meets(pair: Any, wires: Any, blocks: dict[str, Any]) -> str:
    """What a rejection says the candidate meets at ``pair``: a routed wire of
    this net when one reaches the neck, else the block whose metal does."""
    import klayout.db as kdb

    site = kdb.Region(pair.bbox().enlarged(2, 2))
    if wires.interacting(site).is_empty():
        for block_id, drawn in blocks.items():
            if not drawn.interacting(site).is_empty():
                return f"block '{block_id}''s own drawn geometry"
    return "an earlier leg of this same net"
