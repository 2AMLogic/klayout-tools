"""Non-adjacent metal overlap findings for ``klt extract --parasitics``
(issue #10570).

The vertical-overlap coupling pass
(:mod:`klayout_tools.extract_parasitics_coupling`) charges a net pair only
where their conductors overlap on **adjacent** metal levels. Where a
conductor on level ``N`` lies over another net's conductors on level ``N-2``
or lower with nothing drawn on the metal levels between them, that pass
writes no coupling element, both nets keep their full ground capacitance,
and -- before this module -- nothing in the report said so: ``coupled[]`` was
simply short and every coefficient-gap list empty. A MiM capacitor bottom
plate, or any wide plate or shield over devices and their lower-metal
wiring, faces thousands of square micrometres of other nets exactly this
way.

:func:`compute_unmodelled_overlaps` measures that geometry from the ground
pass's own per-net regions, and :func:`attach_unmodelled_overlaps` puts it
on the finished report as ``parasitics.unmodelled_overlaps[]`` (the net
pairs worth naming), ``parasitics.unmodelled_overlap_by_layer_pair`` (the
measured nets' whole total) and one ``warnings[]`` summary above a
threshold. All **diagnostics only**: no R or C value changes, so
``parasitics.model_revision`` and ``PARASITIC_MODEL_SCOPE`` are untouched.
Coupling to device poly and any capacitance estimate for this overlap are
outside this increment.

A leaf like the coupling module -- it imports only ``klayout.db``, the deck
types and ``spice_safe_net_name``, never
:mod:`klayout_tools.extract_parasitics` (which imports it) -- and, like the
rest of the parasitics subsystem, a **private implementation module, not
part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_base import spice_safe_net_name
from .extract_progress_phases import phase

if TYPE_CHECKING:
    from collections.abc import Mapping

    import klayout.db as kdb

    from .decks import ExtractionDeck

#: Exposed overlap area (square micrometres) at or above which one net pair's
#: overlap becomes a ``parasitics.unmodelled_overlaps[]`` finding (issue
#: #10570). Ordinary routing leaves a sub-square-micrometre crossover
#: wherever a wire passes over another two levels away -- tens of thousands
#: of them on a routed block -- so the per-pair list is kept to plate- and
#: strap-scale overlaps. A smaller one is not dropped from the report: every
#: exposed overlap between two measured nets, listed or not, is counted in
#: ``parasitics.unmodelled_overlap_by_layer_pair``.
UNMODELLED_OVERLAP_MIN_UM2 = 10.0

#: Exposed overlap area (square micrometres) at or above which the findings
#: are summarised in ``warnings[]`` -- plate- or shield-scale geometry. 100
#: um^2 is the issue's own motivating example, a 10 x 10 um plate.
UNMODELLED_OVERLAP_WARN_UM2 = 100.0

#: Decimal places every ``area_um2`` is rounded to -- the same
#: ``_PARAM_PRECISION_UM`` ``dead_metal[].area_um2`` uses.
_AREA_PRECISION_UM = 6

#: Shape property key a :class:`_NetShapeIndex` stores each shape's net
#: ordinal under.
_NET_INDEX_PROPERTY = 1


class _NetShapeIndex:
    """Bounding-box-indexed copy of one metal level's per-net geometry: the
    :class:`~klayout_tools._layout.ActiveIndex` idiom (issue #2751), extended
    to carry each shape's net.

    Every measured net's polygons on the level are inserted into one scratch
    cell with the net's ordinal in ``nets`` as a shape property, so
    :meth:`local_regions` pulls, through the shape tree's own spatial query,
    only the shapes whose bounding box touches a query box. A whole net's
    ``Region`` is never handed to a boolean here -- a wide plate or a clock
    strap has thousands of polygons, and ``Region & Region`` is priced by the
    larger operand -- so attributing one exposed piece costs what the shapes
    near it cost, not what the nets under and over it do as a whole."""

    def __init__(
        self,
        nets: Mapping[kdb.Net, kdb.Region],
        net_ids: Mapping[kdb.Net, int],
        net_names: Mapping[kdb.Net, str],
    ) -> None:
        import klayout.db as kdb

        layout = kdb.Layout()
        # The layout is kept, not just the cell: a KLayout child object does
        # not keep its parent alive, and the cell dies with it.
        self._layout = layout
        self._cell = layout.create_cell("NETS")
        self._layer = layout.layer(0, 0)
        shapes = self._cell.shapes(self._layer)
        self.nets: list[kdb.Net] = []
        self.ids: list[int] = []
        # Report-boundary spelling (issue #1162), as `parasitics.nets[].net`.
        self.names: list[str] = []
        for net, region in nets.items():
            index = len(self.nets)
            self.nets.append(net)
            self.ids.append(net_ids[net])
            self.names.append(spice_safe_net_name(net_names[net]))
            for polygon in region.each():
                shapes.insert(polygon).set_property(_NET_INDEX_PROPERTY, index)

    def local_regions(self, box: kdb.Box) -> dict[int, kdb.Region]:
        """Each measured net's own shapes whose bounding box touches ``box``,
        keyed by the net's ordinal -- read from the spatial query alone."""
        import klayout.db as kdb

        found: dict[int, list[kdb.Polygon]] = {}
        it = self._cell.begin_shapes_rec_touching(self._layer, box)
        while not it.at_end():
            shape = it.shape()
            index = shape.property(_NET_INDEX_PROPERTY)
            if index is not None:
                found.setdefault(index, []).append(shape.polygon)
            it.next()
        return {index: kdb.Region(polys) for index, polys in found.items()}

    def regions_inside(self, piece: kdb.Polygon) -> dict[int, kdb.Region]:
        """Each measured net's geometry **inside** ``piece``, keyed by the
        net's ordinal; a net with none there is left out. One boolean per
        net near the piece: a pour or a guard ring has a bounding box that
        touches every net it encloses and an outline that reaches none of
        them."""
        import klayout.db as kdb

        piece_region = kdb.Region(piece)
        inside: dict[int, kdb.Region] = {}
        for index, region in self.local_regions(piece.bbox()).items():
            clipped = piece_region & region
            if not clipped.is_empty():
                inside[index] = clipped
        return inside

    def plate(self, ordinal: int, level: int, deck: ExtractionDeck) -> dict[str, Any]:
        """One side of a finding: a net (name and ``net_id``) and the metal
        level its exposed conductor sits on."""
        layer, datatype = deck.metals[level]
        return {
            "net": self.names[ordinal],
            "net_id": self.ids[ordinal],
            "metal_index": level,
            "layer": layer,
            "datatype": datatype,
        }


def _level_drawn(
    drawn: Mapping[str, kdb.Region], num_levels: int, deck: ExtractionDeck
) -> dict[int, kdb.Region]:
    """Pass 1's ``"metal<i>"`` drawn regions re-keyed by level index, for the
    levels both the parasitics pass and the deck's routing stack declare."""
    return {
        level: drawn[f"metal{level}"]
        for level in range(min(num_levels, len(deck.metals)))
        if f"metal{level}" in drawn
    }


def _pair_zone(
    level_drawn: Mapping[int, kdb.Region],
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    lo: int,
    hi: int,
) -> kdb.Region | None:
    """The exposure zone of the non-adjacent level pair ``(lo, hi)``: the
    part of level ``lo``'s drawn geometry that lies under level ``hi``'s with
    **no conductor drawn on any metal level between them** --
    ``drawn[lo] & drawn[hi]`` minus each intervening level's drawn union.

    ``None`` when the pair cannot produce a finding and so is skipped without
    further work: either level has no measured net on it, any level of the
    span ``lo..hi`` has no drawn region (what lies between the two then
    cannot be judged, and such a pair is never reported rather than guessed
    at), or nothing is exposed. Only *metal* levels shield; the deck's via
    layers between them are not consulted (the finding is stated in the
    routing stack's own levels, as ``docs/cli/extract.md`` documents).
    """
    if not (metal_regions[lo] and metal_regions[hi]):
        return None
    if not all(level in level_drawn for level in range(lo, hi + 1)):
        return None
    zone = level_drawn[lo] & level_drawn[hi]
    for mid in range(lo + 1, hi):
        zone = zone - level_drawn[mid]
    return None if zone.is_empty() else zone


def _exposed_areas(
    zone: kdb.Region, lower: _NetShapeIndex, upper: _NetShapeIndex
) -> dict[tuple[int, int], int]:
    """Exposed area in DBU^2 inside ``zone`` per distinct net pair, keyed by
    the two nets' ordinals ``(lower, upper)``.

    ``zone`` is walked as its merged pieces, which share no area, so the
    per-piece areas of one net pair add up exactly. Each net is clipped to
    the piece *before* any pairing (:meth:`_NetShapeIndex.regions_inside`),
    for two reasons. A net pair's raw overlap can extend beyond this piece
    into a shielded part of the level pair, and attributing that here would
    count it again under the piece it is exposed in. And only nets with
    geometry in the piece are paired: a pour's piece has every net the pour
    encloses inside its bounding box, on both levels, and pairing those
    would cost the product of the two counts for no area. A net's own
    overlap with itself (its via stack two levels apart) is skipped for the
    reason the vertical pass skips it: that is connectivity, not coupling.
    """
    areas: dict[tuple[int, int], int] = {}
    for piece in zone.merged().each():
        lower_inside = lower.regions_inside(piece)
        if not lower_inside:
            continue
        upper_inside = upper.regions_inside(piece)
        for i_lo, region_lo in lower_inside.items():
            for i_hi, region_hi in upper_inside.items():
                if lower.nets[i_lo] is upper.nets[i_hi]:
                    continue
                exposed = region_lo & region_hi
                if not exposed.is_empty():
                    pair = (i_lo, i_hi)
                    areas[pair] = areas.get(pair, 0) + exposed.area()
    return areas


def _index_for(
    indexes: dict[int, _NetShapeIndex],
    level: int,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
) -> _NetShapeIndex:
    """The level's :class:`_NetShapeIndex`, built on first use -- a level no
    non-empty exposure zone names is never indexed."""
    if level not in indexes:
        indexes[level] = _NetShapeIndex(metal_regions[level], net_ids, net_names)
    return indexes[level]


def _finding_sort_key(finding: dict[str, Any]) -> tuple[Any, ...]:
    """``(lower net, upper net, lower level, upper level, area, ids)``."""
    lower, upper = finding["lower"], finding["upper"]
    return (
        lower["net"],
        upper["net"],
        lower["metal_index"],
        upper["metal_index"],
        finding["area_um2"],
        lower["net_id"],
        upper["net_id"],
    )


def empty_unmodelled_overlap_fields() -> dict[str, Any]:
    """Both fields, empty: what a parasitics pass with no layout to inspect
    reports, so every `--parasitics` report carries them."""
    return {"unmodelled_overlaps": [], "unmodelled_overlap_by_layer_pair": {}}


def _empty_bucket() -> dict[str, Any]:
    """A ``unmodelled_overlap_by_layer_pair`` value before any net pair is
    folded in."""
    return {"count": 0, "area_um2": 0.0}


def compute_unmodelled_overlaps(
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    deck: ExtractionDeck,
    dbu: float,
    drawn: Mapping[str, kdb.Region],
) -> dict[str, Any]:
    """The two additive ``parasitics`` fields (issue #10570) describing every
    non-adjacent metal-level overlap between two *distinct* nets that has no
    conductor between it and therefore carries no coupling element.

    For each level pair ``(lo, hi)`` with ``hi - lo >= 2`` of the deck's
    routing stack -- adjacent pairs are the vertical pass's own, whether or
    not the deck curates their coefficient -- the exposure zone is
    :func:`_pair_zone`, and a net pair's exposed overlap is the area of
    ``lower net's shapes on lo & upper net's shapes on hi`` inside it.
    ``metal_regions[i][net]`` is a measured net's raw region on level ``i``
    (so under ``--parasitics-net`` only a measured net can be a plate, while
    *any* drawn conductor still shields), ``net_ids`` its cluster id and
    ``net_names`` its identity name; ``drawn`` is Pass 1's per-role whole-
    layout regions keyed ``"metal<i>"``, from :func:`klayout_tools.
    extract_parasitics_drawn._role_drawn_regions`. An empty ``drawn`` --
    no ``layout``/``top_cell`` -- yields both fields empty: with no view of
    what lies between two levels there is no honest finding to make.

    Returns:

    - ``"unmodelled_overlaps"``: one ``{"lower": <plate>, "upper": <plate>,
      "area_um2": number}`` entry per net pair and level pair whose exposed
      area is at least :data:`UNMODELLED_OVERLAP_MIN_UM2`, sorted by
      :func:`_finding_sort_key` for deterministic output.
    - ``"unmodelled_overlap_by_layer_pair"``: ``{"<lo>/<hi>": {"count": <net
      pairs with exposed overlap>, "area_um2": <their total exposed area>}}``
      for every level pair with any, listed or not. Measured nets only,
      like the list: overlap with the substrate net, with metal that joins
      no net or with a net ``--parasitics-net`` left out is in neither.
    """
    phase("unmodelled_overlaps")
    num_levels = len(metal_regions)
    level_drawn = _level_drawn(drawn, num_levels, deck)
    indexes: dict[int, _NetShapeIndex] = {}
    by_layer_pair: dict[str, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    for lo in range(num_levels - 2):
        for hi in range(lo + 2, num_levels):
            zone = _pair_zone(level_drawn, metal_regions, lo, hi)
            if zone is None:
                continue
            lower = _index_for(indexes, lo, metal_regions, net_ids, net_names)
            upper = _index_for(indexes, hi, metal_regions, net_ids, net_names)
            areas = _exposed_areas(zone, lower, upper)
            if not areas:
                continue
            bucket = by_layer_pair.setdefault(f"{lo}/{hi}", _empty_bucket())
            for (i_lo, i_hi), area_dbu2 in areas.items():
                area_um2 = area_dbu2 * dbu * dbu
                bucket["count"] += 1
                bucket["area_um2"] += area_um2
                if area_um2 >= UNMODELLED_OVERLAP_MIN_UM2:
                    findings.append(
                        {
                            "lower": lower.plate(i_lo, lo, deck),
                            "upper": upper.plate(i_hi, hi, deck),
                            "area_um2": round(area_um2, _AREA_PRECISION_UM),
                        }
                    )
    for bucket in by_layer_pair.values():
        bucket["area_um2"] = round(bucket["area_um2"], _AREA_PRECISION_UM)
    findings.sort(key=_finding_sort_key)
    return {
        "unmodelled_overlaps": findings,
        "unmodelled_overlap_by_layer_pair": by_layer_pair,
    }


def attach_unmodelled_overlaps(
    report: dict[str, Any] | None,
    parasitic_nets: tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]
    | None,
    warnings: list[str],
) -> None:
    """Add the two ``unmodelled_overlap`` fields to a finished ``parasitics``
    block, in place, plus one summary to ``warnings`` when a finding is
    large enough.

    ``parasitic_nets`` is :func:`klayout_tools.extract_parasitics.
    _compute_parasitics`'s ``(ground_nets, coupled_pairs, unmodelled
    overlap fields)``. A no-op for ``report is None`` (no ``--parasitics``).
    The summary counts the findings whose ``area_um2`` is at least
    :data:`UNMODELLED_OVERLAP_WARN_UM2` -- one entry per run, not one per
    finding, so a layout with many of them cannot flood ``warnings[]``.
    """
    if report is None:
        return
    assert parasitic_nets is not None
    report.update(parasitic_nets[2])
    flagged = [
        finding
        for finding in report["unmodelled_overlaps"]
        if finding["area_um2"] >= UNMODELLED_OVERLAP_WARN_UM2
    ]
    if not flagged:
        return
    largest = max(flagged, key=lambda finding: finding["area_um2"])
    lower, upper = largest["lower"], largest["upper"]
    warnings.append(
        "--parasitics computes vertical coupling between adjacent metal "
        "levels only: "
        f"{len(flagged)} net pair(s) overlap on non-adjacent levels with no "
        "conductor between them over at least "
        f"{UNMODELLED_OVERLAP_WARN_UM2:g} um^2 each (largest "
        f"{largest['area_um2']:g} um^2 of {lower['layer']}/{lower['datatype']} "
        f"under {upper['layer']}/{upper['datatype']} between "
        f"'{lower['net']}' and '{upper['net']}') -- that overlap carries no "
        "coupling capacitor and still charges each net to the substrate "
        "node. See parasitics.unmodelled_overlaps[] and docs/cli/extract.md's "
        "'Non-adjacent metal overlap' section."
    )
