"""``klt fill --rules``: each layer's fill layer, spacing, keep-out layers,
rectangle and alignment grid, and the report (issue #10983). The process is
invented (``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json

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
    gate_entry,
    region,
    rules,
    run,
    window,
    write,
)
from klayout_tools.cli import main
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
