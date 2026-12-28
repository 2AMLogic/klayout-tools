"""``klt render --oversampling`` / ``--margin-um`` (issue #9382).

A multi-millimetre die rendered at 1024-2048 px aliases sub-micron routes
and sealrings, and the fitted frame sits flush against the die edge.
``--oversampling`` makes KLayout average more samples per output pixel
(``save_image_with_options``); ``--margin-um`` grows the *unpadded* box of the
chosen fit path on all four sides before the canvas's aspect-ratio padding.

The fixture is the Champion's: an 18 x 21 um die on a 220 x 150 canvas. It is
taller than the canvas, so the height binds and the width is padded -- a
2 um margin must show up as 4 um more height *and* proportionally more width,
centred on the die. Expected extents are literal, derived by hand from
"box + 2 um per side, then centred aspect padding" and cross-checked against
``_padded``, which computes that rule without KLayout.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import klayout.lay as lay
import pytest

from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report

#: Canvas every extent below is computed for: 220 x 150 px, 22:15.
_CANVAS = (220, 150)
#: The die: 18 x 21 um at the origin.
_DIE_UM = (0.0, 0.0, 18.0, 21.0)
#: `zoom_box()` snaps the viewport to its pixel grid, so a box whose edges
#: are not pixel-aligned lands up to a pixel off the hand-derived extent. One
#: pixel is at most 64/220 um for the viewports below -- far under the 0.74 um
#: by which the die's raw box and its `zoom_fit()` viewport differ with this
#: margin (the two candidate boxes the Champion measured).
_TOL_UM = 0.3
#: The die with a 2 um margin: 22 x 25 um, the height binding, so the width
#: pads to 25 * 22/15 = 110/3 um centred on x = 9.
_DIE_PLUS_2 = {"left": -28 / 3, "bottom": -2.0, "right": 82 / 3, "top": 23.0}


def _padded(box: tuple[float, float, float, float], margin: float) -> dict[str, float]:
    """The extent of ``box`` grown by ``margin`` on every side, then padded
    about its centre to the canvas aspect ratio -- the rule the issue
    specifies, computed without KLayout."""
    left, bottom, right, top = box
    left, bottom = left - margin, bottom - margin
    right, top = right + margin, top + margin
    um_per_px = max((right - left) / _CANVAS[0], (top - bottom) / _CANVAS[1])
    cx, cy = (left + right) / 2, (bottom + top) / 2
    half_w, half_h = um_per_px * _CANVAS[0] / 2, um_per_px * _CANVAS[1] / 2
    return {
        "left": cx - half_w,
        "bottom": cy - half_h,
        "right": cx + half_w,
        "top": cy + half_h,
    }


def _write_die(tmp_path: Path) -> Path:
    """The die on (1, 0) with a small feature on (2, 0): two rendered layers."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 18000, 21000))
    top.shapes(layout.layer(2, 0)).insert(kdb.Box(8000, 9000, 10000, 11000))
    path = tmp_path / "die.gds"
    layout.write(str(path))
    return path


def _write_die_with_far_label(tmp_path: Path) -> Path:
    """The die plus a label anchored at x = 60 um: the layout box stretches
    to 60 x 21 um, the non-text geometry box stays 18 x 21 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 18000, 21000))
    top.shapes(layout.layer(3, 0)).insert(kdb.DText("FAR", 60, 10.5))
    path = tmp_path / "far_label.gds"
    layout.write(str(path))
    return path


def _write_text_only(tmp_path: Path) -> Path:
    """No non-text shapes, so ``fit="geometry"`` falls back to layout framing;
    two labels give the cell an 18 x 21 um box."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    labels = layout.layer(2, 0)
    top.shapes(labels).insert(kdb.DText("A", 0, 0))
    top.shapes(labels).insert(kdb.DText("B", 18, 21))
    path = tmp_path / "text_only.gds"
    layout.write(str(path))
    return path


def _write_two_blocks(tmp_path: Path) -> Path:
    """Two top cells far apart, so a ``--top`` render must frame only the
    selected one."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    block_a = layout.create_cell("BLOCK_A")
    block_a.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 18000, 21000))
    block_b = layout.create_cell("BLOCK_B")
    block_b.shapes(layout.layer(2, 0)).insert(kdb.Box(100000, 100000, 118000, 121000))
    path = tmp_path / "two_blocks.gds"
    layout.write(str(path))
    return path


def _render(path: Path, tmp_path: Path, name: str = "out", **options) -> dict:
    return render_report(
        str(path),
        output_dir=str(tmp_path / name),
        width=_CANVAS[0],
        height=_CANVAS[1],
        **options,
    )


def _png_size(path: str) -> tuple[int, int]:
    """PNG IHDR chunk: signature(8) + length(4) + "IHDR"(4) + width(4) + height(4)."""
    data = Path(path).read_bytes()
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _pngs(report: dict) -> list[str]:
    return [
        report["overview"],
        *(entry["path"] for entry in report["layers"] if entry["rendered"]),
    ]


def _digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _legacy_overview(path: Path, target: Path) -> None:
    """Write the overview the way ``render_report`` did before issue #9382:
    ``zoom_fit()`` then ``save_image()``."""
    view = lay.LayoutView()
    view.set_config("background-color", "#ffffff")
    view.set_config("text-visible", "true")
    view.load_layout(str(path), False)
    view.add_missing_layers()
    view.max_hier()
    view.resize(*_CANVAS)
    view.zoom_fit()
    view.save_image(str(target), *_CANVAS)
    view.destroy()


def _spy(monkeypatch: pytest.MonkeyPatch, name: str) -> list:
    """Record the first positional argument of every ``LayoutView.<name>``
    call, passing it through."""
    calls: list = []
    original = getattr(lay.LayoutView, name)

    def recording(self, *args, **kwargs):
        calls.append(args[0] if args else None)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(lay.LayoutView, name, recording)
    return calls


def _first_box(calls: list) -> tuple[float, float, float, float] | None:
    box = calls[0] if calls else None
    return None if box is None else (box.left, box.bottom, box.right, box.top)


# --- --margin-um ---------------------------------------------------------------


def test_hand_derived_extent_agrees_with_the_rule():
    assert _DIE_PLUS_2 == pytest.approx(_padded(_DIE_UM, 2.0), abs=1e-9)


@pytest.mark.parametrize(
    ("options", "box", "expected"),
    [
        ({"fit": "layout"}, _DIE_UM, _DIE_PLUS_2),
        ({"fit": "geometry"}, _DIE_UM, _DIE_PLUS_2),
        (
            {"bbox": (4.0, 6.0, 22.0, 27.0)},
            (4.0, 6.0, 22.0, 27.0),
            {"left": -16 / 3, "bottom": 4.0, "right": 94 / 3, "top": 29.0},
        ),
    ],
    ids=["fit-layout", "fit-geometry", "bbox"],
)
def test_margin_grows_the_unpadded_box_before_aspect_padding(
    tmp_path, options, box, expected
):
    """A 2 um margin gives the fit box plus 2 um per side, then padded to the
    canvas about its centre -- not the ``zoom_fit()`` viewport (which carries
    a border of its own) plus the margin."""
    report = _render(_write_die(tmp_path), tmp_path, margin_um=2.0, **options)

    assert report["margin_um"] == 2.0
    assert report["actual_extent"] == pytest.approx(expected, abs=_TOL_UM)
    assert report["actual_extent"] == pytest.approx(_padded(box, 2.0), abs=_TOL_UM)


def test_margin_uses_the_geometry_box_not_the_label_stretched_layout_box(tmp_path):
    path = _write_die_with_far_label(tmp_path)

    layout = _render(path, tmp_path, "layout", margin_um=2.0)
    geometry = _render(path, tmp_path, "geometry", fit="geometry", margin_um=2.0)

    # 64 x 25 um: now the width binds, so the height pads to 64 * 15/22 =
    # 480/11 um centred on y = 10.5.
    assert layout["actual_extent"] == pytest.approx(
        {"left": -2.0, "bottom": -249 / 22, "right": 62.0, "top": 711 / 22},
        abs=_TOL_UM,
    )
    assert geometry["actual_extent"] == pytest.approx(_DIE_PLUS_2, abs=_TOL_UM)


def test_margin_with_geometry_fit_falls_back_to_the_layout_box(tmp_path):
    report = _render(
        _write_text_only(tmp_path), tmp_path, fit="geometry", margin_um=2.0
    )

    assert report["fit"] == "geometry"
    assert report["actual_extent"] == pytest.approx(_DIE_PLUS_2, abs=_TOL_UM)


@pytest.mark.parametrize(
    ("block", "box", "expected"),
    [
        ("BLOCK_A", _DIE_UM, _DIE_PLUS_2),
        (
            "BLOCK_B",
            (100.0, 100.0, 118.0, 121.0),
            {"left": 272 / 3, "bottom": 98.0, "right": 382 / 3, "top": 123.0},
        ),
    ],
)
def test_margin_with_top_frames_the_selected_cell(tmp_path, block, box, expected):
    report = _render(
        _write_two_blocks(tmp_path), tmp_path, block, top=block, margin_um=2.0
    )

    assert report["actual_extent"] == pytest.approx(expected, abs=_TOL_UM)
    assert expected == pytest.approx(_padded(box, 2.0), abs=1e-9)


@pytest.mark.parametrize(
    ("options", "box"),
    [
        ({"fit": "layout"}, _DIE_UM),
        ({"fit": "geometry"}, _DIE_UM),
        ({"bbox": _DIE_UM}, _DIE_UM),
    ],
    ids=["fit-layout", "fit-geometry", "bbox"],
)
def test_zero_margin_keeps_the_pre_option_viewport_path(
    tmp_path, monkeypatch, options, box
):
    """``margin_um=0`` is the old path exactly: ``zoom_fit()`` for
    ``--fit layout``, a ``zoom_box()`` of the bare box for ``--fit geometry``
    and ``--bbox`` -- never a margin-enlarged box."""
    path = _write_die(tmp_path)
    zoom_fit, zoom_box = _spy(monkeypatch, "zoom_fit"), _spy(monkeypatch, "zoom_box")

    zero = _render(path, tmp_path, "zero", margin_um=0.0, **options)
    path_taken = (len(zoom_fit), len(zoom_box))
    box_passed = _first_box(zoom_box)
    omitted = _render(path, tmp_path, "omitted", **options)

    assert zero["actual_extent"] == omitted["actual_extent"]
    assert zero["margin_um"] == 0.0
    if options.get("fit") == "layout":
        assert path_taken == (1, 0)
    else:
        assert path_taken == (0, 1)
        assert box_passed == pytest.approx(box, abs=1e-9)


@pytest.mark.parametrize(
    ("fixture", "options", "box"),
    [
        ("die", {"fit": "layout"}, _DIE_UM),
        ("die", {"fit": "geometry"}, _DIE_UM),
        ("die", {"bbox": _DIE_UM}, _DIE_UM),
        ("far_label", {"fit": "layout"}, (0.0, 0.0, 60.0, 21.0)),
        ("far_label", {"fit": "geometry"}, _DIE_UM),
        ("text_only", {"fit": "geometry"}, _DIE_UM),
    ],
    ids=[
        "fit-layout",
        "fit-geometry",
        "bbox",
        "fit-layout-far-label",
        "fit-geometry-far-label",
        "fit-geometry-fallback",
    ],
)
def test_margin_is_added_to_the_unpadded_box_before_zoom_box(
    tmp_path, monkeypatch, fixture, options, box
):
    """The box handed to ``zoom_box()`` is the path's own unpadded box grown
    by the margin: the layout path passes the cell's box, not the
    border-padded viewport ``zoom_fit()`` would have produced."""
    path = {
        "die": _write_die,
        "far_label": _write_die_with_far_label,
        "text_only": _write_text_only,
    }[fixture](tmp_path)
    zoom_fit, zoom_box = _spy(monkeypatch, "zoom_fit"), _spy(monkeypatch, "zoom_box")

    _render(path, tmp_path, margin_um=2.0, **options)

    assert not zoom_fit
    assert _first_box(zoom_box) == pytest.approx(
        (box[0] - 2.0, box[1] - 2.0, box[2] + 2.0, box[3] + 2.0), abs=1e-9
    )


def test_default_output_is_byte_identical_to_the_legacy_render(tmp_path):
    """With both options at their defaults the overview is the PNG
    ``zoom_fit()`` + ``save_image()`` produced before the options existed."""
    path = _write_die(tmp_path)
    reference = tmp_path / "legacy.png"
    _legacy_overview(path, reference)

    report = _render(path, tmp_path)

    assert report["oversampling"] == 1
    assert report["margin_um"] == 0.0
    assert Path(report["overview"]).read_bytes() == reference.read_bytes()


# --- --oversampling ------------------------------------------------------------


@pytest.mark.parametrize("oversampling", [1, 2, 3, 4])
def test_oversampling_is_echoed_and_keeps_the_pixel_size(tmp_path, oversampling):
    report = _render(_write_die(tmp_path), tmp_path, oversampling=oversampling)

    assert report["oversampling"] == oversampling
    pngs = _pngs(report)
    assert len(pngs) == 3  # the overview plus one PNG per non-empty layer
    assert {_png_size(png) for png in pngs} == {_CANVAS}


def test_every_capture_passes_the_oversampling_to_klayout(tmp_path, monkeypatch):
    """The overview and each per-layer PNG all go through
    ``save_image_with_options`` with the requested factor, a zero linewidth
    and a zero resolution -- the combination KLayout documents for
    oversampled images."""
    calls: list[tuple] = []
    original = lay.LayoutView.save_image_with_options

    def recording(self, *args, **kwargs):
        calls.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(lay.LayoutView, "save_image_with_options", recording)
    _render(_write_die(tmp_path), tmp_path, oversampling=3)

    assert [call[1:6] for call in calls] == [(*_CANVAS, 0, 3, 0.0)] * 3
    assert [Path(call[0]).name for call in calls] == [
        "overview.png",
        "1_0.png",
        "2_0.png",
    ]


def test_oversampling_1_matches_save_image_byte_for_byte(tmp_path):
    path = _write_die(tmp_path)
    reference = tmp_path / "legacy.png"
    _legacy_overview(path, reference)

    report = _render(path, tmp_path, oversampling=1)

    assert Path(report["overview"]).read_bytes() == reference.read_bytes()


def test_oversampling_4_is_a_level_of_its_own(tmp_path):
    """The Python docstring lists factors 1-3, but 4 renders differently from
    3 on the pinned KLayout (measured 0.30.14), so it stays in range rather
    than being clamped onto 3."""
    path = _write_die(tmp_path)
    digests = set()
    for factor in (1, 2, 3, 4):
        report = _render(path, tmp_path, f"os{factor}", oversampling=factor)
        digests.add(_digest(report["overview"]))
    assert len(digests) == 4


# --- validation ------------------------------------------------------------------


@pytest.mark.parametrize("oversampling", [0, 5, 2.5, "3"])
def test_invalid_oversampling_raises(tmp_path, oversampling):
    path = _write_die(tmp_path)
    with pytest.raises(RenderError, match="oversampling"):
        _render(path, tmp_path, oversampling=oversampling)


@pytest.mark.parametrize("margin_um", [-1.0, -0.001])
def test_negative_margin_raises(tmp_path, margin_um):
    path = _write_die(tmp_path)
    with pytest.raises(RenderError, match="margin"):
        _render(path, tmp_path, margin_um=margin_um)


# --- CLI -----------------------------------------------------------------------


def _cli(path: Path, *flags: str) -> int:
    """Run ``klt render <path> -o <out> <flags>`` through the CLI."""
    return main(["render", str(path), "-o", str(path.parent / "out"), *flags])


def test_cli_flags_reach_the_renderer(tmp_path, capsys):
    path = _write_die(tmp_path)

    exit_code = _cli(
        path,
        "--width",
        "220",
        "--height",
        "150",
        "--oversampling",
        "3",
        "--margin-um",
        "2",
        "--format",
        "json",
    )

    assert exit_code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["oversampling"] == 3
    assert data["margin_um"] == 2.0
    assert data["actual_extent"] == pytest.approx(_DIE_PLUS_2, abs=_TOL_UM)
    assert {_png_size(png) for png in _pngs(data)} == {_CANVAS}


def test_cli_json_contract_adds_the_two_fields(tmp_path, capsys):
    assert _cli(_write_die(tmp_path), "--format", "json") == 0

    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == 1
    assert {"labels", "fit", "oversampling", "margin_um"} <= set(data)
    assert data["oversampling"] == 1
    assert data["margin_um"] == 0.0


def test_cli_negative_margin_exits_one(tmp_path, capsys):
    assert _cli(_write_die(tmp_path), "--margin-um", "-1") == 1

    assert "--margin-um" in capsys.readouterr().err


def test_cli_oversampling_outside_1_to_4_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit) as usage:
        _cli(_write_die(tmp_path), "--oversampling", "5")

    assert usage.value.code == 2


def test_cli_text_format_names_non_default_values_only(tmp_path, capsys):
    path = _write_die(tmp_path)

    assert _cli(path) == 0
    default = capsys.readouterr().out
    assert "oversampling:" not in default
    assert "margin_um:" not in default

    assert _cli(path, "--oversampling", "2", "--margin-um", "2.5") == 0
    out = capsys.readouterr().out
    assert "oversampling: 2" in out
    assert "margin_um: 2.5" in out
