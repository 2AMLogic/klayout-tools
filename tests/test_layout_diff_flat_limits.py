"""The flattened XOR's boolean limits in ``klt diff --flattened`` (issue #9956).

KLayout's region booleans hang at one coordinate extreme and raise past a
certain span, so every test here that reaches the engine stays inside the
limits the guard admits; the cases beyond them must never get that far.
"""

import json
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report
from klayout_tools.layout_diff_flat import _fits_boolean_limits


def _write(layout: kdb.Layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def _pair(tmp_path: Path, a: kdb.Layout, b: kdb.Layout) -> tuple[str, str]:
    return _write(a, tmp_path / "a.gds"), _write(b, tmp_path / "b.gds")


# --- geometry beyond KLayout's boolean limits ---


def _one_box(
    box: kdb.Box, *, dbu: float = 0.001, label: str | None = None, extra: bool = False
) -> kdb.Layout:
    """One box on 34/0 at ``dbu``, optionally a label on 34/10 and a 7/0 box."""
    ly = kdb.Layout()
    ly.dbu = dbu
    top = ly.create_cell("TOP")
    top.shapes(ly.layer(34, 0)).insert(box)
    if label is not None:
        top.shapes(ly.layer(34, 10)).insert(kdb.Text(label, 0, 0))
    if extra:
        top.shapes(ly.layer(7, 0)).insert(kdb.Box(5, 5, 6, 6))
    return ly


@pytest.mark.parametrize(
    ("bounds", "fits"),
    [
        # every extreme one unit inside the signed 32-bit range
        ((0, 0, 2**31 - 2, 10), True),
        ((0, 0, 2**31 - 1, 10), False),
        ((0, 0, 10, 2**31 - 1), False),
        ((-(2**31) + 1, 0, 0, 10), True),
        ((-(2**31), 0, 10, 10), False),
        ((0, -(2**31), 10, 10), False),
        # an axis may span at most 2**31 - 1 units
        ((-(2**30), 0, 2**30 - 1, 10), True),
        ((-(2**30), 0, 2**30, 10), False),
        ((0, -(2**30), 10, 2**30), False),
        ((0, 0, 2**31, 10), False),
        (None, True),
    ],
)
def test_boolean_limit_is_decided_in_integer_arithmetic(
    bounds: tuple[int, int, int, int] | None, fits: bool
) -> None:
    """No Region takes part: the engine this guards hangs on the refused boxes."""
    assert _fits_boolean_limits(bounds) is fits


def test_coordinate_beyond_the_boolean_limit_skips_xor_and_reports_the_rest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2**31 - 1 never returns from the engine: nothing may reach it."""
    at_limit = kdb.Box(0, 0, 2**31 - 1, 10)
    a, b = _pair(
        tmp_path,
        _one_box(at_limit, label="VDD", extra=True),
        _one_box(at_limit, label="VSS"),
    )
    monkeypatch.setattr(
        "klayout_tools.layout_diff_flat._merged_region",
        lambda *args: pytest.fail("the boolean engine was reached"),
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert report["dbu_equal"] is True  # ...also when the units match
    assert report["comparison_dbu_um"] == 0.001
    assert report["equivalent"] is False
    assert all(
        layer["equivalent"] is False
        and layer["xor_polygon_count"] is None
        and layer["xor_area_dbu2"] is None
        and layer["xor_area_um2"] is None
        for layer in report["layers"]
    )
    # the checks that need no boolean still run
    assert report["drawn_layers"]["only_in_a"] == [{"layer": 7, "datatype": 0}]
    assert report["bbox"]["equal"] is True
    (labels,) = report["labels"]["layers"]
    assert labels["only_in_a"] == [{"text": "VDD", "x": 0, "y": 0}]
    assert labels["only_in_b"] == [{"text": "VSS", "x": 0, "y": 0}]

    assert main(["diff", "--flattened", a, b]) == 3
    assert "xor skipped (boolean_coordinate_range)" in capsys.readouterr().out
    assert main(["diff", "--flattened", "--format", "json", a, b]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["xor_skip_reason"] == "boolean_coordinate_range"
    assert out["layers"][0]["xor_polygon_count"] is None


def test_span_beyond_the_boolean_limit_skips_xor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The issue's second case: a box more than 2**31 - 1 units wide raises."""
    a, b = _pair(
        tmp_path,
        _one_box(kdb.Box(-(2**31) + 1, -(2**31) + 1, 10, 10)),
        _one_box(kdb.Box(-(2**31) + 2, -(2**31) + 2, 11, 11)),
    )
    assert main(["diff", "--flattened", a, b]) == 3
    assert "xor skipped (boolean_coordinate_range)" in capsys.readouterr().out
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert report["bbox"]["equal"] is False  # an exact grid exists: still compared
    (layer,) = report["layers"]
    assert (layer["xor_polygon_count"], layer["xor_area_um2"]) == (None, None)


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize(
    "box",
    [
        kdb.Box(0, 0, 2**30, 10),  # resampled to 2**31
        kdb.Box(-(2**30) + 1, 0, 2**30 - 1, 10),  # a span of 2**32 - 4 once resampled
    ],
)
def test_resampled_geometry_beyond_the_limit_skips_xor_on_a_shared_grid(
    tmp_path: Path, box: kdb.Box, swapped: bool
) -> None:
    """Both inputs are checked, each with its own scale factor."""
    coarse = _one_box(box, dbu=0.001, label="NET")
    fine = _one_box(kdb.Box(0, 0, 100, 100), dbu=0.0005, label="NET")
    sides = (fine, coarse) if swapped else (coarse, fine)
    a, b = _pair(tmp_path, *sides)
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["dbu_equal"] is False
    assert report["comparison_dbu_um"] == 0.0005
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert report["layers"][0]["xor_polygon_count"] is None
    assert report["labels"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 3


@pytest.mark.parametrize(("factor_a", "factor_b"), [(1, 1), (2, 1), (5, 2)])
def test_combined_projected_span_beyond_the_limit_skips_all_xor(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    factor_a: int,
    factor_b: int,
) -> None:
    monkeypatch.setattr("klayout_tools.layout_diff_flat._BOOLEAN_SPAN_MAX", 100)
    monkeypatch.setattr(
        "klayout_tools.layout_diff_flat._merged_region",
        lambda *args: pytest.fail("the boolean engine was reached"),
    )
    # On the comparison grid the boxes span y=0..60 and y=40..102.
    a, b = _pair(
        tmp_path,
        _one_box(
            kdb.Box(0, 0, 20 // factor_a, 60 // factor_a),
            dbu=0.001 * factor_a,
            label="VDD",
            extra=True,
        ),
        _one_box(
            kdb.Box(10 // factor_b, 40 // factor_b, 30 // factor_b, 102 // factor_b),
            dbu=0.001 * factor_b,
            label="VSS",
        ),
    )

    assert main(["diff", "--flattened", "--format", "json", a, b]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "different"
    assert report["comparison_dbu_um"] == 0.001
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert [layer["layer"] for layer in report["layers"]] == [7, 34]
    for layer in report["layers"]:
        assert layer["xor_polygon_count"] is None
        assert layer["xor_area_dbu2"] is None
        assert layer["xor_area_um2"] is None
    assert report["drawn_layers"]["only_in_a"] == [{"layer": 7, "datatype": 0}]
    assert report["bbox"]["equal"] is False
    (labels,) = report["labels"]["layers"]
    assert [item["text"] for item in labels["only_in_a"]] == ["VDD"]
    assert [item["text"] for item in labels["only_in_b"]] == ["VSS"]


def test_boolean_limit_uses_grid_placement_before_snapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("klayout_tools.layout_diff_flat._BOOLEAN_SPAN_MAX", 250)
    monkeypatch.setattr(
        "klayout_tools.layout_diff_flat._merged_region",
        lambda *args: pytest.fail("the boolean engine was reached"),
    )
    coarse = _one_box(kdb.Box(0, 0, 42, 10), dbu=0.0025)
    child = coarse.cell("TOP")
    top = coarse.create_cell("ROOT")
    top.insert(
        kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(1.2, 0, False, 0, 0))
    )
    a, b = _pair(tmp_path, coarse, _one_box(kdb.Box(0, 0, 100, 10)))

    # 42 × 1.2 snaps to 50 native units, but 42 × 1.2 × 5 is 252 grid units.
    assert top.bbox().right == 50
    report = diff_report(a, b, flattened=True)
    assert report["comparison_dbu_um"] == 0.0005
    assert report["a"]["bbox_um"]["right"] == 0.126
    assert report["xor_skip_reason"] == "boolean_coordinate_range"


def test_combined_projected_span_at_the_limit_runs_xor_per_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("klayout_tools.layout_diff_flat._BOOLEAN_SPAN_MAX", 100)
    coarse = _one_box(kdb.Box(0, 0, 10, 30), dbu=0.002)
    # The combined span across all layers is 102, but layer 34 spans exactly 100.
    coarse.cell("TOP").shapes(coarse.layer(7, 0)).insert(kdb.Box(0, -1, 1, 0))
    fine = _one_box(kdb.Box(10, 40, 30, 100))
    a, b = _pair(tmp_path, fine, coarse)

    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert {layer["layer"]: layer["xor_area_dbu2"] for layer in report["layers"]} == {
        7: 4,
        34: 2000,
    }


@pytest.mark.parametrize(
    "box",
    [
        kdb.Box(-(2**31) + 1, 0, 0, 10),  # the lowest coordinate, the widest span
        kdb.Box(2**31 - 12, 0, 2**31 - 2, 10),  # the highest coordinate
        kdb.Box(-(2**30), 0, -(2**30) + 2**31 - 1, 10),  # a span of 2**31 - 1
    ],
)
def test_geometry_just_inside_the_boolean_limit_xors_as_usual(
    tmp_path: Path, box: kdb.Box
) -> None:
    at_limit = _write(_one_box(box), tmp_path / "at_limit.gds")
    same = _write(_one_box(box), tmp_path / "same.gds")
    report = diff_report(at_limit, same, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    (layer,) = report["layers"]
    assert (layer["xor_polygon_count"], layer["xor_area_dbu2"]) == (0, 0)

    moved = kdb.Box(box.left, box.bottom + 1, box.right, box.top + 1)
    bm = _write(_one_box(moved), tmp_path / "moved.gds")
    report = diff_report(at_limit, bm, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    (layer,) = report["layers"]
    assert layer["xor_polygon_count"] == 2  # a one-unit strip along top and bottom
    assert layer["xor_area_dbu2"] == 2 * box.width()
    assert main(["diff", "--flattened", at_limit, bm]) == 3


def test_resampled_geometry_just_inside_the_boolean_limit_xors_as_usual(
    tmp_path: Path,
) -> None:
    a, b = _pair(
        tmp_path,
        _one_box(kdb.Box(0, 0, 2**30 - 1, 10), dbu=0.001),
        _one_box(kdb.Box(0, 0, 2**31 - 2, 20), dbu=0.0005),
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert report["equivalent"] is True
    (layer,) = report["layers"]
    assert layer["xor_polygon_count"] == 0


def test_coordinate_that_stalls_the_engine_returns_in_a_fresh_process(
    tmp_path: Path,
) -> None:
    """End to end, under a timeout: a regressed guard hangs instead of failing."""
    at_limit = kdb.Box(0, 0, 2**31 - 1, 10)
    a, b = _pair(tmp_path, _one_box(at_limit), _one_box(at_limit))
    code = (
        "import sys\n"
        "from klayout_tools.cli import main\n"
        "raise SystemExit(main(['diff', '--flattened', '--format', 'json',\n"
        "                       *sys.argv[1:]]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, a, b], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 3, result.stderr[-2000:]
    assert json.loads(result.stdout)["xor_skip_reason"] == "boolean_coordinate_range"
