"""The native scan of integer placements in ``klt diff --flattened`` (issue #9963).

PR #9957 replaced KLayout's region scaling with a per-shape placement so that
magnified, rotated and path outlines snap on the comparison grid. That made
the common case four times slower although it needs none of it: two units
with an integer ratio and instances that only translate, turn by a multiple of
90 degrees or mirror. There KLayout's own scan is exact too, so a layer
without a path is scanned by KLayout and scaled by the whole-number factor.

A complex instance sends the whole stream to the per-shape placement, a path
sends its layer there, and so does a layer with unsafe source placements or
scaled polygon bounds. The tests spy on ``_resampled_layer`` to see which route
a layer took, and compare the two routes on the same files. Recorded timings:
``benchmarks/flattened-diff/README.md``.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.layout_diff_flat as flat
from klayout_tools._layout_diff_native import ExactLayers, exact_placement_layers
from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report

ROOT = Path(__file__).resolve().parents[1]

#: One layer sent to the per-shape placement: ``(layer index, implicit caps)``.
#: The caps are counted, not kept: their keys are shapes that die with the layout.
Placed = tuple[int, int]


def _write(layout: kdb.Layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def _array(dbu: float, side: int = 100) -> kdb.Layout:
    """The issue's fixture: a square array of one 10 nm square on a 20 nm pitch."""
    layout = kdb.Layout()
    layout.dbu = dbu
    unit = round(0.001 / dbu)
    child = layout.create_cell("UNIT")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 10 * unit, 10 * unit))
    layout.create_cell("TOP").insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(),
            kdb.Vector(20 * unit, 0),
            kdb.Vector(0, 20 * unit),
            side,
            side,
        )
    )
    return layout


def _drawing() -> kdb.Layout:
    """Boxes, polygons and labels under a mirrored child in a rotated 2 x 2 array.

    ``CHILD`` is placed by ``MID`` (mirrored, turned 270 degrees) and ``MID``
    by ``TOP`` (turned 90 degrees, four members). ``TOP`` also draws itself.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, mid, child = (layout.create_cell(name) for name in ("TOP", "MID", "CHILD"))
    squares = child.shapes(layout.layer(1, 0))
    squares.insert(kdb.Box(20, 20, 60, 60))
    squares.insert(
        kdb.Polygon(
            [
                kdb.Point(x, y)
                for x, y in [
                    (80, 20),
                    (200, 20),
                    (200, 60),
                    (120, 60),
                    (120, 160),
                    (80, 160),
                ]
            ]
        )
    )
    squares.insert(
        kdb.Polygon(
            [
                kdb.Point(x, y)
                for x, y in [(240, 20), (400, 20), (400, 180), (240, 180)]
            ],
            [
                [
                    kdb.Point(x, y)
                    for x, y in [(270, 50), (270, 150), (370, 150), (370, 50)]
                ]
            ],
        )
    )
    child.shapes(layout.layer(2, 0)).insert(kdb.Box(0, 220, 90, 290))
    child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", 10, 10))
    child.shapes(layout.layer(2, 10)).insert(kdb.Text("VDD", 30, 240))
    mid.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(3, True, 1500, -700)))
    top.insert(
        kdb.CellInstArray(
            mid.cell_index(),
            kdb.Trans(1, False, 2000, 3000),
            kdb.Vector(900, 0),
            kdb.Vector(0, 1100),
            2,
            2,
        )
    )
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(5000, 5000, 5100, 5100))
    top.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 0, 300, 40))
    return layout


def _flat_twin(layout: kdb.Layout, factor: int) -> kdb.Layout:
    """The same placed geometry, flat, in ``factor`` times as many units.

    Paths become their outlines, so the twin never draws a path.
    """
    twin = kdb.Layout()
    twin.dbu = layout.dbu / factor
    top = twin.create_cell("TOP")
    scale = kdb.ICplxTrans(factor, 0, False, 0, 0)
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        shapes = top.shapes(twin.layer(info.layer, info.datatype))
        for root in layout.top_cells():
            shapes.insert(
                kdb.Region(root.begin_shapes_rec(index)).transformed_icplx(scale)
            )
            for text in kdb.Texts(root.begin_shapes_rec(index)).each():
                shapes.insert(kdb.Text(text.string, text.x * factor, text.y * factor))
    return twin


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch) -> list[Placed]:
    """Every layer ``_scan`` sends to the per-shape placement, in order."""
    route: list[Placed] = []
    real = flat._resampled_layer

    def spy(roots: list, index: int, factor: int, caps: dict) -> tuple:
        route.append((index, len(caps)))
        return real(roots, index, factor, caps)

    monkeypatch.setattr(flat, "_resampled_layer", spy)
    return route


def _force_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flat, "exact_placement_layers", lambda layout, roots: None)


@pytest.mark.parametrize("reverse", [False, True])
def test_array_of_squares_is_scanned_by_klayout_not_shape_by_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    files = [
        _write(_array(dbu), tmp_path / f"{i}.gds")
        for i, dbu in enumerate((0.001, 0.0005))
    ]
    if reverse:
        files.reverse()
    monkeypatch.setattr(
        flat, "_resampled_layer", lambda *args: pytest.fail("per-shape placement ran")
    )
    report = diff_report(*files, flattened=True)
    assert report["equivalent"] is True
    assert report["a"]["flattened_shapes"] == report["b"]["flattened_shapes"] == 10_000
    assert report["a"]["bbox_um"] == report["b"]["bbox_um"]
    assert report["a"]["bbox_um"]["width"] == pytest.approx(1.99)
    (layer,) = report["layers"]
    assert (layer["shapes_a"], layer["shapes_b"]) == (10_000, 10_000)
    assert (layer["xor_polygon_count"], layer["xor_area_dbu2"]) == (0, 0)
    assert main(["diff", "--flattened", *files]) == 0


@pytest.mark.parametrize("dbu_b", [0.001, 0.0005], ids=["same-unit", "cross-unit"])
def test_counts_are_scoped_to_the_selected_reused_cell(
    tmp_path: Path, dbu_b: float
) -> None:
    files = [
        _write(_array(dbu, side=3), tmp_path / f"{i}.gds")
        for i, dbu in enumerate((0.001, dbu_b))
    ]
    report = diff_report(*files, flattened=True, top="UNIT")
    assert report["equivalent"] is True
    assert report["a"]["flattened_shapes"] == report["b"]["flattened_shapes"] == 1
    (layer,) = report["layers"]
    assert (layer["shapes_a"], layer["shapes_b"]) == (1, 1)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "drawing, labels",
    [
        pytest.param(lambda: _array(0.001), 0, id="array"),
        pytest.param(_drawing, 8, id="nested"),
    ],
)
def test_the_native_scan_agrees_with_the_exact_placement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    placed: list[Placed],
    reverse: bool,
    drawing: Callable[[], kdb.Layout],
    labels: int,
) -> None:
    """A fixture that qualifies gives the same report on either route."""
    layout = drawing()
    files = [
        _write(side, tmp_path / f"{i}.gds")
        for i, side in enumerate((layout, _flat_twin(layout, 2)))
    ]
    if reverse:
        files.reverse()
    report = diff_report(*files, flattened=True)
    assert placed == []  # every layer of both streams took the native scan
    assert report["equivalent"] is True
    assert report["bbox"]["equal"] is True
    assert report["labels"]["equal"] is True
    assert report["a"]["label_count"] == report["b"]["label_count"] == labels

    _force_exact(monkeypatch)
    exact = diff_report(*files, flattened=True)
    assert [index for index, _ in placed]  # the forced route did run per shape
    assert report == exact


@pytest.mark.parametrize(
    "complex",
    [
        kdb.ICplxTrans(1.2, 0, False, 0, 0),
        kdb.ICplxTrans(1, 30, False, 0, 0),
        # A GDS file reads 240 degrees back with float noise, not as 240.
        kdb.ICplxTrans(1, 239.9999999999999, False, 0, 0),
        kdb.ICplxTrans(2, 0, False, 0, 0),
    ],
    ids=["magnified", "turned-30", "turned-240-readback", "magnified-whole-number"],
)
def test_a_complex_instance_sends_every_layer_to_the_exact_placement(
    tmp_path: Path, placed: list[Placed], complex: kdb.ICplxTrans
) -> None:
    layout = _drawing()
    top = layout.cell("TOP")
    next(top.each_inst()).delete()
    top.insert(kdb.CellInstArray(layout.cell("MID").cell_index(), complex))
    assert exact_placement_layers(layout, [top]) is None

    other = _drawing()
    other.dbu = 0.0005
    files = (_write(layout, tmp_path / "a.gds"), _write(other, tmp_path / "b.gds"))
    report = diff_report(*files, flattened=True)
    # Every layer of stream a, and only those: stream b has no complex instance.
    assert [index for index, _ in placed] == layout.layer_indexes()
    assert all(caps == 0 for _, caps in placed)
    assert report["dbu_equal"] is False


def test_a_path_sends_its_own_layer_to_the_exact_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, placed: list[Placed]
) -> None:
    layout = _array(0.001)
    top = layout.cell("TOP")
    top.shapes(layout.layer(2, 0)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(300, 0)], 40, 0, 0)
    )
    top.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 500, 80, 580))
    files = (
        _write(layout, tmp_path / "a.gds"),
        _write(_flat_twin(layout, 2), tmp_path / "b.gds"),
    )
    report = diff_report(*files, flattened=True)
    # Stream a draws the path; its outline in stream b is an ordinary polygon.
    assert [index for index, _ in placed] == [layout.layer(2, 0)]
    assert report["equivalent"] is True
    assert [layer["xor_area_dbu2"] for layer in report["layers"]] == [0, 0, 0]

    _force_exact(monkeypatch)
    assert diff_report(*files, flattened=True) == report


def test_a_path_with_an_implicit_gds_cap_keeps_the_recovered_extension(
    tmp_path: Path, placed: list[Placed]
) -> None:
    """The half-width cap KLayout lost on reading is restored on the exact route.

    KLayout writes a standard square cap without its extension records and
    reads the odd width's extension back as 2 nm, not 2.5 nm.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP").shapes(layout.layer(1, 0)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(100, 0)], 5, 2, 2, False)
    )
    twin = kdb.Layout()
    twin.dbu = 0.0005
    # The path spans -2.5 nm to 102.5 nm and is 5 nm wide.
    twin.create_cell("TOP").shapes(twin.layer(1, 0)).insert(kdb.Box(-5, -5, 205, 5))
    files = (_write(layout, tmp_path / "a.gds"), _write(twin, tmp_path / "b.gds"))
    report = diff_report(*files, flattened=True)
    assert placed == [(0, 1)]  # the path's layer, with its one capped shape
    assert report["equivalent"] is True


@pytest.mark.parametrize("edge, native", [(2**31 - 1, False), (2**30 - 1, True)])
def test_scaled_bounds_beyond_32_bits_fall_back_to_the_exact_placement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    placed: list[Placed],
    edge: int,
    native: bool,
) -> None:
    """Doubled onto the 0.0005 um grid, 2**30 - 1 still fits and 2**31 - 1 does not."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, edge, 10))
    top.shapes(layout.layer(2, 0)).insert(kdb.Box(0, 0, 10, 10))
    files = (
        _write(layout, tmp_path / "a.gds"),
        _write(_array(0.0005, 2), tmp_path / "b.gds"),
    )
    report = diff_report(*files, flattened=True)
    # Only stream a's layer with the far edge changes route; stream b is native.
    assert [index for index, _ in placed] == ([] if native else [layout.layer(1, 0)])
    _force_exact(monkeypatch)
    assert diff_report(*files, flattened=True) == report


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("kind", ["label", "box"])
def test_source_placement_overflow_on_the_factor_one_side(
    tmp_path: Path, placed: list[Placed], reverse: bool, kind: str
) -> None:
    fine = kdb.Layout()
    fine.dbu = 0.0005
    child = fine.create_cell("CHILD")
    offset = 1_600_000_000
    shapes = child.shapes(fine.layer(1, 0))
    coarse = kdb.Layout()
    coarse.dbu = 0.001
    other_top = coarse.create_cell("TOP")
    other = other_top.shapes(coarse.layer(1, 0))
    child.shapes(fine.layer(2, 0)).insert(kdb.Text("SAFE", 0, 0))
    other_top.shapes(coarse.layer(2, 0)).insert(kdb.Text("SAFE", offset // 2, 0))
    if kind == "label":
        shapes.insert(kdb.Text("PIN", offset, 0))
        other.insert(kdb.Text("PIN", -(2**30), 0))
    else:
        shapes.insert(kdb.Box(offset, 0, offset + 20, 20))
        other.insert(kdb.Box(0, 0, 10, 10))
    fine.create_cell("TOP").insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(offset, 0))
    )
    files = [
        _write(fine, tmp_path / "fine.gds"),
        _write(coarse, tmp_path / "coarse.gds"),
    ]
    if reverse:
        files.reverse()
    report = diff_report(*files, flattened=True)
    side, opposite = ("b", "a") if reverse else ("a", "b")
    assert report["equivalent"] is False
    if kind == "label":
        assert report["labels"]["equal"] is False
        (layer,) = report["labels"]["layers"]
        assert layer[f"only_in_{side}"] == [{"text": "PIN", "x": 1_600_000, "y": 0}]
        assert layer[f"only_in_{opposite}"] == [
            {"text": "PIN", "x": -1_073_741.824, "y": 0}
        ]
    else:
        box = report[side]["bbox_um"]
        assert (box["left"], box["right"]) == (1_600_000, 1_600_000.01)
        assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert [index for index, _ in placed] == [fine.layer(1, 0)]


@pytest.mark.parametrize(
    "origin, parent_y", [(1_600_000_000, 0), (800_000_000, 800_000_000)]
)
def test_array_pitch_and_ancestor_translation_contribute_to_source_range(
    tmp_path: Path, placed: list[Placed], origin: int, parent_y: int
) -> None:
    fine = kdb.Layout()
    fine.dbu = 0.0005
    child = fine.create_cell("CHILD")
    index = fine.layer(1, 0)
    child.shapes(index).insert(kdb.Text("PIN", 0, 0))
    mid = fine.create_cell("MID")
    pitch = 1_000_000_000
    mid.insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(origin, 0),
            kdb.Vector(pitch, 0),
            kdb.Vector(0, 0),
            2,
            1,
        )
    )
    top = fine.create_cell("TOP")
    top.insert(kdb.CellInstArray(mid.cell_index(), kdb.Trans(1, False, 0, parent_y)))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))

    coarse = kdb.Layout()
    coarse.dbu = 0.001
    labels = coarse.create_cell("TOP").shapes(coarse.layer(1, 0))
    for y in (0, parent_y + origin, parent_y + origin + pitch):
        labels.insert(kdb.Text("PIN", 0, y // 2))
    report = diff_report(
        _write(fine, tmp_path / "array.oas"),
        _write(coarse, tmp_path / "flat.oas"),
        flattened=True,
    )
    assert report["equivalent"] is True
    assert report["a"]["label_count"] == report["b"]["label_count"] == 3
    assert [layer for layer, _ in placed] == [index]


def test_cells_outside_the_roots_do_not_decide_the_route() -> None:
    layout = _drawing()
    top = layout.cell("TOP")
    # A cell placed twice is visited once.
    top.insert(kdb.CellInstArray(layout.cell("MID").cell_index(), kdb.Trans(10, 20)))
    sibling = layout.create_cell("SIBLING")
    sibling.insert(
        kdb.CellInstArray(
            layout.cell("CHILD").cell_index(), kdb.ICplxTrans(2, 0, False, 0, 0)
        )
    )
    sibling.shapes(layout.layer(4, 0)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(10, 0)], 2)
    )
    assert exact_placement_layers(layout, [top]) == ExactLayers(set(), set())
    assert exact_placement_layers(layout, [sibling]) is None

    top.shapes(layout.layer(5, 0)).insert(kdb.Path([kdb.Point(0, 0)], 2))
    assert exact_placement_layers(layout, [top]) == ExactLayers(
        {layout.layer(5, 0)}, set()
    )
    layout.cell("MID").shapes(layout.layer(6, 0)).insert(
        kdb.Path([kdb.Point(0, 0), kdb.Point(1, 1)], 2)
    )
    assert exact_placement_layers(layout, [top]) == ExactLayers(
        {layout.layer(5, 0), layout.layer(6, 0)}, set()
    )


def test_the_native_scan_is_several_times_faster_than_the_exact_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression this issue records: a ratio, so a slow host still passes."""
    files = [
        _write(_array(dbu), tmp_path / f"{i}.gds")
        for i, dbu in enumerate((0.001, 0.0005))
    ]

    def run() -> dict:
        return diff_report(*files, flattened=True)

    assert run()["equivalent"] is True  # warm-up
    start = time.monotonic()
    run()
    native = time.monotonic() - start
    _force_exact(monkeypatch)
    start = time.monotonic()
    run()
    exact = time.monotonic() - start
    # Measured five times and more; half is a floor that still catches the regression.
    assert exact > 2 * native


def test_the_benchmark_script_reports_the_three_passes() -> None:
    script = ROOT / "scripts" / "flattened_diff_bench.py"
    result = subprocess.run(
        [sys.executable, str(script), "--side", "5", "--repeats", "1", "--json"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    measured = json.loads(result.stdout)
    assert measured["shapes_per_side"] == 25
    assert set(measured["seconds"]) == {"merge_base", "native_scan", "exact_placement"}
    assert measured["vs_merge_base"]["merge_base"] == 1.0
    assert all(seconds > 0 for seconds in measured["seconds"].values())
