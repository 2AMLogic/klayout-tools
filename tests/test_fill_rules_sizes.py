"""Ordered rectangle sizes for ``klt fill --rules`` (issue #11049)."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

import klayout_tools.fill_rules_sizes as fill_rules_sizes
from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    FIN_FILL2,
    GATE_FILL,
    NO_FILL,
    VIA_FILL,
    box,
    corners,
    entry,
    fill_in,
    gap_holds,
    gate_entry,
    region,
    rules,
    run,
    split_entry,
    via_entry,
    write,
)
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules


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


def test_a_fallback_tile_cannot_cross_the_original_sloped_edge(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 1.0
    top = layout.create_cell("TOP")
    vertices = [(0, 0), (8, 0), (2, 11), (0, 11)]
    top.shapes(layout.layer(*FIN)).insert(
        kdb.Polygon([kdb.Point(*p) for p in vertices])
    )
    src, out = tmp_path / "in.gds", tmp_path / "out.gds"
    layout.write(str(src))
    path = rules(tmp_path, entry(fill_size_um=[[3, 5], [3, 2]], fill_gap_um=[1, 0]))

    run(src, path, out, extent_um=(0, 0, 11, 11), window_um=11)

    # At y=3 the drawing extends to x=70/11, inside the fallback at (6, 2).
    # Only the first size's tile fits.
    fill, _ = fill_in(out, FIN_FILL)
    assert [p.bbox() for p in fill.each()] == [kdb.Box(6, 5, 9, 10)]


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


@pytest.mark.parametrize(
    ("x", "y", "width"),
    [
        (0, 0, 20),
        (2_147_483_625, 0, 20),
        (-2_147_483_645, 0, 20),
        (0, 2_147_483_625, 20),
        (0, -2_147_483_645, 20),
        pytest.param(2_147_483_615, 0, 30, id="partial-column-at-max-x"),
    ],
)
def test_fill_sizes_near_coordinate_limits(tmp_path, x, y, width):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(
            fill_size_um=[[0.020, 0.020], [0.004, 0.004]], fill_gap_um=[0.008, 0.006]
        ),
    )
    out = tmp_path / "out.gds"
    extent = [edge * DBU for edge in (x, y, x + width, y + 20)]

    rc = main(
        [
            "fill",
            str(src),
            "--rules",
            path,
            "--extent",
            json.dumps(extent),
            "--window",
            "0.020",
            "-o",
            str(out),
        ]
    )

    assert rc == 0
    fill, _ = fill_in(out, FIN_FILL)
    tile = box(*(edge * DBU for edge in (x, y, x + 20, y + 20)))
    assert [p.bbox() for p in fill.each()] == [tile]


def test_satisfied_minimum_skips_fallback_candidate_generation(tmp_path, monkeypatch):
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(fill_size_um=[[10, 10], [0.25, 0.25]], min_density=0.01),
    )
    out = tmp_path / "out.gds"
    candidates = fill_rules_sizes._candidates
    widths = []

    def record_width(kdb, free, reserved, dims, anchor):
        widths.append(dims.width)
        return candidates(kdb, free, reserved, dims, anchor)

    monkeypatch.setattr(fill_rules_sizes, "_candidates", record_width)

    report = run(src, path, out, extent_um=(0, 0, 100, 100), window_um=100)

    assert widths == [10_000]
    assert report["layers"][0]["target_reached"] is True
    assert corners(out, FIN_FILL) == [(0, 0, 10, 10)]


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


def test_each_size_uses_its_own_columns_from_the_same_origin(tmp_path):
    """At x=3 the 1 um lattice is in column 2, while the 2 um lattice
    would be in column 1. Both start at x=1."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, split_entry(fill_size_um=[[2, 2], [1, 1]]))
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(1, 0, 4, 3))

    assert corners(out, FIN_FILL) == [
        (1, 0, 3, 2),
        (1, 2, 2, 3),
        (3, 0, 4, 1),
        (3, 1, 4, 2),
        (3, 2, 4, 3),
    ]
    assert corners(out, FIN_FILL2) == [(2, 2, 3, 3)]
    e = report["layers"][0]
    assert e["fill_counts"] == {"10/4": 5, "10/5": 1}
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 1},
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 5},
    ]
    assert e["fill_shape_count"] == 6


def test_a_later_size_that_loses_the_grid_gap_at_this_dbu_is_refused(tmp_path):
    src = write(tmp_path / "in.gds")
    rule = split_entry(
        fill_size_um=[[0.1, 0.1], [0.1015, 0.1]],
        fill_gap_um=[0.001, 0],
        grid_um=[0.1025, 0.1],
        min_density=0.01,
    )
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=r"grid_um\[0\].*fill_size_um\[1\]\[0\]"):
        run(src, rules(tmp_path, rule), out, extent_um=(0, 0, 0.4, 0.4))

    assert not out.exists()


@pytest.mark.parametrize(
    ("sizes", "message"),
    [
        ([], "fill_size_um must be a finite number, got []"),
        ([[]], "fill_size_um must be a finite number, got []"),
        ([[1, 1], [0.5]], "fill_size_um[1] must be a finite number, got [0.5]"),
        ([[1, 1], 1], "fill_size_um[0] must be a finite number, got [1, 1]"),
        ([[1, 1], [2, 2], [3]], "fill_size_um[2] must be a finite number, got [3]"),
        ([[1, 1], [1, -1]], "fill_size_um[1][1] must be > 0, got -1"),
        ([[1, 1], ["a", 1]], "fill_size_um[1][0] must be a finite number"),
    ],
)
def test_a_malformed_size_list_is_refused(tmp_path, sizes, message):
    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, entry(fill_size_um=sizes)))


def test_a_listed_size_too_small_for_the_dbu_is_refused_and_named(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, entry(fill_size_um=[[1, 1], [0.0004, 0.0004]]))
    out = tmp_path / "out.gds"

    with pytest.raises(
        FillError,
        match=re.escape("--rules layer 10/0: fill_size_um[1] too small to represent"),
    ):
        run(src, path, out)
    assert not out.exists()


def test_a_list_of_sizes_is_read_in_order_and_a_flat_pair_is_one_size(tmp_path):
    [rule] = load_fill_rules(
        rules(tmp_path, entry(fill_size_um=[[2, 0.5], [1, 0.25], [0.5, 0.25]]))
    ).layers
    assert rule.fill_sizes_um == ((2.0, 0.5), (1.0, 0.25), (0.5, 0.25))
    assert rule.fill_size_um == (2.0, 0.5)

    [rule] = load_fill_rules(rules(tmp_path, entry(fill_size_um=[2, 0.5]))).layers
    assert rule.fill_sizes_um == ((2.0, 0.5),)

    [rule] = load_fill_rules(rules(tmp_path, entry(fill_size_um=2))).layers
    assert rule.fill_sizes_um == ((2.0, 2.0),)


@pytest.mark.parametrize(
    ("sizes", "grid", "message"),
    [
        (
            [[1, 1], [0.5, 0.5]],
            [0.5, 0.4],
            "grid_um[0] 0.5 is below fill_size_um[0][0] + fill_gap_um[0] (1.0)",
        ),
        (
            [[1, 0.2], [0.5, 1]],
            [1, 0.4],
            "grid_um[1] 0.4 is below fill_size_um[1][1] + fill_gap_um[1] (1.0)",
        ),
    ],
)
def test_the_grid_must_fit_every_listed_size(tmp_path, sizes, grid, message):
    bad = entry(fill_size_um=sizes, grid_um=grid)

    with pytest.raises(FillError, match=re.escape(f"--rules layers[0]: {message}")):
        load_fill_rules(rules(tmp_path, bad))


def test_cli_reports_which_listed_sizes_were_used(tmp_path, capsys):
    src = write(tmp_path / "in.gds", [(FIN, (0, 0, 4, 10))])
    path = rules(tmp_path, entry(fill_size_um=[[2, 2], [1, 1]]))
    out = tmp_path / "out.gds"

    rc = main(
        [
            "fill",
            str(src),
            "--rules",
            path,
            "--extent",
            "0,0,13,10",
            "-o",
            str(out),
            "--format",
            "json",
        ]
    )

    assert rc == 0
    [e] = json.loads(capsys.readouterr().out)["layers"]
    assert e["fill_size_um"] == [2.0, 2.0]
    assert e["fill_sizes_used"] == [
        {"fill_size_um": [2.0, 2.0], "fill_shape_count": 20},
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 10},
    ]


def _enclosed(tmp_path, producer_size, dependent_size):
    """A producer kept off x > 7 um and an entry that must lie inside its
    fill, over a 10 x 10 um extent; ``(the dependent's report, its fill)``."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (7, 0, 10, 10))])
    producer = via_entry(fill_size_um=producer_size, exclude_layers=[list(NO_FILL)])
    dependent = entry(
        layer=[40, 0],
        fill_layer=[40, 4],
        fill_size_um=dependent_size,
        enclosed_by=[{"fill_layer": list(VIA_FILL), "margin_um": 0}],
    )
    out = tmp_path / "out.gds"
    path = rules(tmp_path, producer, dependent)
    report = run(src, path, out, extent_um=(0, 0, 10, 10))
    fill, _ = fill_in(out, (40, 4))
    return report["layers"][1], fill


def test_enclosure_filters_every_listed_size(tmp_path):
    """The producer's 5 x 5 tiles cover x <= 5 um. A 4 x 4 site beyond it is
    refused and reserves nothing, so the 1 x 1 size fills up to the edge of
    the enclosure and stops there."""
    e, fill = _enclosed(tmp_path, 5, [[4, 4], [1, 1]])

    assert e["fill_sizes_used"] == [
        {"fill_size_um": [4.0, 4.0], "fill_shape_count": 2},
        {"fill_size_um": [1.0, 1.0], "fill_shape_count": 18},
    ]
    assert (fill ^ region(0, 0, 5, 10)).is_empty()


def test_enclosure_counts_the_fill_of_every_size_of_the_producer(tmp_path):
    """The producer's 1 x 1 size carries its fill from x = 5 to 7 um, and the
    dependent follows it there."""
    e, fill = _enclosed(tmp_path, [[5, 5], [1, 1]], 1)

    assert e["fill_shape_count"] == 70
    assert (fill ^ region(0, 0, 7, 10)).is_empty()


@pytest.mark.parametrize("named_by", ["earlier", "later"])
def test_every_listed_size_keeps_and_counts_for_the_spacing_distances(
    tmp_path, named_by
):
    """The gate's 1 um fallback keeps the keep-out marker's 1 um distance, and
    the fin keeps the neighbour distance from that fallback fill as well as
    from the first size's, whichever entry names the other in ``spacing_to``.
    """
    src = write(tmp_path / "in.gds", [(NO_FILL, (7, 0, 10, 10))])
    gate = gate_entry(
        fill_size_um=[[4, 10], [1, 10]],
        exclude_layers=[{"layer": list(NO_FILL), "spacing_um": 1}],
        spacing_to={"10/0": 1} if named_by == "earlier" else {},
    )
    fin = entry(
        fill_size_um=[[2, 10], [1, 10]],
        spacing_to={"20/0": 1} if named_by == "later" else {},
    )
    out = tmp_path / "out.gds"

    run(src, rules(tmp_path, gate, fin), out, extent_um=(0, 0, 10, 10))

    assert corners(out, GATE_FILL) == [(0, 0, 4, 10), (4, 0, 5, 10), (5, 0, 6, 10)]
    assert corners(out, FIN_FILL) == [(7, 0, 9, 10), (9, 0, 10, 10)]
