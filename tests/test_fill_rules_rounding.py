"""Areas and windows of ``klt fill --rules`` at the database unit: half dbu^2
along sloped edges, tiles beside a slope, and windows the dbu rounds."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    MARK,
    PRB,
    VIA,
    entry,
    gate_entry,
    level,
    member,
    pattern,
    rules,
    run,
    write,
)
from klayout_tools.cli import main
from klayout_tools.fill_windows import Tiling


def _shapes(path, *shapes, dbu=DBU):
    """Write (layer, vertices) pairs in database units."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    for lay, points in shapes:
        polygon = kdb.Polygon([kdb.Point(*point) for point in points])
        top.shapes(layout.layer(*lay)).insert(polygon)
    layout.write(str(path))
    return path


def _area2(path, layers, window):
    """Twice the area ``layers`` cover together in ``window`` of ``path``, as
    an integer: ``Polygon.area2`` keeps the halves."""
    layout = kdb.Layout()
    layout.read(str(path))
    level = kdb.Region()
    for lay in layers:
        if (index := layout.find_layer(*lay)) is not None:
            level.insert(layout.top_cell().begin_shapes_rec(index))
    level.merge()
    return sum(p.area2() for p in (level & kdb.Region(window)).each_merged())


def test_a_cap_admits_the_only_site_that_can_meet_a_minimum(tmp_path):
    src = _shapes(tmp_path / "in.gds", (FIN, [(19, 15), (21, 27), (19, 27)]))
    path = rules(
        tmp_path,
        entry(
            fill_size_um=DBU,
            grid_um=[0.020, 0.020],
            min_density=0.032,
            max_density=0.11,
            max_window_um=0.010,
            max_step_um=0.005,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0.019, 0.015, 0.039, 0.035), window_um=0.020)[
        "layers"
    ]

    assert (e["fill_shape_count"], e["misses"], e["target_reached"]) == (1, [], True)
    assert _area2(out, [FIN_FILL], kdb.Box(20, 20, 21, 21)) == 2
    assert _area2(out, [FIN, FIN_FILL], kdb.Box(19, 15, 39, 35)) == 27
    for x in range(19, 39, 5):
        for y in range(15, 35, 5):
            win = kdb.Box(x, y, min(x + 10, 39), min(y + 10, 35))
            assert 100 * _area2(out, [FIN, FIN_FILL], win) <= 22 * win.area()


@pytest.mark.parametrize("extra", [0, 1], ids=["at_cap", "above_cap"])
def test_a_large_window_preserves_one_dbu2_at_the_cap(tmp_path, extra):
    dbu, size = 0.0001, 200_000_000
    left, right = 1, size // 2 + 1
    drawing = [(left, 0), (right, 0), (right, size), (left, size)]
    shapes = [(FIN, drawing)]
    if extra:
        shapes.append(
            (FIN, [(right + 1, 0), (right + 2, 0), (right + 2, 1), (right + 1, 1)])
        )
    src = _shapes(tmp_path / "in.gds", *shapes, dbu=dbu)
    path = rules(
        tmp_path,
        entry(
            fill_size_um=dbu,
            grid_um=[20_000, 20_000],
            max_density=0.5,
            max_step_um=10_000,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 20_000, 20_000), window_um=20_000)[
        "layers"
    ]

    assert e["fill_shape_count"] == 0
    assert (
        _area2(out, [FIN, FIN_FILL], kdb.Box(0, 0, size, size)) == size**2 + 2 * extra
    )
    assert e["target_reached"] is (extra == 0)
    assert [m["missed"] for m in e["misses"]] == ["max"] * extra


def test_a_window_area_can_exceed_klayouts_signed_area2_range():
    half = 1_075_000_000
    bounds = kdb.Region(kdb.Box(-half, -half, half, half))
    tiling = Tiling(kdb, bounds, 2 * half, 2 * half)

    assert tiling.areas == tiling.covered(bounds) == [2 * (2 * half) ** 2]


@pytest.mark.parametrize(("cap", "tiles"), [(0.08, 0), (0.085, 1)])
def test_a_maximum_counts_the_half_dbu2_of_a_sloped_shape(tmp_path, cap, tiles):
    """The triangle covers 4.5 dbu^2 of the 100, so a 2 x 2 dbu tile takes the
    window to 8.5 %."""
    src = _shapes(tmp_path / "in.gds", (FIN, [(2, 3), (5, 3), (2, 6)]))
    path = rules(
        tmp_path,
        entry(
            fill_size_um=0.002,
            grid_um=[0.010, 0.010],
            max_density=cap,
            max_step_um=0.005,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 0.010, 0.010), window_um=0.010)["layers"]

    assert e["fill_shape_count"] == tiles
    assert _area2(out, [FIN, FIN_FILL], kdb.Box(0, 0, 10, 10)) == 9 + 8 * tiles
    assert e["density_before"]["max"] == 0.045
    assert e["density_after"]["max"] == (0.085 if tiles else 0.045)
    assert (e["misses"], e["target_reached"]) == ([], True)


@pytest.mark.parametrize("summed", [True, False], ids=["sum_min", "min"])
def test_a_minimum_beside_a_slope_holds_in_the_merged_output(tmp_path, summed):
    """One-unit tiles along a slope: each stepped window of the written
    geometry reaches the minimum even after KLayout merges it."""
    shapes = [(FIN, [(0, 0), (13, 12), (0, 12)])]
    if summed:
        shapes.append((GATE, [(15, 15), (17, 15), (17, 17), (15, 17)]))
    src = _shapes(tmp_path / "in.gds", *shapes)
    minimum = (
        {"sum_min_density": {"layers": [list(GATE)], "min": 0.2}}
        if summed
        else {"min_density": 0.2}
    )
    path = rules(
        tmp_path,
        entry(
            fill_size_um=DBU,
            grid_um=[DBU, DBU],
            min_window_um=0.020,
            min_step_um=0.010,
            **minimum,
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 0.020, 0.020), window_um=0.020)["layers"]

    assert (e["misses"], e["target_reached"]) == ([], True)
    for x in (0, 10):
        for y in (0, 10):
            window = kdb.Box(x, y, 20, 20)
            covered = _area2(out, [FIN, FIN_FILL], window)
            if summed:
                covered += _area2(out, [GATE], window)
            assert 10 * covered >= 2 * 2 * window.area(), (x, y)


def test_a_miss_reports_the_window_and_step_as_applied(tmp_path, capsys):
    """2.49 and 1.49 dbu are checked as 2 and 1; the entry keys keep what was
    asked for. The 1 um tile fits nowhere, so every window misses."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(min_density=0.5, min_window_um=0.00249, min_step_um=0.00149),
    )
    out = tmp_path / "out.gds"
    extent = (0, 0, 0.003, 0.001)

    [e] = run(src, path, out, extent_um=extent, window_um=0.010)["layers"]

    assert (e["min_window_um"], e["min_step_um"]) == (0.00249, 0.00149)
    assert [
        (m["applied_window_um"], m["applied_step_um"], m["window_um"]["left"])
        for m in e["misses"]
    ] == [(0.002, 0.001, x * DBU) for x in range(3)]

    argv = ["fill", str(src), "--rules", path, "-o", str(out), "--window", "0.010"]
    assert main([*argv, "--extent", ",".join(map(str, extent))]) == 0
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("miss: ")
    ]
    assert len(lines) == 3
    assert all(line.endswith(" window=0.002 step=0.001") for line in lines)


@pytest.mark.parametrize(
    ("marker", "area2"),
    [
        pytest.param([(5, 3), (6, 3), (6, 4), (5, 4)], 0, id="beyond-snapped-corner"),
        pytest.param([(3, 1), (7, 8), (10, 1)], 8, id="one-fractional-point"),
        pytest.param([(4, 1), (8, 8), (11, 1)], 0, id="separated-slopes"),
        pytest.param([(0, 7), (11, 0), (11, 7)], 8, id="shared-sloped-edge"),
    ],
)
def test_stepped_cap_uses_marker_contact_with_the_boundary_as_drawn(
    tmp_path, marker, area2
):
    """At y=4 the outline ends at x=33/7. The rectangular marker reaches the
    window only at (5, 4), outside. The second marker meets it at (33/7, 4)
    alone, and the third shifts that marker right by one. The fourth abuts
    the boundary along its slope."""
    src = _shapes(
        tmp_path / "in.gds",
        (PRB, [(0, 0), (11, 0), (0, 7)]),
        (MARK, marker),
        dbu=1,
    )
    path = rules(
        tmp_path,
        entry(
            max_density=0.1, max_window_um=5, max_step_um=4, exempt_layers=[list(MARK)]
        ),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, boundary="prBoundary", extent_um=None)["layers"]

    # The window covers 99/14 square units and its cap fits no unit tile.
    assert _area2(out, [FIN_FILL], kdb.Box(0, 4, 5, 7)) == area2
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_overlapping_marker_shapes_do_not_gain_a_corner_when_read(tmp_path):
    # The triangles cross below this window. Merging them on the integer
    # grid would add (1, 4) to the outline and exempt the whole window.
    src = _shapes(
        tmp_path / "in.gds",
        (MARK, [(-1, 0), (-1, -2), (2, 5)]),
        (MARK, [(9, -1), (12, 9), (-2, 2)]),
        dbu=1,
    )
    path = rules(tmp_path, entry(max_density=0.1, exempt_layers=[list(MARK)]))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 4, 1, 5), window_um=1)["layers"]

    assert _area2(out, [FIN_FILL], kdb.Box(0, 4, 1, 5)) == 0
    assert (e["fill_shape_count"], e["target_reached"]) == (0, True)


@pytest.mark.parametrize(("minimum", "reached"), [(0.1, True), (0.105, False)])
def test_sum_uses_the_final_fractional_union_on_a_later_level(
    tmp_path, minimum, reached
):
    second_fill = (20, 5)
    src = _shapes(tmp_path / "in.gds", (second_fill, [(0, 0), (3, 0), (0, 1)]), dbu=1)
    path = rules(
        tmp_path,
        entry(fill_size_um=5, sum_min_density={"layers": [list(GATE)], "min": minimum}),
        gate_entry(sum_min_density={"layers": [list(VIA)], "min": 0.01}),
        patterns=[
            pattern(
                member(second_fill, size_um=5),
                levels=[level(GATE, second_fill)],
                pitch_um=5,
            )
        ],
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 4, 4), window_um=4)

    first, later = report["layers"]
    assert report["patterns"][0]["placement_count"] == first["fill_shape_count"] == 0
    assert later["fill_shape_count"] == 1
    assert _area2(out, [GATE_FILL], kdb.Box(0, 0, 1, 1)) == 2
    # The unit square overlaps the input triangle by 5/6. Their union
    # covers 1 + 3/2 - 5/6 = 5/3 square units, or 5/48 of the window.
    assert first["target_reached"] is reached
    assert [(m["missed"], m["density_after"]) for m in first["misses"]] == (
        [] if reached else [("sum_min", round(5 / 48, 6))]
    )
