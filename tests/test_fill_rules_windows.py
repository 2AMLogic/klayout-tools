"""Stepped density windows and exemptions for file-based fill rules."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    FIN_FILL2,
    MARK,
    NO_FILL,
    corners,
    density,
    entry,
    fill_in,
    miss,
    region,
    rules,
    run,
    split_entry,
    stepped,
    write,
)
from klayout_tools import fill_windows


def test_the_minimum_and_the_maximum_have_their_own_windows(tmp_path):
    """Over one 10 um window 25 tiles reach 25 %, so filling stops there,
    although each 5 um window would still take two more below 30 %."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.25, min_window_um=10, max_density=0.3, max_window_um=5),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["fill_shape_count"] == fill.count() == 25
    for x in (0, 5):
        for y in (0, 5):
            assert density(fill, x, y, x + 5, y + 5) <= 0.3
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["density_after"] == {"min": 0.25, "max": 0.25, "mean": 0.25}


def test_a_miss_names_the_limit_and_its_window(tmp_path):
    """Each 5 um window takes 15 tiles below the 0.6 maximum; a keep-out
    leaves the 10 um window at 0.45, below its 0.5. Only the minimum's
    window, the 10 um one, is a miss."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.5,
            min_window_um=10,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    assert e["fill_shape_count"] == 3 * 15
    assert e["misses"] == [miss((0, 0, 10, 10), "min", 0.45, 10)]
    assert e["target_reached"] is False


def test_added_fill_never_exceeds_a_stepped_maximum(tmp_path):
    """4 um tiles over 5 um windows stepped by 2 um, so a tile lies in up to
    four windows on an axis; every window of the output is measured. A tile
    that only a shifted window refuses is left out, where the unstepped
    windows would take it."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(fill_size_um=4, max_density=0.7, max_window_um=5))
    out = tmp_path / "out.gds"

    [plain] = run(src, path, out, extent_um=(0, 0, 12, 12), window_um=12)["layers"]
    path = rules(
        tmp_path,
        entry(fill_size_um=4, max_density=0.7, max_window_um=5, max_step_um=2),
    )
    out = tmp_path / "stepped.gds"

    e = run(src, path, out, extent_um=(0, 0, 12, 12), window_um=12)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    windows = stepped(0, 0, 12, 12, 5, 2)
    assert len(windows) == 6 * 6
    assert max(density(fill, *w) for w in windows) <= 0.7
    assert 0 < e["fill_shape_count"] < plain["fill_shape_count"]
    assert (e["misses"], e["target_reached"]) == ([], True)


@pytest.mark.parametrize(
    ("make_rule", "destinations"),
    [(entry, (FIN_FILL,)), (split_entry, (FIN_FILL, FIN_FILL2))],
    ids=["single", "split"],
)
def test_a_stepped_maximum_refuses_a_tile_that_only_a_shifted_window_sees(
    tmp_path, make_rule, destinations
):
    """1 um tiles, 4 um windows stepped by 2 um over a 6 um extent. The
    first eight tiles fill window (0, 0) to its cap; the ninth would pass
    it, although window (2, 0), which it also lies in, has room. Only rows
    0, 1 and 4 get tiles."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, make_rule(max_density=0.5, max_window_um=4, max_step_um=2))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 6, 6), window_um=6)["layers"][0]

    fill = kdb.Region()
    for lay in destinations:
        fill += fill_in(out, lay)[0]
        boxes = corners(out, lay)
        assert len(boxes) == e["fill_counts"][f"{lay[0]}/{lay[1]}"]
        assert sorted({c[1] for c in boxes}) == [0, 1, 4]
        assert all(c[2] - c[0] == c[3] - c[1] == 1 for c in boxes)
    assert e["fill_shape_count"] == 18
    assert max(density(fill, *w) for w in stepped(0, 0, 6, 6, 4, 2)) == 0.5
    assert (fill & region(0, 2, 6, 4)).is_empty()
    assert (fill & region(0, 5, 6, 6)).is_empty()
    assert e["misses"] == []


def test_stepped_windows_start_at_the_boundary_corner_and_are_clipped(tmp_path):
    """Over 5..11 the windows of 4 um start at 5, 7 and 9; the last is
    clipped to 2 um, and a 1 um shape fills a quarter of it."""
    src = write(tmp_path / "in.gds", [(FIN, (10, 10, 11, 11))])
    path = rules(tmp_path, entry(max_density=0.2, max_window_um=4, max_step_um=2))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(5, 5, 11, 11), window_um=6)["layers"][0]

    assert e["misses"] == [miss((9, 9, 11, 11), "max", 0.25, 4, 2)]
    assert e["target_reached"] is False


@pytest.mark.parametrize(
    ("window_dbu", "step_dbu"), [(3000, 3000), (3000, 700), (2500, 1000)]
)
def test_a_tiles_area_in_each_window_is_its_clipped_area(window_dbu, step_dbu):
    """The window lattice and the tile-to-windows arithmetic, against the
    booleans they stand in for."""
    left, bottom, right, top = 1000, 2000, 10_000, 9000
    bounds = kdb.Region(kdb.Box(left, bottom, right, top))
    tiling = fill_windows.Tiling(kdb, bounds, window_dbu, step_dbu)

    expected = [
        (x, y, min(x + window_dbu, right), min(y + window_dbu, top))
        for y in range(bottom, top, step_dbu)
        for x in range(left, right, step_dbu)
    ]
    assert [(w.left, w.bottom, w.right, w.top) for w in tiling.windows] == expected
    assert tiling.covered(bounds) == [
        2 * w.width() * w.height() for w in tiling.windows
    ]
    for x, y in ((1000, 2000), (1999, 2001), (4000, 4000), (8700, 4600), (7000, 2000)):
        tile = kdb.Box(x, y, x + 1234, y + 4321)
        exact = {
            index: _area2(kdb.Region(tile) & kdb.Region(window_) & bounds)
            for index, window_ in enumerate(tiling.windows)
        }
        assert dict(tiling.overlapped(tile)) == {i: a for i, a in exact.items() if a}
        assert tiling.covered(kdb.Region(tile)) == list(exact.values())


def test_windows_in_a_hole_of_the_boundary_hold_nothing_and_empty_rows_are_skipped():
    """A boundary with a hole: the windows inside it have no area, so a tile
    there lies in no window. Two squares far apart leave the rows between
    them empty, which costs no boolean against the windows."""
    bounds = kdb.Region(kdb.Box(0, 0, 20_000, 20_000)) - kdb.Region(
        kdb.Box(5000, 5000, 15_000, 15_000)
    )
    tiling = fill_windows.Tiling(kdb, bounds, 4000, 2000)
    assert not bounds.is_box()
    assert len(tiling.windows) == 10 * 10
    assert tiling.areas == [_area2(kdb.Region(w) & bounds) for w in tiling.windows]
    assert tiling.areas.count(0) > 0

    in_hole = kdb.Box(9000, 9000, 11_000, 11_000)
    assert tiling.overlapped(in_hole) == []
    assert tiling.covered(kdb.Region(in_hole)) == [0] * 100

    apart = kdb.Region(kdb.Box(2000, 2000, 4000, 4000)) + kdb.Region(
        kdb.Box(18_000, 18_000, 20_000, 20_000)
    )
    apart.merge()
    exact = [_area2(apart & kdb.Region(w) & bounds) for w in tiling.windows]
    assert sum(exact) == 2 * 2 * 4 * 2000 * 2000 and 0 < exact.count(0) < 100
    assert tiling.covered(apart) == exact


@pytest.mark.parametrize(
    ("marker", "exempt"),
    [
        ((6, 6, 7, 7), True),
        ((10, 6, 12, 7), True),
        ((10, 10, 12, 12), True),
        ((11, 6, 12, 7), False),
    ],
    ids=["inside", "edge", "corner", "clear"],
)
def test_a_window_touching_an_exempt_layer_is_held_to_no_limit(
    tmp_path, marker, exempt
):
    """The drawn square already fills window (5, 5) past the maximum. Where
    the marker touches that window it is neither a miss nor refused fill."""
    src = write(tmp_path / "in.gds", [(FIN, (5, 5, 8, 8)), (MARK, marker)])
    path = rules(tmp_path, entry(max_density=0.3, exempt_layers=[list(MARK)]))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["exempt_layers"] == ["91/0"]
    assert density(fill, 5, 5, 10, 10) == (16 / 25 if exempt else 0.0)
    assert e["fill_shape_count"] == (21 + 16 if exempt else 21)
    assert e["misses"] == ([] if exempt else [miss((5, 5, 10, 10), "max", 0.36, 5)])
    assert e["target_reached"] is exempt


def test_an_exempt_window_is_not_filled_for_a_minimum_but_counts_in_the_densities(
    tmp_path,
):
    src = write(tmp_path / "in.gds", [(MARK, (6, 6, 7, 7))])
    path = rules(tmp_path, entry(min_density=0.5, exempt_layers=[list(MARK)]))
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    assert (fill & region(5, 5, 10, 10)).is_empty()
    assert e["fill_shape_count"] == 3 * 13
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert e["density_after"] == {"min": 0.0, "max": 0.52, "mean": 0.39}


def test_only_the_touching_windows_of_a_stepped_maximum_are_exempt(tmp_path):
    src = write(tmp_path / "in.gds", [(MARK, (0, 0, 1, 1))])
    path = rules(
        tmp_path,
        entry(
            max_density=0.3, max_window_um=5, max_step_um=2, exempt_layers=[list(MARK)]
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    fill, _ = fill_in(out, FIN_FILL)
    held = [w for w in stepped(0, 0, 10, 10, 5, 2) if w[:2] != (0, 0)]
    assert held
    assert max(density(fill, *w) for w in held) == pytest.approx(0.3)
    assert e["misses"] == []


def test_an_exclusion_covering_everything_leaves_no_tile_to_check(tmp_path):
    """With nothing free there is no candidate: every minimum window is a
    miss, the maximum is never passed, and the output is still written."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.5, min_window_um=5, min_step_um=2, max_density=0.6),
    )
    out = tmp_path / "out.gds"

    e = run(
        src,
        path,
        out,
        extent_um=(0, 0, 10, 10),
        exclude_um=[(0, 0, 10, 10)],
        window_um=5,
    )["layers"][0]

    assert e["fill_shape_count"] == 0
    assert fill_in(out, FIN_FILL)[0].is_empty()
    assert [m["missed"] for m in e["misses"]] == ["min"] * 5 * 5
    assert e["target_reached"] is False


def test_a_minimum_and_a_maximum_with_different_windows_list_their_own(tmp_path):
    """Over 10 um the layer stops at 0.55, below its 0.6; the 5 um window
    the drawn square fills is past its 0.6. Each miss names its own window."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 5, 5)), (FIN, (5, 5, 10, 10))])
    path = rules(
        tmp_path,
        entry(
            exclude_layers=[list(NO_FILL)],
            min_density=0.6,
            min_window_um=10,
            max_density=0.6,
            max_window_um=5,
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10)["layers"][0]

    assert e["fill_shape_count"] == 2 * 15
    assert e["misses"] == [
        miss((0, 0, 10, 10), "min", 0.55, 10),
        miss((5, 5, 10, 10), "max", 1.0, 5),
    ]
    assert e["target_reached"] is False


def _triangles(path, *shapes):
    """Write (layer, triangle vertices) pairs in database units."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    for lay, points in shapes:
        polygon = kdb.Polygon([kdb.Point(*point) for point in points])
        top.shapes(layout.layer(*lay)).insert(polygon)
    layout.write(str(path))
    return path


def _area2(region):
    """Twice ``region``'s area: an integer, half dbu^2 included."""
    return sum(polygon.area2() for polygon in region.each_merged())


#: Units per database unit fine enough that a merge in them snaps nothing that
#: shows in a density: an "as drawn" oracle that shares no code with ``klt``.
_FINE = 10_000_000


def _fine(region):
    """``region``'s polygons as they are, in the finer units."""
    out = kdb.Region()
    for polygon in region.each():
        out.insert(polygon.transformed(kdb.ICplxTrans(float(_FINE))))
    return out


def _written_densities(path, size, step):
    """By ``(left, bottom)``, the coverage of drawing plus fill in every
    window of a 30 x 30 dbu output, one intersection per window."""
    layout = kdb.Layout()
    layout.read(str(path))
    level = kdb.Region()
    for lay in (FIN, FIN_FILL):
        if (index := layout.find_layer(*lay)) is not None:
            level.insert(layout.top_cell().begin_shapes_rec(index))
    level = _fine(level)
    level.merge()
    out = {}
    for y in range(0, 30, step):
        for x in range(0, 30, step):
            square = kdb.Box(x, y, min(x + size, 30), min(y + size, 30))
            covered = _area2(level & _fine(kdb.Region(square)))
            out[x, y] = round(covered / (2 * square.area() * _FINE**2), 6)
    return out


@pytest.mark.parametrize(("cap", "tiles"), [(0.66, 0), (0.67, 1)])
def test_a_maximum_over_a_sloped_edge_holds_in_the_written_output(tmp_path, cap, tiles):
    """The window at (0, 10) holds 60.37 of 100 dbu^2 of the triangle as
    drawn, so the one 3 x 2 dbu tile that fits takes it to 66.37 %. Cutting
    the triangle to the window in whole units would count 60."""
    src = _triangles(tmp_path / "in.gds", (FIN, [(0, 0), (11, 17), (0, 17)]))
    path = rules(
        tmp_path,
        entry(
            fill_size_um=[0.003, 0.002],
            grid_um=[0.030, 0.018],
            max_density=cap,
            max_window_um=0.010,
            max_step_um=0.005,
        ),
    )
    out = tmp_path / "out.gds"

    e = run(src, path, out, extent_um=(0, 0, 0.030, 0.030), window_um=0.010)["layers"][
        0
    ]

    written = _written_densities(out, 10, 5)
    assert e["fill_shape_count"] == tiles
    assert written[0, 10] == (0.603743 if tiles == 0 else 0.663743)
    assert max(written.values()) <= cap
    assert (e["misses"], e["target_reached"]) == ([], True)


@pytest.mark.parametrize(
    ("shapes", "step", "cap"),
    [
        ([(FIN, [(0, 0), (8, 9), (0, 9)])], 5, 0.6),
        ([(FIN, [(0, 0), (11, 12), (0, 12)])], 10, 0.6),
        ([(FIN, [(0, 0), (8, 9), (0, 9)])], 5, 0.3),
        (
            [
                (FIN, [(4, 2), (1, 9), (15, 23)]),
                (FIN_FILL, [(2, 22), (0, 8), (18, 4)]),
            ],
            5,
            0.6,
        ),
    ],
    ids=["stepped", "unstepped", "already-over-cap", "intersecting-input-slopes"],
)
def test_adding_tiles_at_a_slope_respects_the_cap_on_disk(tmp_path, shapes, step, cap):
    """Check every window on disk, including ones already too dense on input.
    Intersecting input slopes cross between database units."""
    src = _triangles(tmp_path / "in.gds", *shapes)
    path = rules(
        tmp_path,
        entry(fill_size_um=DBU, max_density=cap, max_step_um=step * DBU),
    )
    out = tmp_path / "out.gds"
    [e] = run(src, path, out, extent_um=(0, 0, 0.030, 0.030), window_um=0.010)["layers"]

    before = _written_densities(src, 10, step)
    written = _written_densities(out, 10, step)
    assert e["fill_shape_count"] > 0
    for corner, value in written.items():
        assert value <= max(cap, before[corner]), corner
    over = {corner: value for corner, value in written.items() if value > cap}
    assert [
        (
            m["window_um"]["left"],
            m["window_um"]["bottom"],
            m["density_after"],
            m["missed"],
        )
        for m in e["misses"]
    ] == [(x * DBU, y * DBU, value, "max") for (x, y), value in over.items()]
    assert e["target_reached"] == (not over)
    assert e["density_after"]["max"] == max(_written_densities(out, 10, 10).values())


@pytest.mark.parametrize(("cap", "count"), [(0.58, 1), (0.5799999999, 0)])
def test_the_inclusive_cap_never_gains_area_from_a_density_epsilon(
    tmp_path, cap, count
):
    """A single 29 x 50 um tile covers exactly 58 % of the 50 um window."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path, entry(fill_size_um=[29, 50], max_density=cap, max_step_um=25)
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 50, 50), window_um=50)["layers"]

    fill, _ = fill_in(out, FIN_FILL)
    assert e["fill_shape_count"] == fill.count() == count
    assert density(fill, 0, 0, 50, 50) <= cap
    assert e["misses"] == []


@pytest.mark.parametrize(("window_dbu", "step_dbu"), [(10, 10), (10, 5), (7, 3)])
def test_each_window_cuts_a_sloped_shape_as_drawn(window_dbu, step_dbu):
    """A rectilinear shape beside sloped ones: every window's area is that of
    the shapes as drawn, not as cut in whole database units."""
    bounds = kdb.Region(kdb.Box(0, 0, 30, 30))
    tiling = fill_windows.Tiling(kdb, bounds, window_dbu, step_dbu)
    shapes = kdb.Region(kdb.Box(20, 1, 28, 23))
    for points in ([(0, 0), (11, 17), (0, 17)], [(12, 30), (29, 19), (17, 3)]):
        shapes.insert(kdb.Polygon([kdb.Point(*point) for point in points]))
    shapes.merge()

    exact = [
        _area2(_fine(shapes) & _fine(kdb.Region(w))) / _FINE**2 for w in tiling.windows
    ]
    assert [float(a) for a in tiling.covered(shapes)] == pytest.approx(exact, abs=1e-4)


def test_an_exemption_is_read_from_the_input(tmp_path):
    """An entry may exempt its own fill layer: the fill a run adds excuses no
    window of that run, and a rerun on the output finds the marker there."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.5, grid_um=[4, 4], exempt_layers=[list(FIN_FILL)]),
    )
    once, twice = tmp_path / "once.gds", tmp_path / "twice.gds"

    e = run(src, path, once, extent_um=(0, 0, 4, 4), window_um=4)["layers"][0]

    assert e["fill_shape_count"] == 1
    assert e["misses"] == [miss((0, 0, 4, 4), "min", 0.0625, 4)]
    assert e["target_reached"] is False

    e = run(once, path, twice, extent_um=(0, 0, 4, 4), window_um=4)["layers"][0]

    assert e["fill_shape_count"] == 0
    assert (e["misses"], e["target_reached"]) == ([], True)
