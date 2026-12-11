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

It is not free, though: its four extra KLayout passes are paid in full whether
or not they drop anything. On a layout drawn at the deck's own minimum
enclosure every cut sits within reach of a conductor edge, nothing is dropped,
and the reduction ran 4.6x to 6.6x *slower* than the plain primitive (review of
#9797). :func:`reduction_pays` first checks the number of conductor edges per
cut, since even the probe scans those edges. It then samples the cuts
(:func:`sampled_near_edge_cuts`) and reduces only when few are near an edge.
Both routes report identical edge pairs.
"""

from __future__ import annotations

from typing import Any

# The probe samples ``_PROBE_BANDS`` thin full-height bands of the cut bounding
# box, each ``1 / _PROBE_COVERAGE`` of an even share of its width, so about
# ``1 / _PROBE_COVERAGE`` of the cuts are looked at. Band positions follow the
# golden-ratio sequence rather than a regular pitch, so a layout repeating at a
# regular pitch cannot line up with them and bias the estimate.
_PROBE_BANDS = 32
_PROBE_COVERAGE = 64
_GOLDEN_RATIO_FRACTION = 0.6180339887498949

# Fewer sampled cuts than this say nothing about the whole layout, and a layout
# that small is cheap to check plainly anyway: take the plain route.
_PROBE_MIN_SAMPLE = 2000

# The reduction pays only while the cuts it keeps stay a small share of all of
# them. Measured against the plain primitive on 200,000 cuts (KLayout 0.30.14,
# one process), reduced/plain time was 0.08x with no cut near an edge, 0.42x at
# 5 %, 0.76x at 10 %, 1.22x at 15 %, 1.89x at 25 % and 7.4x with every cut near
# an edge: break-even sits near 12 %, so 10 % never loses where the plain
# primitive is cheap. Where it is expensive the reduction wins at higher shares,
# so this is the conservative side of the trade. On ``die_top`` it keeps every
# Metal1-Metal5 contact/via rule and Poly2's contact rule on the reduced route
# (0.01 % to 4 % of cuts near an edge; ``metal1.enclosing.contact.1`` 0.36 %,
# 323 s plain) and sends only ``comp.enclosing.contact.1`` (15 %) back to the
# plain primitive, which the reduction had sped up from 127 s to 96 s.
_MAX_NEAR_FRACTION = 0.10

# On the 200,000-cut stubbed straps from #9800, varying the stub pitch gave
# reduced/plain times of 0.87x at 1.35 edges per cut, 0.96x at 1.61 and 1.10x
# at 2.01. Leave some margin below break-even. On die_top, Metal1 has 0.12
# edges per contact and 0.29 per via1.
_MAX_EDGES_PER_CUT = 1.5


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


def sampled_near_edge_cuts(region: Any, other_region: Any, d: int) -> tuple[int, int]:
    """``(near, sampled)``: how many of a fixed sample of ``other_region``'s cuts
    lie within reach of a ``region`` edge, out of how many were sampled.

    ``near`` uses the same ``reach = d + 1`` box test as
    :func:`enclosing_operands`, so ``near / sampled`` estimates the share of
    cuts that reduction would keep. Only the conductor edges touching the
    dilated sample are extended and tested, never every edge's box.
    """
    import klayout.db as kdb

    reach = d + 1
    box = other_region.bbox()
    width = box.width()
    band = max(width // (_PROBE_BANDS * _PROBE_COVERAGE), 1)
    bands = kdb.Region()
    for i in range(_PROBE_BANDS):
        share = (i + 1) * _GOLDEN_RATIO_FRACTION % 1.0
        left = box.left + int(share * max(width - band, 0))
        bands.insert(
            kdb.Box(left, box.bottom, left + band, max(box.top, box.bottom + 1))
        )
    sample = other_region.interacting(bands)
    sampled = sample.count()
    if not sampled:
        return 0, 0
    window = sample.minkowski_sum(kdb.Box(-reach, -reach, reach, reach))
    near_edges = region.edges().interacting(window)
    near_edges = near_edges.extended(reach, reach, reach, reach, False)
    return sample.interacting(near_edges).count(), sampled


def reduction_pays(region: Any, other_region: Any, d: int) -> bool:
    """Whether :func:`enclosing_operands` is expected to beat the plain primitive.

    Probe the near-edge share only when the conductor edges fit the per-cut
    budget. The sample must then be large enough to judge and at most
    ``_MAX_NEAR_FRACTION`` of it may sit within reach of a conductor edge.
    """
    cut_count = other_region.count()
    if region.is_empty() or cut_count < _PROBE_MIN_SAMPLE:
        return False
    # Each hull or hole vertex contributes one edge. Count vertices on the
    # existing polygons so we can stop early without allocating an Edges layer.
    remaining_edges = _MAX_EDGES_PER_CUT * cut_count
    for polygon in region.each():
        remaining_edges -= polygon.num_points()
        if remaining_edges < 0:
            return False
    near, sampled = sampled_near_edge_cuts(region, other_region, d)
    return sampled >= _PROBE_MIN_SAMPLE and near <= _MAX_NEAR_FRACTION * sampled


def two_layer_edge_pairs(check: str, region: Any, other_region: Any, d: int) -> Any:
    """``region.<check>_check(other_region, d)``, with ``"enclosing"`` evaluated
    only on the operands that can produce a pair (:func:`enclosing_operands`)
    when :func:`reduction_pays` says that is the faster route.

    Every other two-layer kind runs the primitive on the full operands, as it
    always has.
    """
    if check == "enclosing" and reduction_pays(region, other_region, d):
        near_region, near_cuts = enclosing_operands(region, other_region, d)
        return near_region.enclosing_check(near_cuts, d)
    return getattr(region, f"{check}_check")(other_region, d)
