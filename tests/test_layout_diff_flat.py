"""Tests for ``klt diff --flattened`` (issue #5729): hierarchy-insensitive compare."""

import json
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.layout_diff import LayoutDiffError, diff_report
from klayout_tools.layout_diff_flat import _fits_boolean_limits


def _write(layout: kdb.Layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def _layout(
    inner: str = "inner",
    *,
    moved: int = 0,
    extra_layer: bool = False,
    label: str | None = None,
    label_only: bool = False,
    dbu: float = 0.001,
    nested: bool = False,
) -> kdb.Layout:
    """The issue's reproducer: one box in a child cell, one box in TOP."""
    ly = kdb.Layout()
    ly.dbu = dbu
    top = ly.create_cell("TOP")
    child = ly.create_cell(inner)
    li = ly.layer(1, 0)
    child.shapes(li).insert(kdb.Box(0, 0, 1000 + moved, 500))
    if nested:
        mid = ly.create_cell("mid")
        mid.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(0, 0)))
        top.insert(kdb.CellInstArray(mid.cell_index(), kdb.Trans(0, 0)))
    else:
        top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(0, 0)))
    top.shapes(li).insert(kdb.Box(2000, 0, 3000, 500))
    if extra_layer:
        top.shapes(ly.layer(7, 0)).insert(kdb.Box(0, 0, 10, 10))
    if label is not None:
        top.shapes(ly.layer(1, 0)).insert(kdb.Text(label, 5, 5))
    if label_only:
        top.shapes(ly.layer(50, 0)).insert(kdb.Text("L", 0, 0))
    return ly


@pytest.fixture
def a(tmp_path: Path) -> str:
    return _write(_layout(), tmp_path / "a.gds")


def _flat(a: str, tmp_path: Path, other: kdb.Layout, **kw) -> dict:
    return diff_report(
        a, _write(other, tmp_path / "b.gds"), top="TOP", flattened=True, **kw
    )


def test_renamed_inner_cell_is_equivalent_only_when_flattened(
    tmp_path: Path, a: str
) -> None:
    b = _write(_layout("inner__core"), tmp_path / "b.gds")
    assert diff_report(a, b, top="TOP")["equivalent"] is False  # default unchanged
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is True
    (layer,) = report["layers"]
    # guard against a vacuous pass: both sides must actually have been read
    assert layer["shapes_a"] == layer["shapes_b"] == 2
    assert report["a"]["bbox_um"]["width"] == 3.0
    # an empty XOR is stated as 0, never an absent key
    assert layer["xor_polygon_count"] == 0
    assert layer["xor_area_dbu2"] == 0
    assert layer["xor_area_um2"] == 0
    assert "mode" not in diff_report(a, b, top="TOP")


def test_one_dbu_move_reports_xor(tmp_path: Path, a: str) -> None:
    report = _flat(a, tmp_path, _layout(moved=1))
    assert report["equivalent"] is False
    (layer,) = report["layers"]
    assert layer["xor_polygon_count"] == 1
    assert layer["xor_area_dbu2"] == 500
    assert layer["xor_area_um2"] == pytest.approx(500 * 0.001**2)
    assert report["bbox"]["equal"] is True


def test_layer_added_in_b_only_is_visible_as_itself(tmp_path: Path, a: str) -> None:
    report = _flat(a, tmp_path, _layout(extra_layer=True))
    assert report["equivalent"] is False
    assert report["drawn_layers"]["only_in_b"] == [{"layer": 7, "datatype": 0}]
    assert report["drawn_layers"]["only_in_a"] == []
    shared = [e for e in report["layers"] if (e["layer"], e["datatype"]) == (1, 0)]
    assert shared[0]["xor_polygon_count"] == 0  # the XOR alone cannot see it
    # symmetric: the layer is also caught when only A drew it
    swapped = diff_report(
        _write(_layout(extra_layer=True), tmp_path / "c.gds"),
        a,
        top="TOP",
        flattened=True,
    )
    assert swapped["drawn_layers"]["only_in_a"] == [{"layer": 7, "datatype": 0}]


def test_label_change_detected_outside_the_polygon_xor(tmp_path: Path) -> None:
    a = _write(_layout(label="VDD"), tmp_path / "a.gds")
    report = _flat(a, tmp_path, _layout(label="VSS"))
    assert report["equivalent"] is False
    assert report["layers"][0]["xor_polygon_count"] == 0
    assert report["drawn_layers"]["equal"] is True
    (layer,) = report["labels"]["layers"]
    assert (layer["layer"], layer["texttype"]) == (1, 0)
    assert layer["only_in_a"][0]["text"] == "VDD"
    assert layer["only_in_b"][0]["text"] == "VSS"


def test_label_in_transformed_child_equals_flat_label(tmp_path: Path) -> None:
    """Label comparison is hierarchy-insensitive, like the polygon XOR."""
    nested = kdb.Layout()
    top = nested.create_cell("TOP")
    child = nested.create_cell("C")
    child.shapes(nested.layer(1, 0)).insert(kdb.Text("VDD", 5, 5))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(2000, 1000)))
    flat = kdb.Layout()
    flat.create_cell("TOP").shapes(flat.layer(1, 0)).insert(kdb.Text("VDD", 2005, 1005))
    a = _write(nested, tmp_path / "nested.gds")
    report = _flat(a, tmp_path, flat)
    assert report["equivalent"] is True
    assert "labels" not in report or not report["labels"]["layers"]
    # guard against a vacuous pass: moving the flat label must be seen
    flat_off = kdb.Layout()
    flat_off.create_cell("TOP").shapes(flat_off.layer(1, 0)).insert(
        kdb.Text("VDD", 2006, 1005)
    )
    assert _flat(a, tmp_path, flat_off)["equivalent"] is False


@pytest.mark.parametrize("tabbed", ["A\tB", "\tX", "X\t", "\t", "A\t\tB"])
def test_tab_in_label_is_a_difference_entry_not_a_crash(
    tmp_path: Path, tabbed: str
) -> None:
    a = _write(_layout(label=tabbed), tmp_path / "a.gds")
    report = _flat(a, tmp_path, _layout(label="C"))
    assert report["equivalent"] is False
    (layer,) = report["labels"]["layers"]
    assert layer["only_in_a"] == [{"text": tabbed, "x": 5, "y": 5}]
    assert layer["only_in_b"] == [{"text": "C", "x": 5, "y": 5}]


def test_label_only_pair_not_in_drawn_set(tmp_path: Path, a: str) -> None:
    report = _flat(a, tmp_path, _layout(label_only=True))
    assert report["drawn_layers"] == {"equal": True, "only_in_a": [], "only_in_b": []}
    assert report["b"]["drawn_layers"] == [{"layer": 1, "datatype": 0}]
    assert report["equivalent"] is False  # ...but the label itself differs
    assert report["labels"]["layers"][0]["layer"] == 50


def test_repartitioned_hierarchy_is_equivalent(tmp_path: Path, a: str) -> None:
    assert _flat(a, tmp_path, _layout("deep", nested=True))["equivalent"] is True
    # a 2-copy array equals two explicit placements
    arr = kdb.Layout()
    top = arr.create_cell("TOP")
    sub = arr.create_cell("S")
    sub.shapes(arr.layer(1, 0)).insert(kdb.Box(0, 0, 100, 100))
    top.insert(
        kdb.CellInstArray(
            sub.cell_index(),
            kdb.Trans(0, 0),
            kdb.Vector(500, 0),
            kdb.Vector(0, 500),
            2,
            1,
        )
    )
    pair = kdb.Layout()
    top = pair.create_cell("TOP")
    for x in (0, 500):
        top.shapes(pair.layer(1, 0)).insert(kdb.Box(x, 0, x + 100, 100))
    pa = _write(arr, tmp_path / "arr.gds")
    assert _flat(pa, tmp_path, pair)["equivalent"] is True


def test_empty_streams_are_equivalent(tmp_path: Path) -> None:
    empty = kdb.Layout()
    empty.create_cell("TOP")
    a = _write(empty, tmp_path / "e.gds")
    report = _flat(a, tmp_path, empty)
    assert report["equivalent"] is True
    assert report["layers"] == []


def _physical(dbu: float, *, box_dx: float = 0.0, label_dx: float = 0.0) -> kdb.Layout:
    """Issue #9949's fixture: three boxes and one label at micron coordinates."""
    ly = kdb.Layout()
    ly.dbu = dbu
    top = ly.create_cell("TOP")
    for x in (0.0, 2.0, 4.0):
        top.shapes(ly.layer(34, 0)).insert(
            kdb.DBox(x + 0.13 + box_dx, 0.27, x + 1.07 + box_dx, 0.61).to_itype(dbu)
        )
    top.shapes(ly.layer(34, 10)).insert(
        kdb.DText("NET", 1.37 + label_dx, 0.51).to_itype(dbu)
    )
    return ly


def _pair(tmp_path: Path, a: kdb.Layout, b: kdb.Layout) -> tuple[str, str]:
    return _write(a, tmp_path / "a.gds"), _write(b, tmp_path / "b.gds")


def test_non_integer_dbu_ratio_is_different_with_null_xor(
    tmp_path: Path, a: str
) -> None:
    report = _flat(a, tmp_path, _layout(dbu=0.0025))
    assert report["equivalent"] is False
    assert report["dbu_equal"] is False
    assert report["layers"][0]["xor_polygon_count"] is None
    assert report["xor_skip_reason"] == "non_integer_dbu_ratio"
    assert report["comparison_dbu_um"] is None


def test_same_integers_on_integer_related_grid_are_physically_different(
    tmp_path: Path, a: str
) -> None:
    """Resampling equates micron geometry, never raw integers."""
    report = _flat(a, tmp_path, _layout(dbu=0.002))
    assert report["equivalent"] is False
    assert report["comparison_dbu_um"] == 0.001
    (layer,) = report["layers"]
    assert layer["xor_area_um2"] == pytest.approx(4.0)  # on the finer 0.001 um grid


@pytest.mark.parametrize("dbu_a, dbu_b", [(0.001, 0.0005), (0.0005, 0.001)])
def test_equal_micron_geometry_on_integer_related_grids_is_equivalent(
    tmp_path: Path, dbu_a: float, dbu_b: float
) -> None:
    a, b = _pair(tmp_path, _physical(dbu_a), _physical(dbu_b))
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is True
    assert report["dbu_equal"] is False
    assert report["comparison_dbu_um"] == 0.0005
    assert report["xor_skip_reason"] is None
    (layer,) = report["layers"]
    assert (
        layer["xor_polygon_count"],
        layer["xor_area_dbu2"],
        layer["xor_area_um2"],
    ) == (
        0,
        0,
        0,
    )
    assert report["bbox"]["equal"] is True
    assert report["labels"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 0
    strict = diff_report(a, b, top="TOP")  # the default mode still reports the unit
    assert strict["equivalent"] is False
    assert strict["dbu_equal"] is False


def test_change_on_integer_related_grids_is_different_on_the_finer_grid(
    tmp_path: Path,
) -> None:
    a, b = _pair(
        tmp_path, _physical(0.001), _physical(0.0005, box_dx=0.01, label_dx=0.01)
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is False
    assert main(["diff", "--flattened", a, b]) == 3
    (layer,) = report["layers"]
    # each of the three boxes moves 0.01 um: two 0.01 x 0.34 um strips apiece
    assert layer["xor_area_um2"] == pytest.approx(0.0204)
    assert layer["xor_area_um2"] == pytest.approx(layer["xor_area_dbu2"] * 0.0005**2)
    assert layer["xor_area_um2"] != pytest.approx(layer["xor_area_dbu2"] * 0.001**2)
    (labels,) = report["labels"]["layers"]
    assert labels["only_in_a"] == [{"text": "NET", "x": 1.37, "y": 0.51}]
    assert labels["only_in_b"] == [{"text": "NET", "x": 1.38, "y": 0.51}]


def test_non_integer_dbu_ratio_skips_xor_but_compares_labels_in_microns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = _pair(tmp_path, _physical(0.001), _physical(0.0025))
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is False
    assert report["comparison_dbu_um"] is None
    assert report["xor_skip_reason"] == "non_integer_dbu_ratio"
    assert report["layers"][0]["xor_polygon_count"] is None
    assert report["bbox"]["equal"] is False
    assert report["labels"]["equal"] is True  # the same micron position
    assert main(["diff", "--flattened", a, b]) == 3
    assert "xor skipped" in capsys.readouterr().out

    moved = _write(_physical(0.0025, label_dx=0.01), tmp_path / "moved.gds")
    report = diff_report(a, moved, top="TOP", flattened=True)
    (labels,) = report["labels"]["layers"]
    assert labels["only_in_a"] == [{"text": "NET", "x": 1.37, "y": 0.51}]
    assert labels["only_in_b"] == [{"text": "NET", "x": 1.38, "y": 0.51}]


def test_max_items_truncates_but_counts_stay_exact(tmp_path: Path) -> None:
    def many(offset: int) -> kdb.Layout:
        ly = kdb.Layout()
        top = ly.create_cell("TOP")
        for layer in range(1, 6):
            top.shapes(ly.layer(layer, 0)).insert(kdb.Box(0, 0, 10 + offset, 10))
        return ly

    a = _write(many(0), tmp_path / "a.gds")
    report = _flat(a, tmp_path, many(5), max_items=2)
    assert report["different_layer_count"] == 5
    assert report["layer_count"] == 5
    assert len(report["layers"]) == 2
    assert report["truncated"] is True


def test_unknown_top_is_an_error(a: str) -> None:
    with pytest.raises(LayoutDiffError, match="top cell not found"):
        diff_report(a, a, top="NOPE", flattened=True)


def test_cli_exit_codes_and_envelope(
    tmp_path: Path, a: str, capsys: pytest.CaptureFixture[str]
) -> None:
    renamed = _write(_layout("inner__core"), tmp_path / "r.gds")
    assert main(["diff", a, renamed, "--top", "TOP"]) == 3
    capsys.readouterr()
    assert (
        main(["diff", a, renamed, "--top", "TOP", "--flattened", "--format", "json"])
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["schema_version"] == 1 and out["mode"] == "flattened"

    moved = _write(_layout(moved=1), tmp_path / "m.gds")
    assert main(["diff", a, moved, "--top", "TOP", "--flattened"]) == 3
    assert "status: different (flattened)" in capsys.readouterr().out

    assert main(["diff", a, a, "--top", "NOPE", "--flattened", "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["command"] == "diff"


# --- issue #9956: geometry beyond KLayout's boolean limits -------------------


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
    ("box", "factor", "fits"),
    [
        # every extreme one unit inside the signed 32-bit range
        (kdb.Box(0, 0, 2**31 - 2, 10), 1, True),
        (kdb.Box(0, 0, 2**31 - 1, 10), 1, False),
        (kdb.Box(0, 0, 10, 2**31 - 1), 1, False),
        (kdb.Box(-(2**31) + 1, 0, 0, 10), 1, True),
        (kdb.Box(-(2**31), 0, 10, 10), 1, False),
        (kdb.Box(0, -(2**31), 10, 10), 1, False),
        # an axis may span at most 2**31 - 1 units
        (kdb.Box(-(2**30), 0, -(2**30) + 2**31 - 1, 10), 1, True),
        (kdb.Box(-(2**30), 0, -(2**30) + 2**31, 10), 1, False),
        (kdb.Box(0, -(2**30), 10, -(2**30) + 2**31), 1, False),
        # the same geometry once resampled by a factor of 2
        (kdb.Box(0, 0, 2**30 - 1, 10), 2, True),
        (kdb.Box(0, 0, 2**30, 10), 2, False),
        (kdb.Box(-(2**30) + 1, 0, 2**30 - 1, 10), 1, True),
        (kdb.Box(-(2**30) + 1, 0, 2**30 - 1, 10), 2, False),
        (kdb.Box(), 1, True),
    ],
)
def test_boolean_limit_is_decided_in_integer_arithmetic(
    box: kdb.Box, factor: int, fits: bool
) -> None:
    """No Region takes part: the engine this guards hangs on the refused boxes."""
    assert _fits_boolean_limits(box, factor) is fits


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
        "klayout_tools.layout_diff_flat._on_grid",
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
