"""ASAP7 post-merge M4 track-grid repair for the DEF -> GDS merge
(issue #7817).

A routed ASAP7 block can still carry deck-flagged M4 markers no
``request.*`` field reaches (#4501, #6596, #7817): the detailed router
occasionally emits an M4 shape whose horizontal edges sit off the deck's
24 nm across-track grid (``M4.AUX.1``), a minimum-width rectangle off the
48 nm routing-track grid (``M4.AUX.2``), or a merged polygon whose local
across-track width is an *even* integer multiple of 24 nm
(``M4.W.3`` -- 48, 96, ... 480; an 84 nm width is *not* itself flagged).
The request has no router option to drive (no ``detailed_route`` knob
places or snaps line ends, read 2026-11-18), and a global snap of every
routed M4 shape is what closing #4501 rejected.

This pass repairs those three families on the merged layout, after the
merge, the same way :func:`~klayout_tools.place_and_route_power_stack.
repair_power_stack` (#6909) repairs what it owns:

* **Grow-only.** Metal is only ever added, never removed or moved in x --
  no open, no shrunk via enclosure, every wire end kept.
* **One rectangle per repaired polygon.** A candidate patch is the
  polygon's own x-extent over the smallest containing band ``[a, b]``
  whose edges are on the 24 nm grid and whose height is an *odd* integer
  multiple of 24 nm (<= 456 nm, so the result also clears ``W.1``/``W.2``
  and stays out of ``W.3``'s even-multiple classes; a 24 nm band must
  additionally sit on the 48 nm track grid so it clears ``AUX.2``). The
  result is a perfect rectangle, so a notched or pad-merged polygon also
  stops bending (``M4.AUX.3``) as a side effect.
* **Checked before drawn.** The band plus the ``M4.S.1``/``S.2`` spacing
  ring around it must hold no other M4 polygon -- a patch can only merge
  with the conductor it repairs, never bridge two nets. Then the deck's
  whole M4 width/space/grid family (``W.1``-``W.3``, ``W.5``, ``S.1``,
  ``S.2``, ``AUX.1``, ``AUX.2``) plus the ``V3.M4.AUX.2`` exact-width
  rule is re-run on the local M4 and V3 with and without the patch, and
  any violation the layout did not already have refuses the patch. The
  V3 mirror is what protects a via landing: growing M4 past a V3 cut
  whose edges coincide with the wire's (the only ``V3.M4.AUX.2``-clean
  configuration) would newly flag that rule, so an off-grid wire that
  carries its own V3 is **left** for M4-only moves -- repairing it needs
  via geometry this pass deliberately does not touch.
* **Report, never force.** A target no candidate repairs safely is
  counted in ``left`` and stays exactly what the packaged ASAP7 deck
  flags (``klt drc --engine klayout --deck-file``).
* **Say which kind is left.** ``left_by_class`` counts every unrepaired
  target once, under the first class of :data:`_LEFT_CLASSES` that fits
  (issue #12571): one its own V3 pins whatever stands around it -- with
  a V4 stacked on that V3, or without -- then one a neighbouring M4
  conductor refused a band of, then anything else. The class is read off
  the merged geometry and changes no decision.

Every question a candidate asks is about the nanometres around its target,
so each is answered from an index of the layer near the band -- the patched
M4 index of :mod:`~klayout_tools.place_and_route_power_stack_index`, and
the merged V3/V4 cuts and the M4.pin labels each in a scratch ``Shapes``
container -- never by a boolean over the whole layer, which made a pass on
a large block cost targets x layer polygons (issue #11644). The answers
are the whole-layer ones: a candidate is judged against whole merged
polygons, and the patches drawn for earlier targets are visible to later
ones. Once the scan has found the targets, the pass says how many there
are on the merge's log before it repairs the first.

``repaired`` is a statement about the three M4 families and nothing else
(issue #12601). The re-check refuses a band that would *add* a
``V3.M4.AUX.2`` violation; a landing that already fails that rule -- an M4
pad taller than its V3 cut -- fails it identically with and without the
band, so the pad is banded, counted ``repaired``, and still fails the deck.
Clearing it would take metal away from a via landing, which a grow-only
pass cannot do. The report therefore carries ``v3_landing_check``, the
deck's own ``V3.M4.AUX.2`` expression measured over the whole layer once
the bands are drawn
(:mod:`~klayout_tools.place_and_route_v3_landing`), counted in V3 cuts and
kept apart from ``targets``/``repaired``/``left``.

The rule thresholds, the strip decomposition and the re-check itself live
in :mod:`~klayout_tools.place_and_route_m4_grid_rules`; this module picks,
checks and draws the bands. Other PDK families skip this pass.
"""

from __future__ import annotations

from typing import Any

from ._touching_region_index import TouchingRegionIndex
from .pdk_families import pdk_variant_family
from .place_and_route_m4_grid_rules import (
    _ACROSS_SPACE_NM,
    _ALONG_SPACE_NM,
    _GRID_NM,
    _MAX_WIDTH_NM,
    _family_violations,
    _is_target,
    _nm_to_dbu,
    _v3_landing_findings,
)
from .place_and_route_post_route import post_route_count, post_route_note
from .place_and_route_power_stack_index import PatchedLayer
from .place_and_route_v3_landing import check_v3_landings, v3_landing_report

_ASAP7_FAMILY = "asap7"

#: Clearance that bounds the local re-check context: every rule a patch
#: can reach lies inside it (the family's worst threshold is ``W.5``'s
#: 44 nm), plus a margin.
_REACH_NM = 48.0

_LEF_LAYERS = ("M4", "V3")

#: The classes ``left_by_class`` counts an unrepaired target under, in the
#: order :func:`_left_class` tries them; a target is counted under the
#: first that fits, so the counts add up to ``left`` (issue #12571).
#:
#: * ``v3_v4_stack`` -- the target's own V3 pins it (:func:`_v3_pins`) and
#:   a V3 and a V4 overlap each other on it: a stacked landing.
#: * ``v3_only`` -- the target's own V3 pins it and no V4 is stacked on a
#:   V3 of it.
#: * ``neighbour_spacing`` -- no V3 pins it, and the ``M4.S.1``/``S.2``
#:   ring of at least one candidate band held another M4 conductor.
#: * ``other`` -- neither: a foreign cut or pin label under every patch,
#:   another rule of the family, or no candidate band at all.
_LEFT_CLASSES = ("v3_v4_stack", "v3_only", "neighbour_spacing", "other")


def _report(status: str, reason: str | None = None) -> dict[str, Any]:
    """The pass's report with nothing counted. A skipped pass measured no
    landing either, so its ``v3_landing_check`` is skipped for the same
    reason rather than reading clean."""
    return {
        "status": status,
        "reason": reason,
        "patches": 0,
        "targets": 0,
        "repaired": 0,
        "left": 0,
        "left_by_class": dict.fromkeys(_LEFT_CLASSES, 0),
        "v3_landing_check": v3_landing_report(
            "skipped" if status == "skipped" else "clean", reason
        ),
    }


def _candidate_bands(
    bbox: Any, grid: int, track: int, wmax: int
) -> list[tuple[int, int]]:
    """Containing bands ``[a, a + height]`` for a polygon's y extent, in
    the order they are tried: smallest height first, then most balanced
    growth, then lowest. Every edge lands on the grid, every height is an
    odd multiple of it (so ``W.3``'s even-multiple classes are escaped),
    a grid-high band sits on the track grid (``AUX.2``), and no band
    exceeds ``W.2``'s maximum (which caps the odd multiples at 456 nm)."""
    y0, y1 = bbox.bottom, bbox.top
    bands: list[tuple[int, int, int, int]] = []
    for k in range(1, wmax // grid + 1, 2):
        height = k * grid
        if height > wmax:
            break
        a = (y0 // grid) * grid
        while a + height >= y1 and a <= y0:
            if not (k == 1 and a % track):
                bands.append((height, max(y0 - a, a + height - y1), a, a + height))
            a -= grid
    return [(entry[2], entry[3]) for entry in sorted(bands)]


class _CutIndex:
    """One cut layer (V3 or V4), merged once and loaded into a
    :class:`~klayout_tools._touching_region_index.TouchingRegionIndex`
    (issue #11644): a probe's candidates are the merged polygons near it,
    and the layer's ``Region.interacting`` runs on those alone, where on the
    whole layer it merged and swept every cut per question. The merge is the
    whole layer's, so two touching cuts still answer as the one polygon the
    layer's own ``interacting`` reported."""

    def __init__(self, cuts: Any) -> None:
        self._index = TouchingRegionIndex(cuts.merged())

    def interacting(self, probe: Any) -> Any:
        """What ``cuts.interacting(probe)`` returned: the merged cut
        polygons overlapping or touching the ``probe`` region."""
        return self._index.touching(probe.bbox()).interacting(probe)


class _LabelIndex:
    """The M4 pin labels in a scratch ``Shapes`` container, so that
    ``Texts.interacting`` runs on the labels near the probe alone."""

    def __init__(self, kdb: Any, labels: Any) -> None:
        self._kdb = kdb
        self._layout = kdb.Layout()
        self._shapes = self._layout.create_cell("LABELS").shapes(
            self._layout.layer(0, 0)
        )
        self._shapes.insert(labels)

    def interacting(self, probe: Any) -> Any:
        """What ``labels.interacting(probe)`` returned: the labels inside
        or on the edge of the ``probe`` region."""
        near = self._kdb.Texts(
            [shape.text for shape in self._shapes.each_touching(probe.bbox())]
        )
        return near.interacting(probe)


def _adds_family_violation(
    kdb: Any,
    *,
    layer: PatchedLayer,
    v3: _CutIndex,
    patch: Any,
    band_box: Any,
    dbu_um: float,
) -> bool:
    """True when drawing ``patch`` would give the local M4 -- or a local
    V3 landing on it -- a violation of :func:`_family_violations`' rules
    that the layout does not already have. A violation the patch removes
    never counts; one it leaves untouched never counts either.

    The local M4 is the whole merged polygon of every conductor the
    context reaches, earlier patches included, exactly what
    ``m4.interacting(context)`` returned from the whole layer."""
    reach = _nm_to_dbu(_REACH_NM, dbu_um)
    context = band_box.enlarged(reach, reach)
    local = layer.polygons(context)
    v3_local = v3.interacting(kdb.Region(context))
    before = _family_violations(kdb, local, v3_local, dbu_um)
    after = _family_violations(kdb, (local + patch).merged(), v3_local, dbu_um)
    return bool(after - before)


def _v3_pins(
    kdb: Any, *, target: Any, bands: list[Any], v3: Any, dbu_um: float
) -> bool:
    """True when the V3 the target carries refuses every candidate band,
    whatever stands around the target.

    A band replaces the target by the band's own rectangle, so the only
    horizontal M4 edges left under the target's cuts are the band's two.
    ``V3.M4.AUX.2`` wants each horizontal V3 edge on one of them: a V3
    edge that lies on the target's edge now and inside the band afterwards
    is a violation the layout did not have, which is what refuses the band
    in :func:`_adds_family_violation`. This asks that one rule of the
    target and its own V3 alone -- no neighbour, no spacing ring -- so the
    answer is the same for a target every band of which a neighbour
    refused first."""
    if not bands or v3.is_empty():
        return False
    before = _v3_landing_findings(kdb, target, v3, dbu_um)
    return all(
        _v3_landing_findings(kdb, kdb.Region(band), v3, dbu_um) - before
        for band in bands
    )


def _left_class(
    kdb: Any,
    *,
    poly: Any,
    bands: list[Any],
    ring_refused: bool,
    cuts: tuple[_CutIndex, _CutIndex],
    dbu_um: float,
) -> str:
    """The one class of :data:`_LEFT_CLASSES` an unrepaired target is
    counted under. ``bands`` are the candidates that had metal to add and
    ``ring_refused`` says whether the spacing ring of any of them held
    another conductor.

    Every answer is read off the merged geometry: the target polygon, the
    merged V3 and V4 polygons overlapping it, and the M4 the ring met. It
    says nothing of the DEF statement that drew any of them."""
    target = kdb.Region(poly)
    v3 = cuts[0].interacting(target).overlapping(target)
    if _v3_pins(kdb, target=target, bands=bands, v3=v3, dbu_um=dbu_um):
        v4 = cuts[1].interacting(target)
        return "v3_only" if (v3 & v4 & target).is_empty() else "v3_v4_stack"
    return "neighbour_spacing" if ring_refused else "other"


def _repair_polygon(
    kdb: Any,
    *,
    top_cell: Any,
    m4_index: int,
    layer: PatchedLayer,
    poly: Any,
    cuts: tuple[_CutIndex, _CutIndex],
    labels: _LabelIndex,
    dbu_um: float,
) -> tuple[Any | None, str | None]:
    """Draw the first safe band for one target polygon and return the
    patch region that was inserted with ``None``, or -- when no candidate
    is safe -- ``None`` with the class the target is left under
    (:func:`_left_class`). ``layer`` holds the M4 as merged plus every
    patch drawn so far; the caller adds the returned patch to it."""
    grid = _nm_to_dbu(_GRID_NM, dbu_um)
    track = 2 * grid
    wmax = _nm_to_dbu(_MAX_WIDTH_NM, dbu_um)
    along = _nm_to_dbu(_ALONG_SPACE_NM, dbu_um)
    across = _nm_to_dbu(_ACROSS_SPACE_NM, dbu_um)
    poly_region = kdb.Region(poly)
    bbox = poly.bbox()
    bands: list[Any] = []
    ring_refused = False
    for bottom, top in _candidate_bands(bbox, grid, track, wmax):
        band_box = kdb.Box(bbox.left, bottom, bbox.right, top)
        patch = kdb.Region(band_box) - poly_region
        if patch.is_empty():
            continue
        bands.append(band_box)
        # The band together with the S.1/S.2 spacing ring around it must
        # hold no other M4 polygon: the patch can only ever merge with
        # the conductor it repairs, and no new spacing pair appears at
        # less than the thresholds the ring already keeps clear. The zone
        # lies outside the target, so any M4 in it is another conductor's.
        zone = kdb.Region(band_box.enlarged(along, across)) - poly_region
        if not (zone & layer.near(zone.bbox())).is_empty():
            ring_refused = True
            continue
        if (
            any(
                not cut.interacting(patch).not_overlapping(poly_region).is_empty()
                for cut in cuts
            )
            or not labels.interacting(patch).not_interacting(poly_region).is_empty()
        ):
            continue
        if _adds_family_violation(
            kdb,
            layer=layer,
            v3=cuts[0],
            patch=patch,
            band_box=band_box,
            dbu_um=dbu_um,
        ):
            continue
        for piece in patch.each():
            top_cell.shapes(m4_index).insert(piece)
        return patch, None
    return None, _left_class(
        kdb,
        poly=poly,
        bands=bands,
        ring_refused=ring_refused,
        cuts=cuts,
        dbu_um=dbu_um,
    )


def _contacts(kdb, layout, top_cell, lef_to_gds):
    def cut_layer(name, default):
        index = layout.find_layer(*lef_to_gds.get(name, default))
        if index is None:
            return kdb.Region()
        return kdb.Region(top_cell.begin_shapes_rec(index))

    cuts = cut_layer("V3", (35, 0)), cut_layer("V4", (45, 0))
    label_index = layout.find_layer(lef_to_gds["M4"][0], 251)
    labels = (
        kdb.Texts(top_cell.begin_shapes_rec(label_index))
        if label_index is not None
        else kdb.Texts()
    )
    return cuts, labels


def _repair_targets(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    m4_index: int,
    m4: Any,
    targets: list[Any],
    lef_to_gds: dict[str, tuple[int, int]],
    report: dict[str, Any],
) -> None:
    """Draw a band for every target that has a safe one, in the order they
    were sorted, and count them into ``report``.

    The whole-layer work is done once, here: the M4 with the patches as
    they are drawn, the merged cuts and the pin labels. Each patch joins
    the M4 index, so later targets are checked against the geometry the
    earlier ones left behind, exactly as merging it back into the layer
    did. The pass's log gets the target count before the first repair and
    a ``done/total`` count as it goes (issue #11644)."""
    count = len(targets)
    post_route_note(f"found {count} target{'s' if count != 1 else ''}")
    layer = PatchedLayer(kdb, m4, layout.dbu)
    cuts, labels = _contacts(kdb, layout, top_cell, lef_to_gds)
    lookups = (_CutIndex(cuts[0]), _CutIndex(cuts[1]))
    pins = _LabelIndex(kdb, labels)
    for done, poly in enumerate(targets, start=1):
        patch, left_class = _repair_polygon(
            kdb,
            top_cell=top_cell,
            m4_index=m4_index,
            layer=layer,
            poly=poly,
            cuts=lookups,
            labels=pins,
            dbu_um=layout.dbu,
        )
        if patch is None:
            report["left"] += 1
            report["left_by_class"][left_class] += 1
        else:
            for piece in patch.each():
                layer.add(piece)
            report["repaired"] += 1
            report["patches"] += patch.count()
        post_route_count(done, count, "targets")


def repair_m4_grid(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    variant: str,
    lef_to_gds: dict[str, tuple[int, int]],
) -> dict[str, Any]:
    """Repair off-grid ASAP7 M4 and count repaired and remaining targets.

    Each accepted band preserves clearance to other M4 conductors, existing
    V3 and V4 connectivity and M4 pin membership. ``left_by_class`` splits
    ``left`` by :data:`_LEFT_CLASSES`; every count of it is 0 on a report
    that left nothing, a skipped one included. ``v3_landing_check`` then
    counts the V3 cuts that fail ``V3.M4.AUX.2`` on the M4 the pass leaves,
    whether or not any of them sits on a target (issue #12601).
    """
    if pdk_variant_family(variant) != _ASAP7_FAMILY:
        return _report("skipped", f"PDK family of '{variant}' is not ASAP7; no-op")
    m4_gds = lef_to_gds.get("M4")
    if m4_gds is None:
        return _report("skipped", "no M4 layer in the KLayout layer map")
    m4_index = layout.find_layer(*m4_gds)
    if m4_index is None:
        return _report("clean")

    m4 = kdb.Region(top_cell.begin_shapes_rec(m4_index)).merged()
    if m4.is_empty():
        return _report("clean")

    grid = _nm_to_dbu(_GRID_NM, layout.dbu)
    track = 2 * grid
    wmax = _nm_to_dbu(_MAX_WIDTH_NM, layout.dbu)

    # One scan of the merged layer names every target first: its count is
    # the size of the job, said before the first repair.
    targets = [
        poly
        for poly in sorted(m4.each(), key=lambda polygon: polygon.bbox())
        if _is_target(kdb, poly, grid, track, wmax)
    ]
    report = _report("clean")
    report["targets"] = len(targets)
    if targets:
        _repair_targets(
            kdb,
            layout=layout,
            top_cell=top_cell,
            m4_index=m4_index,
            m4=m4,
            targets=targets,
            lef_to_gds=lef_to_gds,
            report=report,
        )
    if report["left"]:
        report["status"] = "violations"
    elif report["patches"]:
        report["status"] = "repaired"
    # Measured last, on the M4 as it is written: the bands are in the cell.
    report["v3_landing_check"] = check_v3_landings(
        kdb, layout=layout, top_cell=top_cell, lef_to_gds=lef_to_gds
    )
    return report
