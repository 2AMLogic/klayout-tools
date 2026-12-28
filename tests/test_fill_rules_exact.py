"""Exact clearances and areas of ``klt fill --rules`` beside sloped edges
(issue #11049): what is written is checked by inequalities on the coordinates,
not by KLayout's region operations."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    NO_FILL,
    PRB,
    entry,
    fill_in,
    rules,
    run,
    write,
)
from klayout_tools.fill_rules_exact import covered_areas


def _whole_um(tmp_path, shapes):
    """A layout at a 1 um database unit, so that a sloped edge is crossed far
    from a whole unit: ``shapes`` as ``(layer, vertices)``."""
    layout = kdb.Layout()
    layout.dbu = 1.0
    top = layout.create_cell("TOP")
    for lay, vertices in shapes:
        polygon = kdb.Polygon([kdb.Point(*p) for p in vertices])
        top.shapes(layout.layer(*lay)).insert(polygon)
    src = tmp_path / "in.gds"
    layout.write(str(src))
    return src


def _boxes(path, lay):
    """The fill on ``lay`` as ``(x0, y0, x1, y1)``, not merged."""
    fill, _ = fill_in(path, lay)
    return [(b.left, b.bottom, b.right, b.top) for b in (p.bbox() for p in fill.each())]


def test_a_fallback_tile_is_tested_against_the_outline_as_drawn(tmp_path):
    src = _whole_um(tmp_path, [(FIN, [(0, 0), (16, 0), (0, 26)])])
    path = rules(tmp_path, entry(fill_size_um=[[5, 5], [3, 4]], max_density=0.60))
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 16, 26), window_um=26)

    # The drawing is 13x + 8y < 208: a box is clear of it when its lower left
    # corner is on the other side.
    tiles = _boxes(out, FIN_FILL)
    assert {(t[2] - t[0], t[3] - t[1]) for t in tiles} == {(5, 5), (3, 4)}
    assert all(13 * x0 + 8 * y0 >= 208 for x0, y0, _x1, _y1 in tiles)


def test_the_density_cap_counts_half_square_units(tmp_path):
    """The drawing covers 0.5 of the 100: a 3 x 3 fallback after three 4 x 4
    tiles would make 57.5, past the cap of 57."""
    src = _whole_um(tmp_path, [(FIN, [(9, 9), (10, 9), (10, 10)])])
    path = rules(tmp_path, entry(fill_size_um=[[4, 4], [3, 3]], max_density=0.57))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)

    e = report["layers"][0]
    tiles = _boxes(out, FIN_FILL)
    assert 0.5 + sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in tiles) == 48.5
    assert e["density_before"]["max"] == 0.005
    assert e["density_after"]["max"] == 0.485
    assert e["target_reached"] is True


def test_pattern_density_cap_counts_half_square_units_on_each_level(tmp_path):
    src = _whole_um(tmp_path, [(FIN, [(9, 9), (10, 9), (10, 10)])])
    pattern = {
        "pitch_um": [5, 5],
        "levels": [
            {
                "layer": list(FIN),
                "fill_layer": list(FIN_FILL),
                "spacing_um": 0,
                "max_density": 0.08,
            },
            {"layer": list(GATE), "fill_layer": list(GATE_FILL), "spacing_um": 0},
        ],
        "members": [
            {"fill_layer": list(FIN_FILL), "size_um": [2, 2]},
            {"fill_layer": list(GATE_FILL), "size_um": [2, 2]},
        ],
    }
    path = rules(tmp_path, patterns=[pattern])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)

    # A second pattern tile would cover 8.5 square units on FIN, above the cap of 8.
    assert _boxes(out, FIN_FILL) == _boxes(out, GATE_FILL) == [(0, 0, 2, 2)]
    (placed,) = report["patterns"]
    assert placed["placement_count"] == 1
    fin, gate = placed["levels"]
    assert fin["density_after"]["max"] == 0.045
    assert gate["density_after"]["max"] == 0.04


def test_a_window_side_cuts_a_sloped_shape_exactly(tmp_path):
    """The edge from (10, 0) to (0, 3) crosses the window side x = 5 at
    y = 1.5, leaving 11.25 and 3.75 of the triangle."""
    src = _whole_um(tmp_path, [(FIN, [(0, 0), (10, 0), (0, 3)])])
    path = rules(tmp_path, entry(fill_size_um=[1, 1]))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 5), window_um=5)

    e = report["layers"][0]
    tiles = _boxes(out, FIN_FILL)
    assert all(3 * x0 + 10 * y0 >= 30 for x0, y0, _x1, _y1 in tiles)
    assert (e["density_before"]["min"], e["density_before"]["max"]) == (0.15, 0.45)
    left = sum(1 for x0, *_ in tiles if x0 < 5)
    assert e["density_after"]["min"] == min(11.25 + left, 3.75 + len(tiles) - left) / 25


def test_a_hole_in_a_sloped_shape_is_not_counted():
    outer = kdb.Polygon([kdb.Point(*p) for p in [(0, 0), (10, 0), (10, 9), (0, 10)]])
    outer.insert_hole([kdb.Point(*p) for p in [(2, 2), (6, 2), (6, 6), (2, 6)]])
    windows = [kdb.Box(0, 0, 5, 10), kdb.Box(5, 0, 10, 10)]

    areas = covered_areas(kdb, [outer], [kdb.Polygon(kdb.Box(0, 0, 10, 10))], windows)

    # Under the edge y = 10 - x/10: 48.75 and 46.25, less the hole's 12 and 4.
    assert areas == [36.75, 42.25]


def test_a_sloped_boundary_holds_every_tile(tmp_path):
    """The boundary is 13x + 8y <= 208, drawn on prBoundary."""
    src = _whole_um(tmp_path, [(PRB, [(0, 0), (16, 0), (0, 26)])])
    path = rules(tmp_path, entry(fill_size_um=[[5, 5], [3, 4]]))
    out = tmp_path / "out.gds"

    run(src, path, out, boundary="prBoundary", extent_um=None, window_um=26)

    tiles = _boxes(out, FIN_FILL)
    assert tiles
    assert all(13 * x1 + 8 * y1 <= 208 for _x0, _y0, x1, y1 in tiles)


@pytest.mark.parametrize(
    "layer, overrides",
    [
        (FIN, {"spacing_um": 2}),
        (GATE, {"spacing_to": {"20/0": 2}}),
        (NO_FILL, {"exclude_layers": [{"layer": list(NO_FILL), "spacing_um": 2}]}),
    ],
)
def test_each_distance_is_kept_from_a_sloped_edge_as_drawn(tmp_path, layer, overrides):
    """A tile's lower left corner is its nearest point to the edge
    13x + 8y = 208: it is 2 um or more away where 13x + 8y - 208 >= 2 * |(13, 8)|."""
    src = _whole_um(tmp_path, [(layer, [(0, 0), (16, 0), (0, 26)])])
    path = rules(tmp_path, entry(fill_size_um=[[5, 5], [3, 4]], **overrides))
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 30, 30), window_um=30)

    tiles = _boxes(out, FIN_FILL)
    assert tiles
    for x0, y0, _x1, _y1 in tiles:
        # Clear of the triangle's three sides' half-planes by the distance.
        past_slope = 13 * x0 + 8 * y0 - 208
        assert (
            (past_slope > 0 and past_slope**2 >= 4 * (13**2 + 8**2))
            or x0 >= 18
            or y0 >= 28
        )


def test_the_density_cap_counts_a_union_from_the_contours_as_drawn(tmp_path):
    """The triangle's long side leaves the rectangle at y = 8.2: the drawing
    covers 6 + 1.8 of the 100, so a 1 x 1 fallback after fourteen 2 x 2 tiles
    would make 64.8, past the cap of 64.5."""
    src = _whole_um(
        tmp_path,
        [(FIN, [(5, 7), (10, 7), (5, 9)]), (FIN, [(5, 7), (7, 7), (7, 10), (5, 10)])],
    )
    path = rules(tmp_path, entry(fill_size_um=[[2, 2], [1, 1]], max_density=0.645))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)

    e = report["layers"][0]
    tiles = _boxes(out, FIN_FILL)
    assert [(x1 - x0, y1 - y0) for x0, y0, x1, y1 in tiles] == [(2, 2)] * 14
    assert e["density_before"]["max"] == 0.078
    assert e["density_after"]["max"] == 0.638


def test_a_sloped_boundary_holds_every_tile_beside_an_exclusion_box(tmp_path):
    """The boundary is 3x + 10y <= 30. The exclusion box's right side crosses
    it at y = 1.8, where the 2 x 1 tile fits and the 1 x 1 one at (6, 0) does
    not: its upper right corner gives 31."""
    src = _whole_um(tmp_path, [(PRB, [(0, 0), (10, 0), (0, 3)])])
    path = rules(tmp_path, entry(fill_size_um=[[2, 1], [1, 1]]))
    out = tmp_path / "out.gds"

    run(
        src,
        path,
        out,
        boundary="prBoundary",
        extent_um=None,
        exclude_um=[(0, 0, 4, 3)],
        window_um=10,
    )

    assert _boxes(out, FIN_FILL) == [(4, 0, 6, 1)]


@pytest.mark.parametrize(
    "layer, overrides",
    [
        (FIN, {"spacing_um": 1.45}),
        (GATE, {"spacing_to": {"20/0": 1.45}}),
        (NO_FILL, {"exclude_layers": [{"layer": list(NO_FILL), "spacing_um": 1.45}]}),
    ],
)
@pytest.mark.parametrize(
    "shape",
    [[(0, 0), (8, 0), (0, 8)], [(0, 0), (8, 0), (8, 8), (0, 8)]],
    ids=["sloped", "rectilinear"],
)
def test_a_fractional_distance_is_kept_in_full(tmp_path, layer, overrides, shape):
    """1.45 database units: more than the sqrt(2) from (5, 5) to the sloped
    side, and more than the 1 it would round to beside the square's."""
    src = _whole_um(tmp_path, [(layer, shape)])
    path = rules(tmp_path, entry(fill_size_um=[[3, 3], [1, 1]], **overrides))
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 12, 12), window_um=12)

    tiles = _boxes(out, FIN_FILL)
    assert tiles
    for x0, y0, _x1, _y1 in tiles:
        if len(shape) == 3:
            assert (x0 + y0 > 8 and (x0 + y0 - 8) ** 2 >= 2 * 1.45**2) or (
                x0 >= 10 or y0 >= 10
            )
        else:
            assert max(x0 - 8, 0) ** 2 + max(y0 - 8, 0) ** 2 >= 1.45**2


def _distance_rule(layer, distance, **options):
    if layer == NO_FILL:
        return entry(
            exclude_layers=[{"layer": list(layer), "spacing_um": distance}], **options
        )
    if layer == GATE:
        return entry(spacing_to={"20/0": distance}, **options)
    return entry(spacing_um=distance, **options)


@pytest.mark.parametrize("layer", [FIN, FIN_FILL, NO_FILL, GATE])
def test_spacing_at_coordinate_limits_matches_the_translated_fill(tmp_path, layer):
    """Moving the blocker next to the GDS limit must preserve every output tile."""
    rule = _distance_rule(layer, 0.00145, fill_size_um=[[0.004, 0.004], [0.001, 0.001]])
    path = rules(tmp_path, rule)
    highest = 2**31 - 1
    lowest = -(2**31)

    def placed_at(x, y):
        blocker = (x + 8, y, x + 11, y + 6)
        src = write(tmp_path / "in.gds", [(layer, tuple(v * DBU for v in blocker))])
        out = tmp_path / "out.gds"
        extent = tuple(v * DBU for v in (x, y, x + 11, y + 6))

        report = run(src, path, out, extent_um=extent, window_um=0.020)

        tiles = _boxes(out, FIN_FILL)
        if layer == FIN_FILL:
            tiles.remove(blocker)
        expected_area = 54 if layer in (FIN, FIN_FILL) else 36
        assert report["layers"][0]["density_after"]["max"] == round(
            expected_area / 66, 6
        )
        return sorted((x0 - x, y0 - y, x1 - x, y1 - y) for x0, y0, x1, y1 in tiles)

    reference = placed_at(0, 0)
    assert all(x1 <= 6 for _, _, x1, _ in reference)
    assert sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in reference) == 36
    for x, y in [
        (highest - 12, 0),
        (highest - 11, 0),
        (0, highest - 6),
        (0, lowest),
        (lowest, 0),
    ]:
        assert placed_at(x, y) == reference


@pytest.mark.parametrize("layer", [FIN, FIN_FILL, NO_FILL, GATE])
@pytest.mark.parametrize(
    ("corner", "distance", "fits"),
    [
        ((3, 5), 1.1, True),
        ((3, 5), 1.28, False),
        ((2, 7), 1.55, True),
        ((2, 7), 1.63, False),
    ],
)
def test_single_tile_at_a_fractional_sloped_clearance(
    tmp_path, layer, corner, distance, fits
):
    """The corners are 11 / sqrt(74) and 14 / sqrt(74) units from the hypotenuse."""
    triangle = [(0, 0), (5, 0), (0, 7)]
    src = _whole_um(tmp_path, [(layer, triangle)])
    rule = _distance_rule(
        layer, distance, fill_size_um=[1, 1], grid_um=[1, 1], min_density=1
    )
    out = tmp_path / "out.gds"

    x, y = corner
    extent = (x, y, x + 1, y + 1)
    report = run(src, rules(tmp_path, rule), out, extent_um=extent, window_um=1)

    # The existing triangle, if on FIN_FILL, is the only non-box in the file.
    layout = kdb.Layout()
    layout.read(str(out))
    shapes = layout.top_cell().shapes(layout.layer(*FIN_FILL))
    assert [s.box for s in shapes.each() if s.is_box()] == (
        [kdb.Box(*extent)] if fits else []
    )
    assert report["layers"][0]["target_reached"] is fits


def test_fractional_spacing_preserves_the_ungridded_lattice(tmp_path):
    """Nearest-unit spacing anchors this 3-wide lattice at x=3. The first
    tile falls short of 1.1, and the next tile clears it."""
    src = _whole_um(tmp_path, [(FIN, [(0, 0), (2, 0), (2, 1), (0, 1)])])
    path = rules(tmp_path, entry(fill_size_um=[3, 1], spacing_um=1.1))
    out = tmp_path / "out.gds"
    run(src, path, out, extent_um=(0, 0, 10, 1), window_um=10)

    assert _boxes(out, FIN_FILL) == [(6, 0, 9, 1)]


def test_a_rectilinear_keepout_leaves_its_concave_corner_open(tmp_path):
    """Inflating this L by 1.1 leaves precisely the 3 x 3 corner beyond (4, 4)."""
    src = _whole_um(tmp_path, [(FIN, [(0, 0), (7, 0), (7, 2), (2, 2), (2, 7), (0, 7)])])
    out = tmp_path / "out.gds"
    run(src, rules(tmp_path, entry(spacing_um=1.1)), out, extent_um=(0, 0, 7, 7))

    assert sorted(_boxes(out, FIN_FILL)) == [
        (x, y, x + 1, y + 1) for x in range(4, 7) for y in range(4, 7)
    ]


def test_sloped_keepout_and_lattice_translate_together(tmp_path):
    rule = entry(spacing_um=1.55, fill_size_um=[[3, 2], [1, 1]])
    path = rules(tmp_path, rule)
    out = tmp_path / "out.gds"

    def placed_at(x):
        # One sloping blocker spans the left edge and fixes the ungridded lattice.
        shape = [(x, 0), (x + 5, 0), (x + 2, 8), (x, 8)]
        src = _whole_um(tmp_path, [(FIN, shape)])
        run(src, path, out, extent_um=(x, 0, x + 12, 8), window_um=12)
        return sorted(
            (x0 - x, y0, x1 - x, y1) for x0, y0, x1, y1 in _boxes(out, FIN_FILL)
        )

    expected = placed_at(0)
    assert expected
    assert placed_at(-(2**31)) == expected
    assert placed_at(2**31 - 13) == expected


def test_sized_slope_is_subtracted_before_clipping_to_the_extent(tmp_path):
    """The only tile lies exactly two units to the right of the triangle's tip.
    Clipping the sized blocker first rounds part of it into the tile."""
    src = _whole_um(tmp_path, [(FIN, [(0, 0), (3, 9), (12, 10)])])
    out = tmp_path / "out.gds"
    path = rules(tmp_path, entry(fill_size_um=[3, 2], spacing_um=2))
    run(src, path, out, extent_um=(14, 8, 17, 10))
    assert _boxes(out, FIN_FILL) == [(14, 8, 17, 10)]
