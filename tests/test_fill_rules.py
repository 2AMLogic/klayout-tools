"""``klt fill --rules``: each layer's fill layer, spacing, keep-out layers,
rectangle and alignment grid, and the report (issue #10983). Keep-out
distances and neighbouring-layer spacings are in
``test_fill_rules_spacing.py``. The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json

import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE,
    GATE_FILL,
    NO_FILL,
    PRB,
    corners,
    entry,
    fill_in,
    gate_entry,
    region,
    rules,
    run,
    split_entry,
    window,
    write,
)
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules import run_fill_rules


def _gapped(a, b, gap_x, gap_y):
    """``a`` and ``b`` keep the gap on one axis, so they do not overlap."""
    apart_x = a[0] - b[2] >= gap_x - 1e-9 or b[0] - a[2] >= gap_x - 1e-9
    apart_y = a[1] - b[3] >= gap_y - 1e-9 or b[1] - a[3] >= gap_y - 1e-9
    return apart_x or apart_y


def _all_gapped(tiles, gap_x, gap_y):
    return all(
        _gapped(a, b, gap_x, gap_y) for i, a in enumerate(tiles) for b in tiles[i + 1 :]
    )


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
    assert [e["exclude_spacing_um"] for e in report["layers"]] == [{"90/5": 0.0}, {}]
    assert [e["spacing_to"] for e in report["layers"]] == [{}, {}]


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


def test_cli_exclusion_box_past_the_grid_range_emits_the_envelope(tmp_path, capsys):
    """``--rules`` converts ``--exclude`` as ``--pdk`` does (#11240)."""
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"
    argv = ["fill", str(src), "--rules", str(rules(tmp_path, entry()))]
    argv += ["--extent", "0,0,5,5", "--exclude", "[[0,0,1e7,1]]", "-o", str(out)]

    assert main([*argv, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert "--exclude entry" in message
    assert "exceeds the layout grid range" in message
    assert not out.exists()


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


def test_two_fill_layers_split_the_sites_by_lattice_column(tmp_path):
    """Even lattice columns go to the first destination, odd ones to the
    second, and a run of the same input gives the same split (issue
    #11052)."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, split_entry())
    outputs = [tmp_path / "first.gds", tmp_path / "second.gds"]

    reports = [
        run(src, path, out, extent_um=(0, 0, 10, 10), window_um=10) for out in outputs
    ]

    for report, out in zip(reports, outputs, strict=True):
        [e] = report["layers"]
        assert e["fill_layer"] == ["10/4", "10/5"]
        assert e["fill_counts"] == {"10/4": 50, "10/5": 50}
        assert e["fill_shape_count"] == sum(e["fill_counts"].values()) == 100
        assert corners(out, FIN_FILL) == [
            (x, y, x + 1, y + 1) for x in (0, 2, 4, 6, 8) for y in range(10)
        ]
        assert corners(out, FIN_FILL2) == [
            (x, y, x + 1, y + 1) for x in (1, 3, 5, 7, 9) for y in range(10)
        ]
        assert e["density_after"] == {"min": 1.0, "max": 1.0, "mean": 1.0}


def test_with_a_grid_the_columns_are_counted_from_the_layout_origin(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, split_entry(grid_um=[1, 1]))
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(1, 1, 9, 9))

    assert corners(out, FIN_FILL) == [
        (x, y, x + 1, y + 1) for x in (2, 4, 6, 8) for y in range(1, 9)
    ]
    assert corners(out, FIN_FILL2) == [
        (x, y, x + 1, y + 1) for x in (1, 3, 5, 7) for y in range(1, 9)
    ]


def test_an_obstruction_removes_sites_without_shifting_the_others(tmp_path):
    """Drawing on the left, at its spacing, and a keep-out marker each take
    whole columns out; the columns left keep their destinations, and every
    new rectangle keeps ``spacing_um`` from the drawing."""
    src = write(tmp_path / "in.gds", [(FIN, (0, 0, 2, 10)), (NO_FILL, (5, 0, 6, 10))])
    path = rules(
        tmp_path,
        split_entry(exclude_layers=[[90, 5]], grid_um=[1, 1], spacing_um=0.5),
    )
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 10, 10))["layers"]

    assert corners(out, FIN_FILL) == [
        (x, y, x + 1, y + 1) for x in (4, 6, 8) for y in range(10)
    ]
    assert corners(out, FIN_FILL2) == [
        (x, y, x + 1, y + 1) for x in (3, 7, 9) for y in range(10)
    ]
    assert e["fill_counts"] == {"10/4": 30, "10/5": 30}
    added = fill_in(out, FIN_FILL)[0] + fill_in(out, FIN_FILL2)[0]
    assert (added - region(2.5, 0, 10, 10)).is_empty()


@pytest.mark.parametrize(
    ("gap", "counts"),
    [
        ([0.5, 0.5], {"10/4": 6, "10/5": 3}),
        (0.0, {"10/4": 15, "10/5": 10}),
    ],
    ids=["gap", "no-gap"],
)
def test_new_shapes_keep_the_fill_gap_across_both_destinations(tmp_path, gap, counts):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, split_entry(fill_gap_um=gap))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(0, 0, 5, 5))["layers"]

    first, second = corners(out, FIN_FILL), corners(out, FIN_FILL2)
    gap_x, gap_y = gap if isinstance(gap, list) else (gap, gap)
    assert all(
        _all_gapped(tiles, gap_x, gap_y) for tiles in (first, second, first + second)
    )
    assert (fill_in(out, FIN_FILL)[0] & fill_in(out, FIN_FILL2)[0]).is_empty()
    assert e["fill_counts"] == counts
    assert e["fill_shape_count"] == len(first) + len(second)


@pytest.mark.parametrize(
    "fill_layer",
    [list(FIN_FILL), [list(FIN_FILL), list(FIN_FILL2)]],
    ids=["one-destination", "two-destinations"],
)
@pytest.mark.parametrize("axis", [0, 1], ids=["x", "y"])
def test_a_grid_that_loses_the_gap_at_this_dbu_is_refused(tmp_path, axis, fill_layer):
    """At a 0.001 um dbu the 0.1015 edge and the 0.1025 pitch both round to
    102 units, which leaves no room for the one-unit gap."""
    size, gap, grid = [0.1, 0.1], [0.0, 0.0], [0.1, 0.1]
    size[axis], gap[axis], grid[axis] = 0.1015, 0.001, 0.1025
    src = write(tmp_path / "in.gds")
    rule = entry(
        fill_layer=fill_layer, fill_size_um=size, fill_gap_um=gap, grid_um=grid
    )
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=rf"grid_um\[{axis}\] 0.1025 rounds to 102"):
        run(src, rules(tmp_path, rule), out, extent_um=(0, 0, 0.4, 0.4))

    assert not out.exists()


def test_a_grid_that_keeps_the_gap_at_this_dbu_places_it(tmp_path):
    src = write(tmp_path / "in.gds")
    rule = split_entry(
        fill_size_um=[0.102, 0.1], fill_gap_um=[0.001, 0], grid_um=[0.103, 0.1]
    )
    out = tmp_path / "out.gds"

    run(src, rules(tmp_path, rule), out, extent_um=(0, 0, 0.4, 0.1))

    spans = [
        [(round(box[0] / DBU), round(box[2] / DBU)) for box in corners(out, layer)]
        for layer in (FIN_FILL, FIN_FILL2)
    ]
    assert spans == [[(0, 102), (206, 308)], [(103, 205)]]


def test_without_a_grid_an_exclusion_can_move_the_lattice_origin(tmp_path):
    """Excluding the left column leaves the other three tiles where they were,
    but the origin moves one pitch and each changes destination; a grid holds
    the origin, and each keeps its own."""
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"
    seen = {}
    for name, overrides in (("free", {}), ("grid", {"grid_um": [1, 1]})):
        path = rules(tmp_path, split_entry(**overrides))
        run(
            src,
            path,
            out,
            extent_um=(0, 0, 4, 1),
            exclude_um=[(0, 0, 1, 1)],
        )
        seen[name] = [
            [box[0] for box in corners(out, layer)] for layer in (FIN_FILL, FIN_FILL2)
        ]

    assert seen == {"free": [[1, 3], [2]], "grid": [[2], [1, 3]]}


def test_fill_already_on_either_destination_is_a_blocker(tmp_path):
    src = write(
        tmp_path / "in.gds",
        [(FIN_FILL, (10, 10, 12, 12)), (FIN_FILL2, (20, 20, 22, 22))],
    )
    path = rules(tmp_path, split_entry(spacing_um=1.0))
    out = tmp_path / "out.gds"

    run(src, path, out)

    first, _ = fill_in(out, FIN_FILL)
    second, _ = fill_in(out, FIN_FILL2)
    added = (first + second) - region(10, 10, 12, 12) - region(20, 20, 22, 22)
    assert not (first - region(10, 10, 12, 12)).is_empty()
    assert not (second - region(20, 20, 22, 22)).is_empty()
    assert (added & region(9, 9, 13, 13)).is_empty()
    assert (added & region(19, 19, 23, 23)).is_empty()


@pytest.mark.parametrize(
    ("rule_overrides", "first_rows", "second_rows"),
    [
        pytest.param({}, (0, 1, 2), (), id="free-area-column-0"),
        pytest.param({"grid_um": [1, 1]}, (), (0, 1, 2), id="grid-column-3"),
    ],
)
def test_single_column_fills_its_parity_destination(
    tmp_path, rule_overrides, first_rows, second_rows
):
    """The same extent covers column 0 without a grid and column 3 with a unit grid."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, split_entry(**rule_overrides))
    out = tmp_path / "out.gds"

    [e] = run(src, path, out, extent_um=(3, 0, 4, 3))["layers"]

    assert corners(out, FIN_FILL) == [(3, y, 4, y + 1) for y in first_rows]
    assert corners(out, FIN_FILL2) == [(3, y, 4, y + 1) for y in second_rows]
    assert e["fill_layer"] == ["10/4", "10/5"]
    assert e["fill_counts"] == {"10/4": len(first_rows), "10/5": len(second_rows)}
    assert e["fill_shape_count"] == 3
