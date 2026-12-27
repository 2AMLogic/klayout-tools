"""``klt fill --rules``: each layer's fill layer, spacing, keep-out layers,
rectangle or ordered list of rectangles, alignment grid, and the report
(issues #10983, #11049). The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    NO_FILL,
    PRB,
    corners,
    entry,
    fill_in,
    gap_holds,
    gate_entry,
    region,
    rules,
    run,
    window,
    write,
)
from klayout_tools.fill import FillError
from klayout_tools.fill_rules import run_fill_rules


def test_each_layer_fills_its_own_fill_layer_at_its_own_spacing(tmp_path):
    drawn = (10, 10, 12, 12)
    src = write(tmp_path / "in.gds", [(FIN, drawn), (GATE, drawn)])
    path = rules(tmp_path, entry(), gate_entry(spacing_um=2.0))
    out = tmp_path / "out.gds"

    report = run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    gate, _ = fill_in(out, GATE_FILL)
    assert [(e["layer"], e["fill_layer"]) for e in report["layers"]] == [
        ("10/0", "10/4"),
        ("20/0", "20/4"),
    ]
    assert (fin & region(*drawn)).is_empty()
    assert not (fin & region(12, 10, 13, 11)).is_empty()
    assert (gate & region(8, 8, 14, 14)).is_empty()
    assert not (gate & region(14, 10, 15, 11)).is_empty()


def test_keep_out_layers_apply_to_their_own_layer(tmp_path):
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 40, 20))])
    path = rules(tmp_path, entry(exclude_layers=[[90, 5]]), gate_entry())
    out = tmp_path / "out.gds"

    report = run(src, path, out)

    fin, _ = fill_in(out, FIN_FILL)
    gate, _ = fill_in(out, GATE_FILL)
    assert (fin & region(0, 0, 40, 20)).is_empty()
    assert (fin - region(0, 0, 40, 20)).count() > 0
    assert not (gate & region(0, 0, 40, 20)).is_empty()
    assert [e["exclude_layers"] for e in report["layers"]] == [["90/5"], []]


def test_layers_narrows_the_rules_to_a_subset(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(), gate_entry())
    out = tmp_path / "out.gds"

    report = run(src, path, out, layers=[GATE])

    assert [e["layer"] for e in report["layers"]] == ["20/0"]
    assert fill_in(out, FIN_FILL)[1].find_layer(*FIN_FILL) is None
    assert fill_in(out, GATE_FILL)[0].count() > 0
    with pytest.raises(
        FillError, match=r"no --rules entry for drawing layer\(s\): 99/0"
    ):
        run(src, path, out, layers=[(99, 0)])
    with pytest.raises(FillError, match="layer set is empty"):
        run(src, path, out, layers=[])


def test_child_shapes_and_fill_already_present_are_blockers(tmp_path):
    src = write(
        tmp_path / "in.gds",
        [(FIN_FILL, (10, 10, 12, 12))],
        sub=[(FIN, (20, 20, 22, 22))],
    )
    path = rules(tmp_path, entry(spacing_um=1.0))
    out = tmp_path / "out.gds"

    run(src, path, out)

    fill, layout = fill_in(out, FIN_FILL)
    added = fill - region(10, 10, 12, 12)
    assert not (fill - added).is_empty()
    assert (added & region(9, 9, 13, 13)).is_empty()
    assert (added & region(19, 19, 23, 23)).is_empty()
    assert layout.cell("CHILD").shapes(layout.layer(*FIN_FILL)).is_empty()


def test_report_names_the_rules_file_and_each_layers_values(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            fill_size_um=[0.5, 2],
            fill_gap_um=0.25,
            grid_um=[1, 3],
            min_density=0.1,
            max_density=0.8,
        ),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 30, 30))

    assert report["pdk"] is None
    assert report["rules"] == path
    assert (report["status"], report["window_um"]) == ("filled", 20.0)
    assert (report["spacing_um"], report["fill_size_um"]) == (None, None)
    assert (report["fill_gap_um"], report["target_density"]) == (None, None)
    [e] = report["layers"]
    assert (e["layer"], e["fill_layer"]) == ("10/0", "10/4")
    assert (e["spacing_um"], e["fill_gap_um"]) == (0.0, [0.25, 0.25])
    assert (e["fill_size_um"], e["grid_um"]) == ([0.5, 2], [1, 3])
    assert (e["min_density"], e["max_density"]) == (0.1, 0.8)
    assert e["density_before"] == {"min": 0.0, "max": 0.0, "mean": 0.0}
    assert e["fill_shape_count"] == len(corners(out, FIN_FILL))
    assert (e["misses"], e["target_reached"]) == ([], True)


def test_rectangles_on_an_alignment_grid_are_counted_from_the_origin(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            spacing_um=0.05,
            fill_size_um=[0.1, 0.2],
            fill_gap_um=0.05,
            grid_um=[0.5, 0.4],
        ),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0.3, 0.2, 3.3, 2.1))

    tiles = corners(out, FIN_FILL)
    assert report["layers"][0]["fill_shape_count"] == len(tiles) == 24
    assert sorted({t[0] for t in tiles}) == [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    assert sorted({t[1] for t in tiles}) == [0.4, 0.8, 1.2, 1.6]
    sizes = {(round(t[2] - t[0], 6), round(t[3] - t[1], 6)) for t in tiles}
    assert sizes == {(0.1, 0.2)}


def test_rectangles_without_a_grid_start_at_the_boundary_corner(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path, entry(spacing_um=0.1, fill_size_um=[1, 0.5], fill_gap_um=[0.5, 1])
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(1, 1, 7, 5))

    tiles = corners(out, FIN_FILL)
    assert report["layers"][0]["grid_um"] is None
    assert sorted({t[0] for t in tiles}) == [1, 2.5, 4, 5.5]
    assert sorted({t[1] for t in tiles}) == [1, 2.5, 4]
    assert {(t[2] - t[0], t[3] - t[1]) for t in tiles} == {(1, 0.5)}


def test_a_number_is_both_axes_and_the_gap_defaults_to_the_spacing(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        {
            "layer": [10, 0],
            "fill_layer": [10, 4],
            "spacing_um": 1.0,
            "fill_size_um": 1,
        },
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 5, 5))

    e = report["layers"][0]
    assert (e["fill_size_um"], e["fill_gap_um"]) == ([1.0, 1.0], [1.0, 1.0])
    assert corners(out, FIN_FILL) == [
        (x, y, x + 1, y + 1) for x in (0, 2, 4) for y in (0, 2, 4)
    ]


def test_exclusion_boxes_boundary_and_top_cell_apply(tmp_path):
    src = write(
        tmp_path / "in.gds",
        cells=[("SMALL", [(PRB, (0, 0, 10, 10))]), ("BIG", [(PRB, (0, 0, 30, 30))])],
    )
    path = rules(tmp_path, entry())
    out = tmp_path / "out.gds"

    report = run_fill_rules(
        str(src),
        path,
        str(out),
        boundary="prBoundary",
        exclude_um=[(0, 0, 5, 30)],
        top="BIG",
    )

    fill, layout = fill_in(out, FIN_FILL, cell="BIG")
    assert report["top_cell"] == "BIG"
    assert report["boundary_um"] == window(0, 0, 30, 30)
    assert (fill - region(0, 0, 30, 30)).is_empty()
    assert (fill & region(0, 0, 5, 30)).is_empty()
    assert (fill - region(0, 0, 5, 30)).count() == 25 * 30
    assert layout.cell("SMALL").shapes(layout.layer(*FIN_FILL)).is_empty()


def test_output_naming_the_input_is_refused_and_leaves_it_alone(tmp_path):
    src = write(tmp_path / "in.gds", [(FIN, (0, 0, 1, 1))])
    path = rules(tmp_path, entry())
    before = src.read_bytes()

    with pytest.raises(FillError, match="must differ from the input"):
        run(src, path, src)

    assert src.read_bytes() == before


def test_window_must_be_representable(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry())
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match="--window must be > 0"):
        run(src, path, out, window_um=0)
    with pytest.raises(FillError, match="--window too small to represent"):
        run(src, path, out, window_um=0.0004)


def test_a_smaller_listed_size_fills_where_the_largest_does_not_fit(tmp_path):
    """Sizes are tried in the order written. The 1 um strip beside the drawn
    shape takes no 2 x 2 rectangle, so the 1 x 1 one listed after it, and
    only there, fills it."""
    src = write(tmp_path / "in.gds", [(FIN, (0, 0, 4, 10))])
    path = rules(tmp_path, entry(fill_size_um=[[2, 2], [1, 1]]))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 13, 10))

    e = report["layers"][0]
    tiles = corners(out, FIN_FILL)
    assert e["fill_size_um"] == [2.0, 2.0]
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 20},
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 10},
    ]
    assert e["fill_shape_count"] == len(tiles) == 30
    assert [t for t in tiles if t[0] == 12] == [(12, y, 13, y + 1) for y in range(10)]
    assert {(t[2] - t[0], t[3] - t[1]) for t in tiles if t[0] < 12} == {(2, 2)}
    assert gap_holds(tiles, 0, 0)


@pytest.mark.parametrize(
    ("sizes", "used"),
    [
        ([[2, 2], [1, 1]], {"fill_size_um": [2.0, 2.0], "fill_shape_count": 4}),
        ([[1, 1], [2, 2]], {"fill_size_um": [1.0, 1.0], "fill_shape_count": 16}),
    ],
)
def test_sizes_are_tried_in_the_order_written_not_sorted(tmp_path, sizes, used):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(fill_size_um=sizes))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 4, 4))

    e = report["layers"][0]
    assert e["fill_sizes_used"] == [used]
    assert e["fill_shape_count"] == used["fill_shape_count"]


def test_a_later_size_keeps_the_gap_from_the_fill_already_chosen(tmp_path):
    """Per axis: a 1.25 x 0.75 rectangle goes 0.5 sideways from the 3 x 3 one
    or 1.0 above it, never closer, and shares the lattice's origin. One at
    y = 3.5 would be 0.5 above it, which only the x gap allows: it is left
    out, and so is one over it."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(fill_size_um=[[3, 3], [1.25, 0.75]], fill_gap_um=[0.5, 1.0]),
    )
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 6, 6))

    tiles = corners(out, FIN_FILL)
    assert tiles == [
        (0, 0, 3, 3),
        (0, 5.25, 1.25, 6),
        (1.75, 5.25, 3, 6),
        (3.5, 0, 4.75, 0.75),
        (3.5, 1.75, 4.75, 2.5),
        (3.5, 3.5, 4.75, 4.25),
        (3.5, 5.25, 4.75, 6),
    ]
    assert gap_holds(tiles, 0.5, 1.0)
    fill, _layout = fill_in(out, FIN_FILL)
    assert (
        fill.merged().area()
        == sum((r - x0) * (t - y0) for x0, y0, r, t in tiles) * 10**6
    )
    assert report["layers"][0]["fill_sizes_used"] == [
        {"fill_size_um": [3.0, 3.0], "fill_shape_count": 1},
        {"fill_size_um": [1.25, 0.75], "fill_shape_count": 6},
    ]


def test_every_listed_size_sits_on_the_alignment_grid(tmp_path):
    """With ``grid_um`` the 1 x 1 rectangle has no room at (1, 0) next to
    the drawn bar, and the 0.5 x 0.5 one listed after it lands on that
    lattice point, like every other tile."""
    src = write(tmp_path / "in.gds", [(FIN, (1.6, 0, 2, 0.3))])
    path = rules(tmp_path, entry(fill_size_um=[[1, 1], [0.5, 0.5]], grid_um=[1, 1]))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 3, 3))

    tiles = corners(out, FIN_FILL)
    assert (1, 0, 1.5, 0.5) in tiles
    assert len(tiles) == 9
    assert {t[0] for t in tiles} == {0, 1, 2} and {t[1] for t in tiles} == {0, 1, 2}
    assert report["layers"][0]["grid_um"] == [1, 1]
    assert report["layers"][0]["fill_sizes_used"] == [
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 8},
        {"fill_size_um": [0.5, 0.5], "fill_shape_count": 1},
    ]


def test_one_size_behaves_as_before_however_it_is_written(tmp_path):
    """A number, a flat pair and a one-pair array give the same fill and the
    same report, which names the one size as used."""
    src = write(tmp_path / "in.gds", [(FIN, (1, 1, 2, 2))])
    results = []
    for size in (1.0, [1.0, 1.0], [[1.0, 1.0]]):
        out = tmp_path / f"out{len(results)}.gds"
        path = rules(tmp_path, entry(fill_size_um=size))
        report = run(src, path, out, extent_um=(0, 0, 6, 6))
        results.append((report["layers"], corners(out, FIN_FILL)))

    assert all(result == results[0] for result in results)
    [e] = results[0][0]
    assert e["fill_size_um"] == [1.0, 1.0]
    assert e["fill_shape_count"] == 35
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 35}
    ]
