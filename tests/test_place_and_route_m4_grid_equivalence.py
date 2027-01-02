"""The indexed ASAP7 M4 grid repair answers what the whole-layer one did
(issue #11644): the pass as it was before is kept here as the oracle for its
report and drawn geometry, and the edge-sweep strip decomposition is pinned
to the Region booleans it replaced. The CPU-time and lookup tests are in
``test_place_and_route_m4_grid_scaling.py``.
"""

from __future__ import annotations

import random

import klayout.db as kdb

from klayout_tools.place_and_route_m4_grid import (
    _REACH_NM,
    _candidate_bands,
    _contacts,
    _report,
    repair_m4_grid,
)
from klayout_tools.place_and_route_m4_grid_rules import (
    _ACROSS_SPACE_NM,
    _ALONG_SPACE_NM,
    _GRID_NM,
    _MAX_WIDTH_NM,
    _family_violations,
    _is_target,
    _region_sections,
    _sections,
)
from klayout_tools.place_and_route_v3_landing import (
    check_v3_landings,
    v3_landing_report,
)
from test_place_and_route_m4_grid import LEF_TO_GDS, M4, V3, _Builder, _nm

V4 = (45, 0)
PIN = (40, 251)
LEF_TO_GDS_WITH_V4 = {**LEF_TO_GDS, "V4": V4}


def _reference_repair(kdb, *, layout, top_cell, variant, lef_to_gds) -> dict:
    """The pass as it was before issue #11644, kept as the oracle: every
    question a candidate asks is put to the whole layer -- ``m4 - poly``,
    ``m4.interacting(context).merged()``, ``cuts.interacting(patch)``,
    ``labels.interacting(patch)`` -- and every patch is merged back into
    the whole region."""
    m4_index = layout.find_layer(*lef_to_gds["M4"])
    m4 = kdb.Region(top_cell.begin_shapes_rec(m4_index)).merged()
    cuts, labels = _contacts(kdb, layout, top_cell, lef_to_gds)
    grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
    report = _report("clean")
    for poly in sorted(m4.each(), key=lambda polygon: polygon.bbox()):
        if not _is_target(kdb, poly, grid, 2 * grid, wmax):
            continue
        report["targets"] += 1
        patch = _reference_polygon(
            kdb,
            top_cell=top_cell,
            m4_index=m4_index,
            m4=m4,
            poly=poly,
            cuts=cuts,
            labels=labels,
            dbu_um=layout.dbu,
        )
        if patch is None:
            report["left"] += 1
            continue
        m4 = (m4 + patch).merged()
        report["repaired"] += 1
        report["patches"] += patch.count()
    if report["left"]:
        report["status"] = "violations"
    elif report["patches"]:
        report["status"] = "repaired"
    return report


def _reference_polygon(
    kdb, *, top_cell, m4_index, m4, poly, cuts, labels, dbu_um
) -> kdb.Region | None:
    grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
    along, across = _nm(_ALONG_SPACE_NM), _nm(_ACROSS_SPACE_NM)
    poly_region = kdb.Region(poly)
    others = m4 - poly_region
    for bottom, top in _candidate_bands(poly.bbox(), grid, 2 * grid, wmax):
        band_box = kdb.Box(poly.bbox().left, bottom, poly.bbox().right, top)
        patch = kdb.Region(band_box) - poly_region
        if patch.is_empty():
            continue
        zone = kdb.Region(band_box.enlarged(along, across)) - poly_region
        if not (zone & others).is_empty():
            continue
        if (
            any(
                not layer.interacting(patch).not_overlapping(poly_region).is_empty()
                for layer in cuts
            )
            or not labels.interacting(patch).not_interacting(poly_region).is_empty()
        ):
            continue
        reach = _nm(_REACH_NM)
        context = kdb.Region(band_box.enlarged(reach, reach))
        local = m4.interacting(context).merged()
        v3_local = cuts[0].interacting(context)
        before = _family_violations(kdb, local, v3_local, dbu_um)
        after = _family_violations(kdb, (local + patch).merged(), v3_local, dbu_um)
        if after - before:
            continue
        for piece in patch.each():
            top_cell.shapes(m4_index).insert(piece)
        return patch
    return None


def _mixed_fixture() -> tuple[kdb.Layout, kdb.Cell]:
    """Repaired and left targets, a non-box target, and a target whose
    decision depends on an earlier patch, far enough apart not to see each
    other: a target no candidate repairs safely is left; one carrying its
    own V3 is left; one whose every band covers a foreign pin label is
    left; the column/pad merge is repaired as one rectangle; a V4 the
    first band would reach sends a target to its second band; and in the
    pair at the right, the lower stub's drawn patch is what pushes the
    upper one to its second band."""
    b = _Builder()
    b.box(M4, 0, 53988, 300, 54012)
    # Left: a foreign wire 20 nm from the lower stub's end.
    b.box(M4, 0, 53868, 300, 53892)
    b.box(M4, 320, 53856, 500, 53880)
    # Repaired, non-box.
    b.box(M4, 2000, 0, 2900, 84)
    b.box(M4, 2000, 84, 2088, 96)
    # Repaired with its second band: a V4 the first would reach.
    b.box(M4, 10000, 108, 10300, 132)
    b.box(V4, 10200, 68, 10212, 92)
    b.box(V4, 10100, 108, 10112, 132)
    # Left: its own V3.
    b.box(M4, 15000, 100000, 15300, 100024)
    b.box(V3, 15100, 100000, 15118, 100024)
    # Left: a foreign label in the notch every band fills.
    b.box(M4, 20000, 0, 20900, 84)
    b.box(M4, 20000, 84, 20888, 96)
    b.top.shapes(b.layout.layer(*PIN)).insert(kdb.Text("OTHER", _nm(20894), _nm(90)))
    # The pair: the lower stub's first band meets the wire below it, so it
    # takes its second (53880-53952); that patch then fills the upper
    # stub's first zone (from 53928), which its own polygon (to 53916)
    # does not reach, so the upper stub takes its second band too.
    b.box(M4, 25000, 53892, 25300, 53916)
    b.box(M4, 25320, 53784, 25500, 53856)
    b.box(M4, 25000, 53988, 25300, 54012)
    return b.layout, b.top


def test_repaired_geometry_and_report_are_what_the_whole_layer_implementation_drew():
    """The acceptance oracle of issue #11644: on a fixture with repaired
    and left targets, a non-box target and a target whose decision depends
    on an earlier patch, the indexed pass draws the geometry and reports
    the counts the whole-layer implementation did (recorded from it)."""
    layout, top = _mixed_fixture()
    report = repair_m4_grid(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7A",
        lef_to_gds=LEF_TO_GDS_WITH_V4,
    )
    assert report == {
        "status": "violations",
        "reason": None,
        "patches": 10,
        "targets": 8,
        "repaired": 5,
        "left": 3,
        "left_by_class": {
            "v3_v4_stack": 0,
            "v3_only": 1,
            "neighbour_spacing": 1,
            "other": 1,
        },
        # The one V3 of the fixture has its edges on its wire's, and that
        # wire is left as drawn (issue #12601).
        "v3_landing_check": v3_landing_report("clean"),
    }
    region = kdb.Region(top.begin_shapes_rec(layout.layer(*M4))).merged()
    drawn = sorted(
        ((p.bbox().left, p.bbox().bottom, p.bbox().right, p.bbox().top), p.is_box())
        for p in region.each()
    )
    assert drawn == [
        # The blocked stub, as drawn, and the stub on the 72 nm band
        # 53952-54024.
        ((_nm(0), _nm(53868), _nm(300), _nm(53892)), True),
        ((_nm(0), _nm(53952), _nm(300), _nm(54024)), True),
        # The blocked stub's foreign wire, as drawn.
        ((_nm(320), _nm(53856), _nm(500), _nm(53880)), True),
        # The column + pad merge: the 120 nm band -24..96.
        ((_nm(2000), _nm(-24), _nm(2900), _nm(96)), True),
        # The V4 target on its second band, 96-168.
        ((_nm(10000), _nm(96), _nm(10300), _nm(168)), True),
        # The V3-carrying stub, as drawn.
        ((_nm(15000), _nm(100000), _nm(15300), _nm(100024)), True),
        # The labelled column: its notch and bend are left as drawn.
        ((_nm(20000), _nm(0), _nm(20900), _nm(96)), False),
        # The pair: the lower stub on its second band (53880-53952), the
        # upper one on its second band (53976-54048), the wire below them
        # as drawn.
        ((_nm(25000), _nm(53880), _nm(25300), _nm(53952)), True),
        ((_nm(25000), _nm(53976), _nm(25300), _nm(54048)), True),
        ((_nm(25320), _nm(53784), _nm(25500), _nm(53856)), True),
    ]


def _random_spec(rng: random.Random, boxes: int, span: int) -> list[tuple]:
    """Shapes on a 12 nm lattice (the half grid, so every other line is
    off-grid): M4 boxes of the widths the families flag and clean ones,
    overlapping so targets merge into non-box polygons, V3/V4 cuts and
    pin labels among them."""
    spec = []
    for _ in range(boxes):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        width = rng.choice((24, 36, 48, 72, 84, 96, 120, 168))
        height = rng.choice((24, 36, 48, 72, 84, 96, 120))
        spec.append((M4, (x, y, x + width, y + height)))
    for _ in range(boxes):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        spec.append((rng.choice((V3, V4)), (x, y, x + 18, y + 24)))
    for i in range(boxes // 2):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        spec.append((PIN, kdb.Text(f"P{i}", _nm(x), _nm(y))))
    return spec


def _build(spec: list[tuple]) -> tuple[kdb.Layout, kdb.Cell]:
    b = _Builder()
    for layer, shape in spec:
        if isinstance(shape, kdb.Text):
            b.top.shapes(b.layout.layer(*layer)).insert(shape)
        else:
            b.box(layer, *shape)
    return b.layout, b.top


def _geometry(layout, top) -> kdb.Region:
    return kdb.Region(top.begin_shapes_rec(layout.layer(*M4))).merged()


def test_indexed_pass_matches_the_whole_layer_implementation_on_random_layouts():
    """Seeded random layouts: the report and the drawn M4 are the whole-layer
    implementation's, whatever mix of repaired, left, non-box and
    patch-dependent targets the seed makes."""
    # Sparse seeds (16 boxes over 60 lattice steps) repair most targets;
    # crowded ones (10 over 30) leave most, with cuts and labels in the way.
    totals = {"repaired": 0, "left": 0}
    landing_cuts = 0
    for seed in range(16):
        density = (16, 60) if seed % 2 == 0 else (10, 30)
        spec = _random_spec(
            random.Random(11644 + seed), boxes=density[0], span=density[1]
        )
        results = []
        for repair in (repair_m4_grid, _reference_repair):
            layout, top = _build(spec)
            report = repair(
                kdb,
                layout=layout,
                top_cell=top,
                variant="asap7A",
                lef_to_gds=LEF_TO_GDS_WITH_V4,
            )
            # The oracle predates the V3 landing check (issue #12601):
            # the check is measured on whatever M4 each pass left, which
            # the geometry comparison below shows is the same.
            landings = check_v3_landings(
                kdb, layout=layout, top_cell=top, lef_to_gds=LEF_TO_GDS_WITH_V4
            )
            results.append(
                (report | {"v3_landing_check": landings}, _geometry(layout, top))
            )
            if repair is repair_m4_grid:
                assert report["v3_landing_check"] == landings, seed
                landing_cuts += landings["cuts"]
        # The oracle predates the breakdown (issue #12571) and leaves it at
        # zero: every count it does keep is the same, and the indexed
        # pass's classes add up to what it left.
        classes = results[0][0]["left_by_class"]
        assert sum(classes.values()) == results[0][0]["left"], seed
        assert results[0][0] | {"left_by_class": None} == results[1][0] | {
            "left_by_class": None
        }, seed
        assert (results[0][1] ^ results[1][1]).is_empty(), seed
        for key in totals:
            totals[key] += results[0][0][key]
    # The seeds exercise both outcomes; a run that repaired or left nothing
    # would compare nothing.
    assert min(totals.values()) > 0, totals
    # ... and leave V3 cuts over M4 for the landing check to count.
    assert landing_cuts > 0


def _random_polygons(rng: random.Random, shapes: int) -> kdb.Region:
    """Rectilinear polygons with notches and holes: boxes unioned on a
    lattice, then boxes removed."""
    region = kdb.Region()
    for _ in range(shapes):
        x, y = rng.randrange(-12, 12) * 4, rng.randrange(-12, 12) * 4
        box = (x, y, x + rng.randrange(1, 6) * 4, y + rng.randrange(1, 6) * 4)
        region |= kdb.Region(kdb.Box(*box))
    for _ in range(shapes // 2):
        x, y = rng.randrange(-12, 12) * 4, rng.randrange(-12, 12) * 4
        box = (x, y, x + rng.randrange(1, 4) * 4, y + rng.randrange(1, 4) * 4)
        region -= kdb.Region(kdb.Box(*box))
    return region


def test_strip_decomposition_by_edge_sweep_is_the_region_booleans_one():
    """Issue #11644: ``_sections`` cuts a rectilinear polygon by sweeping
    its horizontal edges once instead of a Region boolean per strip; on
    seeded polygons with notches and holes, with the holes kept and with
    them resolved into the contour, the pieces are the booleans' pieces
    (so ``_is_target`` classifies the same). A slanted polygon keeps the
    booleans."""
    rng = random.Random(11644)
    non_box = 0
    for _ in range(60):
        for poly in _random_polygons(rng, rng.randrange(2, 14)).each():
            expected = sorted(_region_sections(kdb, poly))
            assert sorted(_sections(kdb, poly)) == expected
            non_box += not poly.is_box()
            resolved = kdb.Polygon(poly)
            resolved.resolve_holes()
            assert sorted(_sections(kdb, resolved)) == expected
            grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
            assert _is_target(kdb, resolved, grid, 2 * grid, wmax) == _is_target(
                kdb, poly, grid, 2 * grid, wmax
            )
    assert non_box > 50
    slanted = kdb.Polygon(
        [kdb.Point(0, 0), kdb.Point(_nm(400), _nm(400)), kdb.Point(_nm(400), 0)]
    )
    assert _sections(kdb, slanted) == _region_sections(kdb, slanted)
