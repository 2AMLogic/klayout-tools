"""Mixed-cell row checks on GDS streams, including nested and array placements."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.array_check import ArrayCheckError, run_array_check
from klayout_tools.cli import main

NAMES = ["R5.0", "R7.685", "R27"]


def _layout(names=NAMES):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("stack")
    for i, name in enumerate(dict.fromkeys(names)):
        unit = layout.create_cell(name)
        length = (5000, 7685, 27000)[i % 3]
        unit.shapes(layout.layer(66, 13)).insert(kdb.Box(i * 300, -100, length, 1400))
    return layout, top


def _write(path, names=NAMES, *, step=-3600, axis="y", dx=0, dy=0, transforms=None):
    layout, top = _layout(names)
    for i, name in enumerate(names):
        x, y = (step * i, 0) if axis == "x" else (0, step * i)
        if i == 1:
            x, y = x + dx, y + dy
        mag, angle, mirror = transforms[i] if transforms else (1, 0, False)
        trans = kdb.ICplxTrans(mag, angle, mirror, x, y)
        top.insert(kdb.CellInstArray(layout.cell(name).cell_index(), trans))
    layout.write(str(path))


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("step", [-3600, 3600])
@pytest.mark.parametrize("cells", [NAMES, ["DUM", "R1", "R2", "DUM"]])
def test_row_follows_origins_in_declared_order(tmp_path, axis, step, cells):
    path = tmp_path / "row.gds"
    _write(path, cells, step=step, axis=axis)
    report = run_array_check(
        str(path), top="stack", cells=cells, pitch_um=3.6, direction=axis
    )
    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["cells"] == cells and report["orientation"] == "r0"
    assert report["lanes"] is None and report["schema_version"] == 2
    assert report["provenance"]["input"]["role"] == "layout"


@pytest.mark.parametrize("transform", [(1, 90, False), (1, 0, True), (2, 0, False)])
def test_row_orientation(tmp_path, transform):
    path = tmp_path / "row.gds"
    _write(path, transforms=[transform] * 3)
    kwargs = dict(cells=NAMES, pitch_um=3.6, direction="y")
    assert run_array_check(str(path), orientation="same", **kwargs)["status"] == "clean"
    violations = run_array_check(str(path), **kwargs)["violations"]
    assert len(violations) == 3
    assert all(v["kind"] == "orientation" and v["expected"] == "r0" for v in violations)
    _write(path, transforms=[transform, (1, 270, False), transform])
    (finding,) = run_array_check(str(path), orientation="same", **kwargs)["violations"]
    assert (
        finding["kind"] == "orientation" and finding["measured"] != finding["expected"]
    )


def test_row_measurements_and_inclusive_tolerance(tmp_path):
    path = tmp_path / "row.gds"
    _write(path, dx=-4, dy=4)
    kwargs = dict(cells=NAMES, pitch_um=3.6, direction="y")
    findings = run_array_check(str(path), **kwargs)["violations"]
    assert sorted(
        (v["kind"], v["measured_um"], v["expected_um"]) for v in findings
    ) == [("axis", -0.004, 0.0), ("pitch", 3.596, 3.6), ("pitch", 3.604, 3.6)]
    assert run_array_check(str(path), tolerance_um=0.004, **kwargs)["status"] == "clean"
    assert (
        run_array_check(str(path), tolerance_um=0.0039, **kwargs)["status"]
        == "violated"
    )


def _coarse_grid_row(path, *, b_at=(40, 0)):
    """Write A at the origin and B at ``b_at`` on a 0.025 um grid (40 = 1 um)."""
    layout = kdb.Layout()
    layout.dbu = 0.025
    top = layout.create_cell("top")
    for name, origin in (("A", (0, 0)), ("B", b_at)):
        unit = layout.create_cell(name)
        unit.shapes(layout.layer(66, 13)).insert(kdb.Box(0, 0, 10, 10))
        top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(*origin)))
    layout.write(str(path))


# A GDS stores its unit as a float pair and reads 0.025 back as
# 0.024999999999999998, which once skewed every distance by one ulp. The same
# layout as OASIS reads back exactly, so both formats must agree.
@pytest.mark.parametrize("suffix", ["gds", "oas"])
@pytest.mark.parametrize(
    "pitch_um, tolerance_um, clean",
    [
        (1.0, 0.0, True),  # exact pitch, no tolerance
        (1.025, 0.025, True),  # inclusive upper boundary
        (0.975, 0.025, True),  # inclusive lower boundary
        (1.025, 0.0249, False),  # just beyond the boundary
        (0.975, 0.0249, False),
        (1.01, 0.01, True),  # sub-grid pitch and tolerance are preserved
        (1.01, 0.0099, False),
    ],
)
def test_row_pitch_is_exact_on_a_coarse_stream_grid(
    tmp_path, suffix, pitch_um, tolerance_um, clean
):
    path = tmp_path / f"row.{suffix}"
    _coarse_grid_row(path)
    report = run_array_check(
        str(path),
        top="top",
        cells=["A", "B"],
        pitch_um=pitch_um,
        tolerance_um=tolerance_um,
        direction="x",
    )
    assert (report["status"] == "clean") is clean
    if not clean:
        (finding,) = report["violations"]
        assert (finding["kind"], finding["measured_um"]) == ("pitch", 1.0)
        assert finding["expected_um"] == pitch_um


@pytest.mark.parametrize("suffix", ["gds", "oas"])
@pytest.mark.parametrize(
    "tolerance_um, clean", [(0.025, True), (0.0249, False), (0.0, False)]
)
def test_row_axis_offset_is_exact_on_a_coarse_stream_grid(
    tmp_path, suffix, tolerance_um, clean
):
    path = tmp_path / f"row.{suffix}"
    _coarse_grid_row(path, b_at=(40, 1))  # one grid step (0.025 um) off axis
    report = run_array_check(
        str(path),
        top="top",
        cells=["A", "B"],
        pitch_um=1.0,
        tolerance_um=tolerance_um,
        direction="x",
    )
    assert (report["status"] == "clean") is clean
    if not clean:
        (finding,) = report["violations"]
        assert (finding["kind"], finding["measured_um"]) == ("axis", 0.025)


def test_row_order_and_multiplicity(tmp_path):
    path = tmp_path / "row.gds"
    cells = ["DUM", "R1", "R2", "DUM"]
    kwargs = dict(cells=cells, pitch_um=3.6, direction="y")
    _write(path, ["R1", "DUM", "R2", "DUM"])
    findings = run_array_check(str(path), **kwargs)["violations"]
    assert {(v["kind"], v["measured"], v["expected"]) for v in findings} == {
        ("order", "R1", "DUM"),
        ("order", "DUM", "R1"),
    }
    assert findings == run_array_check(str(path), **kwargs)["violations"]
    for actual, n in [(cells[:-1], 1), ([*cells, "DUM"], 3)]:
        _write(path, actual)
        (finding,) = run_array_check(str(path), **kwargs)["violations"]
        assert (finding["kind"], finding["measured"], finding["expected"]) == (
            "count",
            n,
            2,
        )


def test_row_cannot_fold_back_even_with_a_large_tolerance(tmp_path):
    path = tmp_path / "fold.gds"
    # A at 0, B at pitch, C back at 0: each advance has the right magnitude.
    _write(path, ["A", "C", "B"], axis="x", step=3600, dx=-3600)
    report = run_array_check(
        str(path), cells=["A", "B", "C"], pitch_um=7.2, tolerance_um=7.2
    )
    assert report["status"] == "violated"
    assert {v["kind"] for v in report["violations"]} == {"order", "pitch"}


def test_nested_array_and_empty_marker(tmp_path):
    layout, top = _layout(["B"])
    mark = layout.create_cell("A")
    group = layout.create_cell("group")
    group.insert(
        kdb.CellInstArray(
            mark.cell_index(), kdb.Trans(), kdb.Vector(1000, 0), kdb.Vector(0, 0), 2, 1
        )
    )
    group.insert(kdb.CellInstArray(layout.cell("B").cell_index(), kdb.Trans(2000, 0)))
    top.insert(
        kdb.CellInstArray(group.cell_index(), kdb.ICplxTrans(2, 90, True, 8000, 4000))
    )
    path = tmp_path / "row.gds"
    layout.write(str(path))
    kwargs = dict(cells=["A", "A", "B"], direction="y", pitch_um=2)
    assert run_array_check(str(path), orientation="same", **kwargs)["status"] == "clean"
    findings = run_array_check(str(path), **kwargs)["violations"]
    assert len(findings) == 3
    assert [
        (v["bbox"]["left"], v["bbox"]["bottom"])
        for v in findings
        if v["bbox"]["width"] == 0
    ] == [(8.0, 4.0), (8.0, 6.0)]


def test_equivalent_nested_orientations(tmp_path):
    layout, top = _layout(["A", "B"])
    group = layout.create_cell("group")
    rotate_45 = kdb.ICplxTrans(1, 45, False, 0, 0)
    top.insert(kdb.CellInstArray(group.cell_index(), rotate_45))
    group.insert(kdb.CellInstArray(layout.cell("A").cell_index(), rotate_45))
    top.insert(
        kdb.CellInstArray(layout.cell("B").cell_index(), kdb.Trans(1, False, 1000, 0))
    )
    path = tmp_path / "row.gds"
    layout.write(str(path))
    report = run_array_check(
        str(path), cells=["A", "B"], pitch_um=1, orientation="same"
    )
    assert report["status"] == "clean"


def test_row_counts_per_active_top(tmp_path):
    layout, top = _layout(["A", "B", "C"])
    other = layout.create_cell("other")
    layout.create_cell("unrelated")
    top.insert(kdb.CellInstArray(layout.cell("A").cell_index(), kdb.Trans()))
    for i, name in enumerate(["B", "C"]):
        other.insert(
            kdb.CellInstArray(layout.cell(name).cell_index(), kdb.Trans(1000 * i, 0))
        )
    path = tmp_path / "tops.gds"
    layout.write(str(path))
    kwargs = dict(cells=["A", "B", "C"], pitch_um=1)
    findings = run_array_check(str(path), **kwargs)["violations"]
    assert [(v["cell"], v["kind"], v["measured"]) for v in findings] == [
        ("other", "count", 0),
        ("stack", "count", 0),
        ("stack", "count", 0),
    ]
    with pytest.raises(ArrayCheckError, match="no placement"):
        run_array_check(str(path), top="stack", **kwargs)


@pytest.mark.parametrize(
    "flags",
    [
        ["--cells", "R27"],
        ["--cells", "R27", "--pitch", "0"],
        ["--cell", "R27", "--cells", "R27", "--pitch", "3"],
        ["--cells", "R27", "--pitch", "3", "--count", "1"],
        ["--cell", "R27", "--pitch", "3", "--count", "1", "--orientation", "same"],
        ["--cells", "", "--pitch", "3"],
        ["--cells", "R27, ,R27", "--pitch", "3"],
        ["--cells", "unknown", "--pitch", "3"],
        ["--cells", "R27", "--pitch", "3", "--top", "R27"],
    ],
)
def test_invalid_row_request(tmp_path, capsys, flags):
    path = tmp_path / "row.gds"
    _write(path)
    assert main(["array-check", str(path), "--format", "json", *flags]) == 1
    assert json.loads(capsys.readouterr().err)["error"]


@pytest.mark.parametrize(
    "options, flag",
    [
        ({"cells": []}, "--cells"),
        ({"orientation": "any"}, "--orientation"),
        ({"direction": "z"}, "--direction"),
    ],
)
def test_library_validates_row_before_reading_layout(options, flag):
    kwargs = {"cells": NAMES, "pitch_um": 1, **options}
    with pytest.raises(ArrayCheckError, match=flag):
        run_array_check("unread.gds", **kwargs)


def test_cli_row_and_symmetry(tmp_path, capsys):
    path = tmp_path / "row.gds"
    _write(path)
    argv = [
        "array-check",
        str(path),
        "--cells",
        "R5.0",
        "--cells",
        " R7.685,R27 ",
        "--direction",
        "y",
        "--top",
        "stack",
        "--pitch",
        "3.6",
    ]
    assert main([*argv, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["cells"] == NAMES and report["orientation"] == "r0"
    _write(path, dx=120)
    assert main(argv) == 3
    output = capsys.readouterr().out
    assert (
        'orientation: "r0"' in output and 'cells: ["R5.0", "R7.685", "R27"]' in output
    )
    assert "row" in output and "axis" in output
    assert (
        main(
            [
                *argv,
                "--layers",
                "[[66,13]]",
                "--mirror-axis",
                "x",
                "--at",
                "0",
                "--format",
                "json",
            ]
        )
        == 3
    )
    report = json.loads(capsys.readouterr().out)
    assert {(v["check"], v["rule"]) for v in report["violations"]} == {
        ("row", "array.row"),
        ("symmetry", "array.symmetry_residual"),
    }
