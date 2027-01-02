"""ASAP7 post-route ``VIA_*`` metal landing-pad trim for the DEF -> GDS merge
(issue #4495).

OpenROAD's ``VIA_*`` cells carry a metal landing pad on each of the two
layers they join, sized for TritonRoute's own spacing rules, which the
packaged ASAP7 deck's length-conditioned tip rules (Table 3.12.1
``M<n>.S.2``-``M<n>.S.5``) reject; ``route_drc_violation_count`` stays 0
because the router's rule set does not carry them. This pass drops a pad
polygon only when every placed instance of its via cell has that polygon
fully covered by routed/cell metal on the same layer *outside* any ``VIA_*``
cell, so connectivity is preserved by construction (overlap is same-net or
already a short). It is a documented no-op for every other PDK family -- the
GDS is not touched at all.

A pad that protrudes past the wire is shrunk to the via cut(s) it lands plus
``_CUT_ENCLOSURE_UM`` on every side, which is what changes the merged metal
region. A shrink is kept only when, in every placement, the shrunk pad still
touches the wire wherever the original pad did; otherwise the pad is left
alone. Without a cut layer in the layer map, or with no cut under the pad,
nothing is shrunk. The separate M1 extension pass measures complete facing
sides of placed V1 pads and can add metal along them when a local clearance
and connectivity check succeeds. Its count refers to placed pairs; an edge a
protruding pad cut to an ``M1.S.3`` tip is lengthened too (issue #12102), and
a notch between a pad and its own conductor is filled (issue #12600).

The returned report carries a ``tip_check`` sub-object
(:mod:`~klayout_tools.place_and_route_via_tip`): what the packaged deck's own
``M1``-``M3`` tip rules make of the merged geometry this pass leaves behind,
including how much of it is attributable to router-inserted landing pads
and, when the caller hands the routed DEF over as ``def_path``, to the
router's own ``SHAPE DRCFILL`` patch metal
(:mod:`~klayout_tools.place_and_route_def_drcfill`, issue #5740).
That is the half ``route_drc_violation_count`` cannot report, and it is why
"trimmed" never has to be read as "deck-clean". The DEF scan's own
``status``/``reason``/``unresolved`` ride along as
``tip_check.router_fill_scan`` (issue #6100), so a zero
``router_fill_violations`` is interpretable: "the router wrote no DRCFILL"
does not have to share a reading with "never measured" or "could not
resolve every item".

Layer scope (issue #4495's follow-up report: the same router-vs-deck
disagreement is not specific to the V1/M1 landing pad)
------------------------------------------------------------------------

``M1``-``M3`` over ``V1``-``V3``, which is exactly the span where both
halves of the rule set this pass is answerable to are uniform:

* the deck states the length-conditioned tip-spacing family for ``M1`` and
  applies it to ``M2``/``M3`` ("Section 3.12: rules stated for M1 apply to M2
  and M3 as well"). ``M4``-``M7`` instead get one unconditional 40 nm
  spacing, and ``M8``/``M9`` their own 80 nm-conditioned family, so a pad
  trim there would not be answering the same rule.
* every via enclosure the deck requires of those metals over those cuts is
  5 nm (``V1.M1.EN.1`` "5 & 2", ``V2.M2.EN.1``, ``V3.M3.EN.1`` note 2, and
  the ``V(x).M(x+1).EN.2`` "(5 & 5) | (5 & 0)" family), so one conservative
  all-four-sides enclosure is correct for the whole span. It stops at
  ``M4``: ``V3.M4.EN.2`` is 11 nm and ``V4``/``V5``/``V6``/``V7`` are 11 nm
  on both metals, so shrinking an ``M4``-and-above pad to a 5 nm enclosure
  would trade a tip violation for an enclosure violation.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .pdk_families import pdk_variant_family
from .place_and_route_def_drcfill import scan_def_drcfill
from .place_and_route_via_enclosure import repair_m1_v1_enclosures
from .place_and_route_via_index import via_cell_indices, wire_index
from .place_and_route_via_tip import check_via_pad_tips
from .place_and_route_via_tip_repair import (
    repair_m1_landing_pairs,
    repair_m1_landing_wire_tips,
)

_ASAP7_FAMILY = "asap7"

#: Routing layers whose ``VIA_*`` landing pads this pass may edit, and the
#: via cut layers whose enclosure bounds the shrink -- see the layer-scope
#: section above for why the span stops below ``M4``/``V4``.
_PAD_LEF_LAYERS = ("M1", "M2", "M3")
_CUT_LEF_LAYERS = ("V1", "V2", "V3")

#: Enclosure of a via cut by the metal above or below it, in microns: the
#: deck's 5 nm bound for every (``V1``-``V3``, ``M1``-``M3``) pair, applied
#: conservatively to all four sides (the DRM states it "on at least two
#: opposite sides", so requiring it on four keeps strictly more metal than
#: the rule does).
_CUT_ENCLOSURE_UM = 0.005

# Default bound on the placement work in the trim and its M1 repairs;
# ``request.via_pad_max_placements`` overrides it (issue #11779).
_MAX_VIA_PLACEMENTS = 100_000


def _report(status: str, reason: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "cells_touched": 0,
        "pads_trimmed": 0,
        "pads_shrunk": 0,
        "pads_left": 0,
        "layers": [],
    }


def _wire_region(
    kdb: Any, top_cell: Any, metal_index: int, via_indices: set[int]
) -> Any:
    """Wire on one metal layer = every shape on it reachable from the top cell
    except through a ``VIA_*`` cell (router wires, PDN, standard-cell
    pin/obstruction metal)."""
    it = top_cell.begin_shapes_rec(metal_index)
    it.unselect_cells(sorted(via_indices))
    return kdb.Region(it).merged()


def _via_placement_count(top_cell: Any, via_indices: set[int]) -> int:
    """Count top-level via placements without expanding instance arrays."""
    if not via_indices:
        return 0
    return sum(
        inst.cell_inst.size()
        for inst in top_cell.each_inst()
        if inst.cell_index in via_indices
    )


def _top_level_placements(top_cell: Any, via: Any) -> list[Any]:
    """Placements of ``via`` in the top cell; empty when it is also nested in
    another cell (conservative: the caller then leaves its pads alone)."""
    if any(p != top_cell.cell_index() for p in via.each_parent_cell()):
        return []
    placements: list[Any] = []
    for inst in top_cell.each_inst():
        if inst.cell_index == via.cell_index():
            placements.extend(inst.cell_inst.each_cplx_trans())
    return placements


def _nearby_wire(kdb: Any, wire_shapes: Any, placed_pad: Any) -> Any:
    """Fetch wire pieces whose bounding boxes touch the placed pad."""
    return kdb.Region(
        [shape.polygon for shape in wire_shapes.each_touching(placed_pad.bbox())]
    )


def _shrunk_pad(
    kdb: Any,
    pad: Any,
    cuts: Any,
    enclosure: int,
    placements: list[Any],
    wire_shapes: Any,
) -> Any:
    """``pad`` cut back to the via cut(s) it lands grown by ``enclosure``, or
    ``None`` when that is not a strict, connectivity-preserving reduction."""
    if cuts is None:
        return None
    single = kdb.Region(pad)
    landed = cuts.interacting(single)
    if landed.is_empty():
        return None
    shrunk = single & landed.sized(enclosure)
    if shrunk.is_empty() or (single - shrunk).is_empty():
        return None
    for t in placements:
        placed = single.transformed(t)
        wire = _nearby_wire(kdb, wire_shapes, placed)
        if not placed.interacting(wire).is_empty() and (
            shrunk.transformed(t).interacting(wire).is_empty()
        ):
            return None
    return shrunk


def _split_pads(
    kdb: Any,
    pads: Any,
    placements: list[Any],
    wire_shapes: Any,
    cuts: Any = None,
    enclosure: int = 0,
) -> tuple[Any, int, int]:
    """Return ``(kept pads, dropped count, shrunk count)``: a pad is dropped
    only when wire fully covers it in every placement, else shrunk to its own
    cut's enclosure zone when that keeps it connected to the wire."""
    keep = kdb.Region()
    trimmed = 0
    shrunk_count = 0
    for pad in pads.each():
        single = kdb.Region(pad)
        placed_pads = (single.transformed(t) for t in placements)
        if all(
            (placed - _nearby_wire(kdb, wire_shapes, placed)).is_empty()
            for placed in placed_pads
        ):
            trimmed += 1
            continue
        shrunk = _shrunk_pad(kdb, pad, cuts, enclosure, placements, wire_shapes)
        if shrunk is None:
            keep.insert(pad)
        else:
            keep.insert(shrunk)
            shrunk_count += 1
    return keep, trimmed, shrunk_count


def _cut_region(kdb: Any, via: Any, cut_indices: list[int]) -> Any:
    """Every via cut drawn inside ``via``, merged across cut layers, or
    ``None`` when it draws none. Merging the cut layers together is safe for
    the shrink: a cell that draws two cut layers (a stacked via) then keeps
    the union of both enclosure zones, which is strictly more metal than
    either cut alone requires."""
    cuts = kdb.Region()
    for index in cut_indices:
        cuts.insert(kdb.Region(via.shapes(index)))
    cuts = cuts.merged()
    return None if cuts.is_empty() else cuts


def _trim_one_layer(
    kdb: Any,
    *,
    top_cell: Any,
    via_cells: list[Any],
    via_indices: set[int],
    metal_index: int,
    placements: dict[int, list[Any]],
    cuts: dict[int, Any],
    enclosure: int,
    touched: set[int],
) -> dict[str, int]:
    """Trim every via cell's pads on one routing layer, editing the cells in
    place and recording in ``touched`` which were edited (so the caller counts
    a cell once however many of its layers it edits)."""
    # Index the existing merged geometry once. Each placement then needs only
    # the pieces near its pad, including wire that merely touches its edge.
    wire = _wire_region(kdb, top_cell, metal_index, via_indices)
    wire_shapes = wire_index(kdb, wire)
    counts = {"pads_trimmed": 0, "pads_shrunk": 0, "pads_left": 0}
    for via in via_cells:
        pads = kdb.Region(via.shapes(metal_index)).merged()
        if pads.is_empty():
            continue
        index = via.cell_index()
        if not placements[index]:
            counts["pads_left"] += pads.count()
            continue
        keep, trimmed, shrunk = _split_pads(
            kdb, pads, placements[index], wire_shapes, cuts[index], enclosure
        )
        counts["pads_trimmed"] += trimmed
        counts["pads_shrunk"] += shrunk
        counts["pads_left"] += pads.count() - trimmed - shrunk
        if trimmed or shrunk:
            via.shapes(metal_index).clear()
            via.shapes(metal_index).insert(keep)
            touched.add(index)
    return counts


def _trim(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    variant: str,
    lef_to_gds: dict[str, tuple[int, int]],
    via_indices: set[int],
) -> dict[str, Any]:
    """Trim ASAP7 ``VIA_*`` landing pads on every routing layer in
    :data:`_PAD_LEF_LAYERS`: drop those redundant with routed wire on the same
    layer and shrink protruding ones to their via cut's enclosure.

    Returns ``status`` (``"trimmed"``: at least one pad dropped or shrunk; ``"clean"``:
    ran, nothing to drop; ``"skipped"``: could not run, ``reason`` says why --
    non-ASAP7 PDKs report ``"skipped"`` and leave the layout untouched),
    ``reason``, ``cells_touched`` (distinct via cells edited, counted once
    however many of their layers were), ``pads_trimmed``, ``pads_shrunk``
    (protruding pads cut back to the cut enclosure), ``pads_left`` (pad
    polygons left unchanged) and ``layers``: the same counts per routing layer
    that was checked -- one entry for each of :data:`_PAD_LEF_LAYERS` present
    in both the layer map and the layout, so a layer that was checked and had
    nothing to do is distinguishable from one that was never looked at.
    Never raises for absent input.
    """
    if pdk_variant_family(variant) != _ASAP7_FAMILY:
        return _report("skipped", f"PDK family of '{variant}' is not ASAP7; no-op")
    mapped = [name for name in _PAD_LEF_LAYERS if lef_to_gds.get(name) is not None]
    if not mapped:
        return _report(
            "skipped",
            "no M1/M2/M3 routed-net layer in the KLayout layer map",
        )
    metals = [
        (name, index)
        for name, index in (
            (name, layout.find_layer(*lef_to_gds[name])) for name in mapped
        )
        if index is not None
    ]
    if not metals:
        return _report("clean")

    if not via_indices:
        return _report("clean")
    cut_indices = [
        index
        for index in (
            layout.find_layer(*lef_to_gds[name])
            for name in _CUT_LEF_LAYERS
            if lef_to_gds.get(name) is not None
        )
        if index is not None
    ]
    enclosure = round(_CUT_ENCLOSURE_UM / layout.dbu)
    via_cells = [layout.cell(index) for index in sorted(via_indices)]
    placements = {c.cell_index(): _top_level_placements(top_cell, c) for c in via_cells}
    cuts = {c.cell_index(): _cut_region(kdb, c, cut_indices) for c in via_cells}

    report = _report("clean")
    touched: set[int] = set()
    for name, metal_index in metals:
        counts = _trim_one_layer(
            kdb,
            top_cell=top_cell,
            via_cells=via_cells,
            via_indices=via_indices,
            metal_index=metal_index,
            placements=placements,
            cuts=cuts,
            enclosure=enclosure,
            touched=touched,
        )
        for key in ("pads_trimmed", "pads_shrunk", "pads_left"):
            report[key] += counts[key]
        report["layers"].append(
            {"layer_name": name, "layer": list(lef_to_gds[name]), **counts}
        )
    report["cells_touched"] = len(touched)
    if report["pads_trimmed"] or report["pads_shrunk"]:
        report["status"] = "trimmed"
    return report


def _drcfill_regions(
    kdb: Any, *, variant: str, def_path: str | None, dbu_um: float
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The routed DEF's reconstructed ``SHAPE DRCFILL`` patch regions plus the
    scan's own self-report, or ``(None, None)`` when this pass must not
    attribute any and has no scan to report: no DEF was handed in, or the PDK
    family is not ASAP7 (the scan would be dead work on a pass whose GDS
    outcome is a documented no-op). When the scan ran, the second element is
    its full return -- ``status`` (``"scanned"``, or ``"skipped"`` with
    ``reason`` saying why), ``unresolved``, ``segments`` and the rest -- so
    "measured, zero patches" stays distinguishable from "never measured"
    instead of both reading ``router_fill`` 0 (issue #6100).
    """
    if def_path is None or pdk_variant_family(variant) != _ASAP7_FAMILY:
        return None, None
    scanned = scan_def_drcfill(kdb, def_path=def_path, dbu_um=dbu_um)
    return scanned["regions"] or None, scanned


def _repair_placed_m1(kdb, layout, top, lef_to_gds, report, lef_step, via_indices):
    """Recheck spacing and enclosure proposals after either changes a facing edge.

    Only once both add-only repairs refuse does the retracting pass run
    (issue #9335): a free wire tip facing a landing whose enclosure those
    same tip markers keep blocking is cut back, and the loop then lets the
    enclosure repair extend the landing. Only once that pass too changes
    nothing does the enclosure repair run again refusing only the pairs an
    addition creates (issue #11085), so a tip marker no pass can change no
    longer blocks a legal addition.
    """
    totals = Counter()
    while True:
        counts, refused = {}, []
        options = {
            "report": counts,
            "refused": refused,
            "lef_step": lef_step,
            "via_indices": via_indices,
        }
        pads = repair_m1_landing_pairs(kdb, layout, top, lef_to_gds, **options)
        enclosures, remaining, blocked = repair_m1_v1_enclosures(
            kdb, layout, top, lef_to_gds, via_indices=via_indices
        )
        counts.update(
            m1_landing_pairs_extended=pads, m1_v1_enclosures_repaired=enclosures
        )
        totals.update(counts)
        if any(counts.values()):
            continue
        tips = repair_m1_landing_wire_tips(kdb, layout, top, refused, blocked)
        totals["m1_landing_wire_tips_retracted"] += tips
        if tips:
            continue
        enclosures, remaining, _ = repair_m1_v1_enclosures(
            kdb, layout, top, lef_to_gds, created_only=True, via_indices=via_indices
        )
        totals["m1_v1_enclosures_repaired"] += enclosures
        if not enclosures:
            break
    report.update(totals, m1_v1_enclosures_remaining=remaining)


def trim_via_pads(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    variant: str,
    lef_to_gds: dict[str, tuple[int, int]],
    def_path: str | None = None,
    max_placements: int | None = None,
    via_indices: set[int] | None = None,
    lef_step: int = 1,
) -> dict[str, Any]:
    """:func:`_trim`'s report plus the ``tip_check`` sub-report: what the
    deck's own tip rules say about the merged geometry this pass leaves
    behind (:func:`~klayout_tools.place_and_route_via_tip.check_via_pad_tips`,
    issue #4495), with the routed DEF's ``SHAPE DRCFILL`` patch metal
    attributed separately when ``def_path`` names it (issue #5740).

    The two belong together because neither answers the caller's actual
    question alone. ``"trimmed"`` says pads were edited, not that the deck
    agrees; and the deck's tip rules are exactly what ``route_drc_violation_count``
    cannot report. So the repair runs first, and the flag then measures the
    geometry that is actually written -- which is also why it must run after,
    never before, the trim.

    Above ``max_placements`` (``None``: :data:`_MAX_VIA_PLACEMENTS`) top-level
    via placements the trim and M1 repairs skip; ``tip_check`` still measures.

    ``tip_check`` also carries ``router_fill_scan`` (issue #6100): the DEF
    scan's own ``status``/``reason``/``unresolved`` whenever it was attempted,
    ``None`` when it was not -- no ``def_path`` was handed in, or the PDK
    family is not ASAP7, where ``tip_check`` itself reports ``"skipped"``.
    Without it, ``router_fill_violations: 0`` reads identically for "the
    router wrote no DRCFILL" and "the scan never ran / could not resolve
    every item"; with it, the zero is interpretable, the way
    ``min_area_repair`` keeps a ``"skipped"`` pass distinct from a clean one.
    """
    is_asap7 = pdk_variant_family(variant) == _ASAP7_FAMILY
    cap = _MAX_VIA_PLACEMENTS if max_placements is None else max_placements
    mapped = any(
        (layer := lef_to_gds.get(name)) is not None
        and layout.find_layer(*layer) is not None
        for name in _PAD_LEF_LAYERS
    )
    indices = via_cell_indices(layout, top_cell, via_indices) if is_asap7 else set()
    count = _via_placement_count(top_cell, indices) if mapped else 0
    if count > cap:
        report = _report(
            "skipped",
            f"top-level via placement count {count} exceeds cap {cap}; raise "
            "request.via_pad_max_placements to run the trim and M1 repairs",
        )
    else:
        report = _trim(
            kdb,
            layout=layout,
            top_cell=top_cell,
            variant=variant,
            lef_to_gds=lef_to_gds,
            via_indices=indices,
        )
        if is_asap7:
            _repair_placed_m1(
                kdb, layout, top_cell, lef_to_gds, report, lef_step, indices
            )
    drcfill_regions, drcfill_scan = _drcfill_regions(
        kdb, variant=variant, def_path=def_path, dbu_um=layout.dbu
    )
    report["tip_check"] = check_via_pad_tips(
        kdb,
        layout=layout,
        top_cell=top_cell,
        variant=variant,
        lef_to_gds=lef_to_gds,
        drcfill_regions=drcfill_regions,
        via_indices=indices,
    )
    report["tip_check"]["router_fill_scan"] = (
        None
        if drcfill_scan is None
        else {
            "status": drcfill_scan["status"],
            "reason": drcfill_scan["reason"],
            "unresolved": drcfill_scan["unresolved"],
        }
    )
    return report
