"""``klt fill --rules``: each layer's fill layer, spacing, keep-out layers,
rectangle and alignment grid, the report, and ``enclosed_by`` (issue #10983,
#11066). The process is invented (``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import re

import pytest

from helpers.fill_rules_fixture import (
    DBU,
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    NO_FILL,
    PRB,
    VIA_FILL,
    corners,
    entry,
    fill_in,
    gate_entry,
    region,
    rules,
    run,
    via_entry,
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


#: The issue's invented stack over a 20 x 20 um extent: two metal-like levels
#: (``FIN``, ``GATE``) and a via-like level between them (``VIA``), each on
#: its own lattice from the layout origin.
_M1 = {
    "layer": list(FIN),
    "fill_layer": list(FIN_FILL),
    "spacing_um": 0.5,
    "fill_size_um": [1.1, 1.1],
    "fill_gap_um": 0.6,
    "grid_um": [1.7, 1.7],
}
_M2 = {
    "layer": list(GATE),
    "fill_layer": list(GATE_FILL),
    "spacing_um": 0.5,
    "fill_size_um": [1.3, 1.3],
    "fill_gap_um": 0.6,
    "grid_um": [1.9, 1.9],
}
_VIA = via_entry(
    spacing_um=0.5,
    fill_size_um=[0.3, 0.3],
    fill_gap_um=0.4,
    grid_um=[0.7, 0.7],
)
_ENCLOSURE = [
    {"fill_layer": list(FIN_FILL), "margin_um": 0.07},
    {"fill_layer": list(GATE_FILL), "margin_um": 0.07},
]
_REPORTED = [
    {"fill_layer": "10/4", "drawn_layers": [], "margin_um": 0.07},
    {"fill_layer": "20/4", "drawn_layers": [], "margin_um": 0.07},
]


def _fill(src, tmp_path, name, *entries):
    """Fill ``entries`` in this file order over the issue's 20 x 20 um
    extent; ``(report, output path)``."""
    path = rules(tmp_path, *entries)
    out = tmp_path / f"{name}.gds"
    return run(src, path, out, extent_um=(0, 0, 20, 20)), out


def _dependent(enclosure=None, **overrides):
    """A rule whose 2 x 2 um abutting tiles on layer 40/4 must lie inside
    ``VIA_FILL``, by ``enclosure`` (a group; by default touching it is
    enough)."""
    if enclosure is None:
        enclosure = {"fill_layer": list(VIA_FILL), "margin_um": 0}
    return entry(
        layer=[40, 0],
        fill_layer=[40, 4],
        fill_size_um=2,
        enclosed_by=[enclosure],
        **overrides,
    )


def test_enclosed_by_keeps_only_the_fill_inside_the_named_layers(tmp_path):
    """The issue's stack: of 841 freely placed vias, 20 lie inside the fill
    of both metal levels by 0.07 um. With ``enclosed_by`` just those stay,
    and the metal levels' own fill is unchanged."""
    src = write(tmp_path / "in.gds", [(FIN, (2, 2, 4, 4)), (GATE, (14, 14, 16, 16))])
    enclosed = dict(_VIA, enclosed_by=_ENCLOSURE)

    _, free = _fill(src, tmp_path, "free", _M1, _M2, _VIA)
    report, out = _fill(src, tmp_path, "enclosed", _M1, _M2, enclosed)

    vias, _ = fill_in(free, VIA_FILL)
    qualifying = vias
    for lay in (FIN_FILL, GATE_FILL):
        metal, _ = fill_in(free, lay)
        metal.merge()
        qualifying = qualifying.sized(70).inside(metal).sized(-70)
    expected = sorted(
        (b.left * DBU, b.bottom * DBU, b.right * DBU, b.top * DBU)
        for b in (p.bbox() for p in qualifying.each())
    )
    assert (vias.count(), len(expected)) == (841, 20)
    assert corners(out, VIA_FILL) == expected
    assert report["layers"][2]["fill_shape_count"] == 20
    for lay in (FIN_FILL, GATE_FILL):
        assert corners(out, lay) == corners(free, lay)


def test_producers_are_filled_before_their_dependents_in_any_file_order(tmp_path):
    src = write(tmp_path / "in.gds", [(FIN, (2, 2, 4, 4)), (GATE, (14, 14, 16, 16))])
    enclosed = dict(_VIA, enclosed_by=_ENCLOSURE)

    forward, first = _fill(src, tmp_path, "forward", _M1, _M2, enclosed)
    reverse, second = _fill(src, tmp_path, "reverse", enclosed, _M2, _M1)

    for lay in (FIN_FILL, GATE_FILL, VIA_FILL):
        assert corners(first, lay) == corners(second, lay)
    assert [[e["layer"] for e in r["layers"]] for r in (forward, reverse)] == [
        ["10/0", "20/0", "30/0"],
        ["30/0", "20/0", "10/0"],
    ]
    counts = {e["layer"]: e["fill_shape_count"] for e in forward["layers"]}
    assert counts == {"10/0": 140, "20/0": 96, "30/0": 20}
    assert {e["layer"]: e["fill_shape_count"] for e in reverse["layers"]} == counts
    assert [e["enclosed_by"] for e in forward["layers"]] == [[], [], _REPORTED]
    assert [e["enclosed_by"] for e in reverse["layers"]] == [_REPORTED, [], []]


def test_a_group_unions_the_fill_present_in_the_input_and_the_fill_just_placed(
    tmp_path,
):
    """Fill already on the producer's fill layer (x < 10) abuts the fill the
    producer places (10 <= x < 20). The dependent's tiles cross both."""
    src = write(tmp_path / "in.gds", [(VIA_FILL, (0, 0, 10, 10))])
    producer = via_entry(fill_size_um=10, fill_gap_um=10)
    path = rules(tmp_path, producer, _dependent())
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 20, 10))

    assert corners(out, VIA_FILL) == [(0, 0, 10, 10), (10, 0, 20, 10)]
    assert corners(out, (40, 4)) == [
        (x, y, x + 2, y + 2) for x in range(0, 20, 2) for y in range(0, 10, 2)
    ]


def test_a_groups_drawn_layers_join_its_fill(tmp_path):
    src = write(
        tmp_path / "in.gds", [(VIA_FILL, (0, 0, 10, 10)), ((50, 0), (20, 0, 30, 10))]
    )
    producer = via_entry(fill_size_um=10, fill_gap_um=10)
    every = [(x, y, x + 2, y + 2) for x in range(0, 30, 2) for y in range(0, 10, 2)]
    for drawn, expected in (
        ([[50, 0]], every),
        ([], [tile for tile in every if tile[0] < 20]),
    ):
        group = {"fill_layer": list(VIA_FILL), "margin_um": 0, "drawn_layers": drawn}
        path = rules(tmp_path, producer, _dependent(group))
        out = tmp_path / "out.gds"

        run(src, path, out, extent_um=(0, 0, 30, 10))

        assert corners(out, (40, 4)) == expected


def test_abutting_pieces_of_a_group_enclose_together(tmp_path):
    """The union is shrunk as one piece: a tile straddling the seam at
    x = 9 between the input's fill and the producer's stays, where two
    pieces shrunk on their own would leave a gap."""
    src = write(tmp_path / "in.gds", [(VIA_FILL, (0, 0, 9, 10))])
    producer = via_entry(fill_size_um=[11, 10])
    dependent = _dependent({"fill_layer": list(VIA_FILL), "margin_um": 0.25})
    path = rules(tmp_path, producer, dependent)
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 20, 10))

    assert corners(out, VIA_FILL) == [(0, 0, 9, 10), (9, 0, 20, 10)]
    assert corners(out, (40, 4)) == [
        (x, y, x + 2, y + 2) for x in range(2, 17, 2) for y in (2, 4, 6)
    ]


def test_a_candidate_exactly_at_the_margin_is_kept(tmp_path):
    """A 10 x 10 um group and a 2 um margin admit tiles from 2 to 8 on each
    axis: those touching the shrunk edge are exactly at the margin."""
    src = write(tmp_path / "in.gds")
    producer = via_entry(fill_size_um=10, fill_gap_um=10)
    dependent = _dependent({"fill_layer": list(VIA_FILL), "margin_um": 2})
    path = rules(tmp_path, producer, dependent)
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 10, 10))

    assert corners(out, VIA_FILL) == [(0, 0, 10, 10)]
    assert corners(out, (40, 4)) == [
        (x, y, x + 2, y + 2) for x in (2, 4, 6) for y in (2, 4, 6)
    ]


def test_enclosure_filters_the_entrys_own_lattice_sites(tmp_path):
    """The group covers 10 <= x < 20 only. The dependent's lattice still
    starts at the boundary's corner, so its kept tiles sit at 12, 15 and 18
    rather than on a lattice restarted at the group's edge."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0, 0, 10, 10))])
    producer = via_entry(fill_size_um=5, exclude_layers=[list(NO_FILL)])
    dependent = _dependent(fill_gap_um=1)
    path = rules(tmp_path, producer, dependent)
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 20, 10))

    assert corners(out, VIA_FILL) == [
        (x, y, x + 5, y + 5) for x in (10, 15) for y in (0, 5)
    ]
    assert corners(out, (40, 4)) == [
        (x, y, x + 2, y + 2) for x in (12, 15, 18) for y in (0, 3, 6)
    ]


def test_spacing_keep_outs_and_exclusions_still_apply_to_an_enclosed_entry(tmp_path):
    """The group covers the whole extent through its drawn layer. The
    dependent's tiles still keep 1 um off its own drawn shape, stay out of
    its keep-out marker and out of an ``--exclude`` box."""
    src = write(
        tmp_path / "in.gds",
        [
            ((50, 0), (0, 0, 20, 10)),
            ((40, 0), (4, 4, 6, 6)),
            (NO_FILL, (12, 0, 14, 10)),
        ],
    )
    producer = via_entry(fill_size_um=[20, 10])
    dependent = _dependent(
        {"fill_layer": list(VIA_FILL), "margin_um": 0, "drawn_layers": [[50, 0]]},
        spacing_um=1,
        exclude_layers=[list(NO_FILL)],
    )
    path = rules(tmp_path, producer, dependent)
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 20, 10), exclude_um=[(8, 0, 10, 10)])

    assert corners(out, VIA_FILL) == []
    expected = [
        (x, y, x + 2, y + 2)
        for x in range(0, 20, 2)
        for y in range(0, 10, 2)
        if x < 8 or x >= 10
        if x < 12 or x >= 14
        if not (x < 7 and x + 2 > 3 and y < 7 and y + 2 > 3)
    ]
    assert len(expected) == 31
    assert corners(out, (40, 4)) == expected


def test_layers_must_include_every_producer_of_a_selected_entry(tmp_path):
    """A selection that leaves out a producer exits with nothing written; one
    with every producer places the dependent as the full run does, and the
    producers alone fill as they do in it."""
    src = write(tmp_path / "in.gds", [(FIN, (2, 2, 4, 4)), (GATE, (14, 14, 16, 16))])
    enclosed = dict(_VIA, enclosed_by=_ENCLOSURE)
    path = rules(tmp_path, _M1, _M2, enclosed)
    out = tmp_path / "out.gds"
    _, whole = _fill(src, tmp_path, "whole", _M1, _M2, enclosed)
    extent = (0, 0, 20, 20)

    for layers, message in (
        (
            [(30, 0)],
            "--layers omits 10/0, whose fill on 10/4 must enclose the fill "
            "of 30/0 (enclosed_by[0]); 20/0, whose fill on 20/4 must enclose "
            "the fill of 30/0 (enclosed_by[1])",
        ),
        (
            [(10, 0), (30, 0)],
            "--layers omits 20/0, whose fill on 20/4 must enclose the fill "
            "of 30/0 (enclosed_by[1])",
        ),
    ):
        with pytest.raises(FillError, match=re.escape(message)):
            run(src, path, out, extent_um=extent, layers=layers)
        assert not out.exists()

    report = run(
        src,
        path,
        tmp_path / "subset.gds",
        extent_um=extent,
        layers=[GATE, FIN, (30, 0)],
    )
    assert [e["layer"] for e in report["layers"]] == ["10/0", "20/0", "30/0"]
    for lay in (FIN_FILL, GATE_FILL, VIA_FILL):
        assert corners(tmp_path / "subset.gds", lay) == corners(whole, lay)

    report = run(src, path, tmp_path / "producers.gds", extent_um=extent, layers=[GATE])
    assert [e["layer"] for e in report["layers"]] == ["20/0"]
    assert corners(tmp_path / "producers.gds", GATE_FILL) == corners(whole, GATE_FILL)
    assert (
        fill_in(tmp_path / "producers.gds", VIA_FILL)[1].find_layer(*VIA_FILL) is None
    )
