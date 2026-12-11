"""Edge-pair reduction for the curated engine's ``enclosing`` check (issue #9785).

``Region.enclosing_check(other, d)`` reports an edge pair only where an edge of
the conductor and an edge of a cut lie closer than ``d``. A routed layout holds
millions of cuts and almost every one sits well inside its conductor, yet the
flat primitive's cost grows with the whole population, not with the few cuts
that can actually fall short: on the ~2.5 M contacts of gf180mcu's
``blocks/gf180-efuse-otp`` ``die_top`` the facing-edge check of
``metal1.enclosing.contact.1`` took 323 s while the Boolean containment term
beside it (``other_region - region``, :func:`klayout_tools.drc._run_check`)
took 4 s. :func:`two_layer_edge_pairs` therefore runs the unchanged primitive on
the operands that can take part in a pair (:func:`enclosing_operands`) and
leaves the containment term alone.

The reduction never alters geometry -- no clipping, no synthetic edges -- it
only drops whole polygons that have no partner edge within ``d``, so the edge
pairs are exactly the unreduced check's, in particular at the deck's own
thresholds (``0`` for ``V1.3a``, ``5 nm`` for ``CO.6``).
"""

from __future__ import annotations

from typing import Any


def enclosing_operands(region: Any, other_region: Any, d: int) -> tuple[Any, Any]:
    """``(region, other_region)`` cut down to what ``enclosing_check(.., d)``
    can report on.

    Two reductions keep every edge pair and drop everything that cannot take
    part in one:

    * a cut of ``other_region`` farther than ``d`` from *every* edge of
      ``region`` has no partner edge, so only the cuts that interact with a box
      of half-width ``reach`` around each ``region`` edge are kept;
    * a polygon of ``region`` farther than ``d`` from *every* kept cut has no
      partner edge either, so only the polygons that interact with the kept
      cuts dilated by ``reach`` are kept.

    Neither reduction can change shielding: an edge lying between a pair would
    itself be within ``d`` of the pair's edges, so it belongs to a kept polygon
    (or kept cut). ``reach`` is ``d + 1``: a box around an edge contains the
    whole Euclidean ``d``-neighbourhood of the segment, and the extra database
    unit absorbs the integer rounding of a diagonal edge's box.

    A zero threshold reaches one database unit, so ``V1.3a``-style rules cost
    a few seconds instead of the full check, and still report nothing.
    """
    import klayout.db as kdb

    reach = d + 1
    near_edges = region.edges().extended(reach, reach, reach, reach, False)
    cuts = other_region.interacting(near_edges)
    window = cuts.minkowski_sum(kdb.Box(-reach, -reach, reach, reach))
    return region.interacting(window), cuts


def two_layer_edge_pairs(check: str, region: Any, other_region: Any, d: int) -> Any:
    """``region.<check>_check(other_region, d)``, with ``"enclosing"`` evaluated
    only on the operands that can produce a pair (:func:`enclosing_operands`).

    Every other two-layer kind runs the primitive on the full operands, as it
    always has.
    """
    if check == "enclosing":
        near_region, near_cuts = enclosing_operands(region, other_region, d)
        return near_region.enclosing_check(near_cuts, d)
    return getattr(region, f"{check}_check")(other_region, d)
