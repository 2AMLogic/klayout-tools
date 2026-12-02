"""``klt render --no-labels`` / ``--fit geometry`` (issue #8729).

The published overview of a pad-ring die was dominated by overprinted label
text, and KLayout's whole-layout fit counts every text anchor, so one label
far from the geometry shrinks the drawing in the frame. These tests pin the
measured controls from the issue on a small hierarchical layout: 100 x 50 um
of geometry plus a child-cell label anchored at (900, 900) um.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report
from klayout_tools.render_fit import geometry_dbox

#: `zoom_box()` snaps to whole pixels; 1 um is far below any effect asserted.
_TOL_UM = 0.5


def _write_far_label(tmp_path: Path, *, arrayed: bool = False) -> Path:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    label = layout.create_cell("LABEL")
    metal = layout.layer(1, 0)
    text = layout.layer(2, 0)
    if arrayed:
        # 10 x 10 um tiles in a 10 x 5 array: the same 100 x 50 um extent,
        # reached only through the array's corner placements.
        child.shapes(metal).insert(kdb.DBox(0, 0, 10, 10))
        top.insert(
            kdb.DCellInstArray(
                child.cell_index(),
                kdb.DTrans(),
                kdb.DVector(10, 0),
                kdb.DVector(0, 10),
                10,
                5,
            )
        )
    else:
        child.shapes(metal).insert(kdb.DBox(0, 0, 100, 50))
        top.insert(kdb.DCellInstArray(child.cell_index(), kdb.DTrans()))
    label.shapes(text).insert(kdb.DText("FARLABEL", 900, 900))
    top.insert(kdb.DCellInstArray(label.cell_index(), kdb.DTrans()))
    path = tmp_path / "far_label.gds"
    layout.write(str(path))
    return path


def _width(extent: dict) -> float:
    return extent["right"] - extent["left"]


def _digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_defaults_are_unchanged(tmp_path):
    path = _write_far_label(tmp_path)

    report = render_report(str(path), output_dir=str(tmp_path / "out"))

    assert report["labels"] is True
    assert report["fit"] == "layout"
    # The whole-layout fit reaches the far label anchor.
    assert report["actual_extent"]["top"] > 900


def test_hiding_labels_alone_keeps_the_text_stretched_frame(tmp_path):
    """The issue's control: labels off without a geometry fit still leaves a
    ~1,260 um-wide viewport, because the anchor is in the cell bbox."""
    path = _write_far_label(tmp_path)

    report = render_report(str(path), output_dir=str(tmp_path / "out"), labels=False)

    assert report["labels"] is False
    assert _width(report["actual_extent"]) > 1000


@pytest.mark.parametrize("arrayed", [False, True])
def test_geometry_fit_frames_the_drawn_shapes_at_4_3(tmp_path, arrayed):
    path = _write_far_label(tmp_path, arrayed=arrayed)

    report = render_report(
        str(path), output_dir=str(tmp_path / "out"), labels=False, fit="geometry"
    )

    assert report["fit"] == "geometry"
    # 100 x 50 um padded to the 1024 x 768 canvas: 100 x 75 um, centred.
    assert report["actual_extent"] == pytest.approx(
        {"left": 0.0, "bottom": -12.5, "right": 100.0, "top": 62.5}, abs=_TOL_UM
    )


def test_label_visibility_changes_the_image(tmp_path):
    path = _write_far_label(tmp_path)

    shown = render_report(str(path), output_dir=str(tmp_path / "on"), fit="geometry")
    hidden = render_report(
        str(path), output_dir=str(tmp_path / "off"), labels=False, fit="geometry"
    )

    assert shown["actual_extent"] == hidden["actual_extent"]
    # The label sits outside this frame; draw one inside it to see the toggle.
    layout = kdb.Layout()
    layout.read(str(path))
    layout.top_cell().shapes(layout.layer(2, 0)).insert(kdb.DText("IN", 50, 25))
    inside = tmp_path / "inside.gds"
    layout.write(str(inside))
    shown = render_report(str(inside), output_dir=str(tmp_path / "on2"), fit="geometry")
    hidden = render_report(
        str(inside), output_dir=str(tmp_path / "off2"), labels=False, fit="geometry"
    )
    assert _digest(shown["overview"]) != _digest(hidden["overview"])


def _write_rotated_sparse(
    tmp_path: Path, angle: float, mag: float, arrayed: bool
) -> tuple[Path, tuple[float, float, float, float]]:
    """Two 1 x 1 um squares 100 um apart on the diagonal of a child cell,
    placed at ``angle``: the rotated cell box's empty corners must not count.
    Returns the GDS path and the flattened non-text geometry bounds."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell("C")
    metal = layout.layer(68, 20)
    child.shapes(metal).insert(kdb.DBox(0, 0, 1, 1))
    child.shapes(metal).insert(kdb.DBox(100, 100, 101, 101))
    trans = kdb.DCplxTrans(mag, angle, False, 0, 0)
    if arrayed:
        top.insert(
            kdb.DCellInstArray(
                child.cell_index(),
                trans,
                kdb.DVector(300, 0),
                kdb.DVector(0, 300),
                3,
                2,
            )
        )
    else:
        top.insert(kdb.DCellInstArray(child.cell_index(), trans))
    top.shapes(metal).insert(kdb.DText("far", 900, 900))
    path = tmp_path / "rotated.gds"
    layout.write(str(path))

    flat = kdb.Layout()
    flat.read(str(path))
    cell = flat.top_cell()
    cell.flatten(True)
    box = kdb.Box()
    for layer_index in flat.layer_indexes():
        for shape in cell.shapes(layer_index).each(kdb.Shapes.SAll - kdb.Shapes.STexts):
            box += shape.bbox()
    dbox = box.to_dtype(flat.dbu)
    return path, (dbox.left, dbox.bottom, dbox.right, dbox.top)


@pytest.mark.parametrize(
    ("angle", "mag", "arrayed"),
    [
        (-45.0, 1.0, False),
        (30.0, 2.0, False),
        (-45.0, 1.0, True),
        # Orthogonal controls: the fast box-transform path.
        (90.0, 1.0, False),
        (90.0, 1.0, True),
    ],
)
def test_geometry_fit_is_exact_at_any_rotation(tmp_path, angle, mag, arrayed):
    """``--fit geometry`` frames the flattened non-text geometry exactly: it
    matches an explicit ``--bbox`` crop of those bounds, at non-orthogonal
    angles as well as 0/90 degrees (PR #8732 review)."""
    path, bounds = _write_rotated_sparse(tmp_path, angle, mag, arrayed)

    fitted = render_report(
        str(path), output_dir=str(tmp_path / "fit"), labels=False, fit="geometry"
    )
    cropped = render_report(
        str(path), output_dir=str(tmp_path / "crop"), labels=False, bbox=bounds
    )

    assert fitted["actual_extent"] == pytest.approx(
        cropped["actual_extent"], abs=_TOL_UM
    )


def test_repeated_rotated_placements_reuse_one_exact_measurement():
    """Non-orthogonal placements sharing a rotation are measured once and
    shifted per placement (PR #8732 review): the cached result must still
    match the flattened geometry for placements at different offsets, and a
    mirrored placement at the same angle must not reuse the unmirrored one."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    child = layout.create_cell("C")
    metal = layout.layer(68, 20)
    child.shapes(metal).insert(kdb.DBox(0, 0, 1, 1))
    child.shapes(metal).insert(kdb.DBox(100, 100, 101, 101))
    child.shapes(metal).insert(kdb.DBox(100, 0, 101, 1))
    for x, y, mirror in ((0, 0, False), (-400, 250, False), (350, -120, True)):
        top.insert(
            kdb.DCellInstArray(
                child.cell_index(), kdb.DCplxTrans(1.0, 30.0, mirror, x, y)
            )
        )
    top.shapes(metal).insert(kdb.DText("far", 900, 900))

    class _CellView:
        cell = top

        def layout(self):
            return layout

    got = geometry_dbox(_CellView())

    top.flatten(True)
    flat = kdb.Box()
    for shape in top.shapes(metal).each(kdb.Shapes.SAll - kdb.Shapes.STexts):
        flat += shape.bbox()
    want = flat.to_dtype(layout.dbu)
    assert (got.left, got.bottom, got.right, got.top) == pytest.approx(
        (want.left, want.bottom, want.right, want.top), abs=0.002
    )


def test_explicit_crop_wins_over_the_geometry_fit(tmp_path):
    """With labels hidden, the requested viewport and the reported
    ``actual_extent`` agree (a 4:3 request on a 4:3 canvas needs no pad)."""
    path = _write_far_label(tmp_path)
    window = (20.0, 10.0, 60.0, 40.0)

    report = render_report(
        str(path),
        output_dir=str(tmp_path / "out"),
        labels=False,
        fit="geometry",
        bbox=window,
    )

    assert report["requested_bbox"] == {
        "left": 20.0,
        "bottom": 10.0,
        "right": 60.0,
        "top": 40.0,
    }
    assert report["actual_extent"] == pytest.approx(
        report["requested_bbox"], abs=_TOL_UM
    )


def test_text_only_layout_falls_back_to_the_layout_fit(tmp_path):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(2, 0)).insert(kdb.DText("ONLY", 5, 5))
    path = tmp_path / "text_only.gds"
    layout.write(str(path))

    report = render_report(
        str(path), output_dir=str(tmp_path / "out"), labels=False, fit="geometry"
    )

    assert report["fit"] == "geometry"
    assert _width(report["actual_extent"]) > 0


def test_invalid_fit_raises(tmp_path):
    path = _write_far_label(tmp_path)
    with pytest.raises(RenderError, match="invalid fit mode"):
        render_report(str(path), output_dir=str(tmp_path / "out"), fit="text")


def test_cli_flags_reach_the_renderer(tmp_path, capsys):
    path = _write_far_label(tmp_path)

    exit_code = main(
        [
            "render",
            str(path),
            "-o",
            str(tmp_path / "out"),
            "--no-labels",
            "--fit",
            "geometry",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["labels"] is False
    assert data["fit"] == "geometry"
    assert _width(data["actual_extent"]) == pytest.approx(100.0, abs=_TOL_UM)


def test_cli_text_format_names_non_default_view(tmp_path, capsys):
    path = _write_far_label(tmp_path)

    assert main(["render", str(path), "-o", str(tmp_path / "out"), "--no-labels"]) == 0
    out = capsys.readouterr().out
    assert "labels: off" in out
    assert "fit: layout" in out


def test_json_contract_adds_labels_and_fit(tmp_path, capsys):
    """`labels` and `fit` are additive: the default JSON gains exactly these
    two keys alongside the existing ones, without a schema_version bump."""
    path = _write_far_label(tmp_path)

    assert (
        main(["render", str(path), "-o", str(tmp_path / "out"), "--format", "json"])
        == 0
    )
    data = json.loads(capsys.readouterr().out)

    assert data["schema_version"] == 1
    assert {"requested_bbox", "actual_extent", "layers"} <= set(data)
    assert data["labels"] is True
    assert data["fit"] == "layout"
