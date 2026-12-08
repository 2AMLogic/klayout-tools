"""``klt render`` on a multi-top stream (issue #9419).

Without ``--top`` the images are documented to cover every top cell, and
``layers[]`` counts shapes across all of them. But ``LayoutView.load_layout``
leaves the view's one cellview pointing at a *single* top cell, so a
two-top stream rendered that cell alone: the other was absent from
``overview.png`` and from its per-layer PNGs while ``layers[]`` still counted
it, and ``actual_extent`` described the one cell drawn.

The fixture is the issue's reproduction: two disjoint top cells, each a
1 x 1 um square on (1, 0), 4 um apart. ``tests/test_render.py`` checks the
report of such a render; this file checks the images -- pixel content,
through the stdlib decoder in ``tests/helpers/render_fixtures.py`` -- and
the viewport. Default styles are dithered and KLayout draws a grid, so no
count is asserted against an absolute number: a multi-top image is compared
with the ``--top``-scoped renders of the very same viewport, which carry the
same dither and grid.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import klayout.db as kdb
import klayout.lay as lay
import pytest

from helpers.render_fixtures import (
    BLUE,
    HEAD,
    RED,
    TAIL,
    WHITE,
    palette_entry,
    png_rows,
    write_palette,
)
from klayout_tools.cli import main
from klayout_tools.render import RenderError, render_report
from klayout_tools.render_tops import WRAPPER_CELL_NAME, show_every_top

_FIRST = "AAA_FIRST"
_LAST = "ZZZ_LAST"
#: ``(cell name, layer, square in um)`` per top cell, both squares 1 x 1 um
#: with a 4 um gap between them.
_TOPS = (
    (_FIRST, 1, (0.0, 0.0, 1.0, 1.0)),
    (_LAST, 1, (5.0, 0.0, 6.0, 1.0)),
)
#: The union of the two squares.
_BOTH = (0.0, 0.0, 6.0, 1.0)
#: A window well inside each square, away from the frame KLayout draws
#: around every shape.
_FIRST_INSIDE = (0.25, 0.25, 0.75, 0.75)
_LAST_INSIDE = (5.25, 0.25, 5.75, 0.75)

#: A viewport framing both squares with a 1 um rim. On the 400 x 100 canvas
#: its 3 um height binds, so the 8 um width pads to 12 um.
_FRAME = (-1.0, -1.0, 7.0, 2.0)
_FRAMED = {"left": -3.0, "bottom": -1.0, "right": 9.0, "top": 2.0}
_CANVAS = {"width": 400, "height": 100}
#: `zoom_box()` snaps the viewport to its pixel grid, so a box whose edges
#: are not pixel-aligned lands a fraction of a pixel (0.03 um here) off.
_TOL_UM = 0.05


def _write_tops(tmp_path: Path, name: str = "two_top.gds", tops: tuple = _TOPS) -> Path:
    """A stream whose top cells each hold one square on ``(layer, 0)``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    for cell_name, layer, square in tops:
        box = kdb.Box(*(round(value * 1000) for value in square))
        layout.create_cell(cell_name).shapes(layout.layer(layer, 0)).insert(box)
    path = tmp_path / name
    layout.write(str(path))
    return path


def _render(path: Path, tmp_path: Path, name: str = "out", **options) -> dict:
    return render_report(
        str(path), output_dir=str(tmp_path / name), **_CANVAS, **options
    )


def _rows(report: dict, image: str) -> list[list[tuple[int, int, int]]]:
    return png_rows(Path(report["output_dir"]) / image)


def _covers(extent: dict, box: tuple) -> bool:
    return (
        extent["left"] <= box[0]
        and extent["bottom"] <= box[1]
        and extent["right"] >= box[2]
        and extent["top"] >= box[3]
    )


def _ink(report: dict, image: str, box: tuple) -> int:
    """Non-canvas pixels of ``image`` inside the micrometre window ``box``,
    placed through the report's ``actual_extent``."""
    rows = _rows(report, image)
    extent = report["actual_extent"]
    um_per_px = (extent["right"] - extent["left"]) / report["width"]
    x0 = max(0, round((box[0] - extent["left"]) / um_per_px))
    x1 = min(report["width"], round((box[2] - extent["left"]) / um_per_px))
    y0 = max(0, round((extent["top"] - box[3]) / um_per_px))
    y1 = min(report["height"], round((extent["top"] - box[1]) / um_per_px))
    return sum(1 for y in range(y0, y1) for x in range(x0, x1) if rows[y][x] != WHITE)


def _color(report: dict, image: str, x_um: float, y_um: float) -> tuple:
    """The prevailing color of ``image`` in a 9 x 9 patch around a point."""
    rows = _rows(report, image)
    extent = report["actual_extent"]
    um_per_px = (extent["right"] - extent["left"]) / report["width"]
    cx = round((x_um - extent["left"]) / um_per_px)
    cy = round((extent["top"] - y_um) / um_per_px)
    patch = (rows[y][x] for y in range(cy - 4, cy + 5) for x in range(cx - 4, cx + 5))
    return Counter(patch).most_common(1)[0][0]


def _halves(report: dict, image: str) -> tuple[list, list]:
    """The rows of ``image`` either side of its middle column -- x = 3 um
    in the framed viewport, between the two squares."""
    mid = _CANVAS["width"] // 2
    return (
        [row[:mid] for row in _rows(report, image)],
        [row[mid:] for row in _rows(report, image)],
    )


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


# --- the images and the viewport ---------------------------------------------


def test_default_fit_frames_and_draws_every_top_cell(tmp_path):
    """The issue's reproduction: without ``--top`` the viewport spans both
    disjoint tops, and each is drawn into the overview and its per-layer
    PNG."""
    path = _write_tops(tmp_path)

    report = _render(path, tmp_path)

    assert _covers(report["actual_extent"], _BOTH)
    assert report["rendered_count"] == 1
    for image in ("overview.png", "1_0.png"):
        assert _ink(report, image, _FIRST_INSIDE) > 0, image
        assert _ink(report, image, _LAST_INSIDE) > 0, image


def test_images_are_the_union_of_the_top_scoped_renders(tmp_path):
    """In one viewport, the multi-top image is the ``--top AAA_FIRST`` image
    on the left and the ``--top ZZZ_LAST`` image on the right, pixel for
    pixel -- and neither scoped image holds the other square."""
    path = _write_tops(tmp_path)
    every = _render(path, tmp_path, "every", bbox=_FRAME)
    first = _render(path, tmp_path, "first", bbox=_FRAME, top=_FIRST)
    last = _render(path, tmp_path, "last", bbox=_FRAME, top=_LAST)

    assert every["actual_extent"] == first["actual_extent"] == last["actual_extent"]
    assert every["actual_extent"] == pytest.approx(_FRAMED, abs=_TOL_UM)
    for image in ("overview.png", "1_0.png"):
        whole, a, z = (_halves(report, image) for report in (every, first, last))
        assert whole[0] == a[0]
        assert whole[1] == z[1]
        assert a[1] != z[1]


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (
            {"fit": "geometry"},
            {"left": 0.0, "bottom": -0.25, "right": 6.0, "top": 1.25},
        ),
        ({"margin_um": 1.0}, _FRAMED),
        ({"fit": "geometry", "margin_um": 1.0}, _FRAMED),
    ],
    ids=["geometry", "margin", "geometry-margin"],
)
def test_fit_and_margin_span_every_top_cell(tmp_path, options, expected):
    """``--fit geometry`` frames the non-text shapes of *all* the tops --
    their union, 6 x 1 um, padded about its centre to the canvas -- and
    ``--margin-um`` grows that same union by 1 um a side before the
    padding."""
    path = _write_tops(tmp_path)

    report = _render(path, tmp_path, **options)

    assert report["actual_extent"] == pytest.approx(expected, abs=_TOL_UM)


def test_geometry_under_a_top_cell_is_drawn_where_it_is_placed(tmp_path):
    """A top cell's own hierarchy comes along: a square inside a child cell,
    placed at an offset, lands at that offset in the frame."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("LEAF")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    layout.create_cell(_FIRST).shapes(layout.layer(1, 0)).insert(
        kdb.Box(0, 0, 1000, 1000)
    )
    layout.create_cell(_LAST).insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(5000, 0))
    )
    path = tmp_path / "nested.gds"
    layout.write(str(path))

    report = _render(path, tmp_path)

    assert _covers(report["actual_extent"], _BOTH)
    assert _ink(report, "1_0.png", _FIRST_INSIDE) > 0
    assert _ink(report, "1_0.png", _LAST_INSIDE) > 0


def test_overlapping_tops_are_both_drawn(tmp_path):
    """Tops whose extents overlap are drawn one over the other in the
    overview -- the palette's later layer on top -- and each alone in its
    own per-layer PNG."""
    path = _write_tops(
        tmp_path,
        "overlap.gds",
        (
            (_FIRST, 1, (0.0, 0.0, 2.0, 1.0)),
            (_LAST, 2, (1.0, 0.0, 3.0, 1.0)),
        ),
    )
    lyp = str(
        write_palette(
            tmp_path,
            HEAD
            + palette_entry("first", "1/0@1", "#ff0000", frame="#800000")
            + palette_entry("last", "2/0@1", "#0000ff", frame="#000080")
            + TAIL,
        )
    )

    report = _render(path, tmp_path, lyp=lyp, bbox=_FRAME)

    assert _color(report, "overview.png", 0.5, 0.5) == RED
    assert _color(report, "overview.png", 1.5, 0.5) == BLUE
    assert _color(report, "overview.png", 2.5, 0.5) == BLUE
    assert _color(report, "1_0.png", 1.5, 0.5) == RED
    assert _color(report, "2_0.png", 1.5, 0.5) == BLUE


def test_palette_styles_a_multi_top_render(tmp_path):
    """``--lyp`` still reaches the layers of the stream shown through the
    wrapper: in the framed viewport the multi-top image is, pixel for pixel,
    the palette-styled ``--top`` render of each square on its own side."""
    path = _write_tops(tmp_path)
    lyp = str(
        write_palette(
            tmp_path,
            HEAD + palette_entry("one", "1/0@1", "#ff0000", frame="#800000") + TAIL,
        )
    )
    options = {"lyp": lyp, "bbox": _FRAME}
    every = _render(path, tmp_path, "every", **options)
    first = _render(path, tmp_path, "first", top=_FIRST, **options)
    last = _render(path, tmp_path, "last", top=_LAST, **options)

    for image in ("overview.png", "1_0.png"):
        whole, a, z = (_halves(report, image) for report in (every, first, last))
        assert whole[0] == a[0]
        assert whole[1] == z[1]
        assert _color(every, image, 0.5, 0.5) == RED
        assert _color(every, image, 5.5, 0.5) == RED


def test_view_settings_made_before_the_swap_still_apply(tmp_path):
    """``--background`` and ``--no-labels`` configure the view before the
    stream is swapped for the wrapped copy; both still reach the images."""
    path = _write_tops(tmp_path)
    labelled = kdb.Layout()
    labelled.dbu = 0.001
    for cell_name, _, square in _TOPS:
        shapes = labelled.create_cell(cell_name).shapes(labelled.layer(1, 0))
        shapes.insert(kdb.Box(*(round(value * 1000) for value in square)))
    labelled.cell(_LAST).shapes(labelled.layer(1, 0)).insert(
        kdb.Text("ZZZ_LAST", 5000, 500)
    )
    labelled_path = tmp_path / "labelled.gds"
    labelled.write(str(labelled_path))

    dark = _render(path, tmp_path, "dark", bbox=_FRAME, background="#0b0e13")
    # Off the integer-micron grid lines KLayout draws over the canvas.
    assert _color(dark, "overview.png", -2.5, 1.5) == (0x0B, 0x0E, 0x13)
    assert _color(dark, "overview.png", 8.5, -0.5) == (0x0B, 0x0E, 0x13)

    plain = _render(path, tmp_path, "plain", bbox=_FRAME)
    hidden = _render(labelled_path, tmp_path, "hidden", bbox=_FRAME, labels=False)
    drawn = _render(labelled_path, tmp_path, "drawn", bbox=_FRAME)
    assert _halves(hidden, "1_0.png")[1] == _halves(plain, "1_0.png")[1]
    assert _halves(drawn, "1_0.png")[1] != _halves(plain, "1_0.png")[1]


def test_a_top_cell_named_like_the_wrapper_is_still_drawn(tmp_path):
    """A stream that already uses the wrapper's cell name: KLayout uniquifies
    the wrapper's name, and the like-named top is drawn like any other."""
    path = _write_tops(
        tmp_path, "colliding.gds", ((WRAPPER_CELL_NAME, 1, _TOPS[0][2]), _TOPS[1])
    )

    report = _render(path, tmp_path)

    assert _covers(report["actual_extent"], _BOTH)
    assert _ink(report, "1_0.png", _FIRST_INSIDE) > 0
    assert _ink(report, "1_0.png", _LAST_INSIDE) > 0


def test_overview_only_still_frames_every_top_cell(tmp_path):
    path = _write_tops(tmp_path)

    report = _render(path, tmp_path, overview_only=True)

    assert report["rendered_count"] == 0
    assert _covers(report["actual_extent"], _BOTH)
    assert _ink(report, "overview.png", _FIRST_INSIDE) > 0
    assert _ink(report, "overview.png", _LAST_INSIDE) > 0


def test_multi_top_render_never_writes_the_stream(tmp_path):
    path = _write_tops(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    _render(path, tmp_path)

    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_cli_render_without_top_covers_every_top_cell(tmp_path, capsys):
    path = _write_tops(tmp_path)

    assert (
        main(["render", str(path), "-o", str(tmp_path / "out"), "--format", "json"])
        == 0
    )
    data = json.loads(capsys.readouterr().out)

    assert _covers(data["actual_extent"], _BOTH)
    assert data["layer_count"] == 1
    assert data["rendered_count"] == 1


# --- what is shown, and when --------------------------------------------------


def test_show_every_top_wraps_the_tops_in_one_synthetic_cell(tmp_path):
    """The view ends up addressing a cell that is the layout's only top cell
    and instantiates every original top; the stream on disk keeps its own
    two tops."""
    path = _write_tops(tmp_path)
    view = lay.LayoutView()
    view.load_layout(str(path), False)

    show_every_top(view, None, RenderError)

    wrapper = view.cellview(0).cell
    shown = view.cellview(0).layout()
    assert [cell.name for cell in shown.top_cells()] == [wrapper.name]
    assert sorted(inst.cell.name for inst in wrapper.each_inst()) == [_FIRST, _LAST]
    view.destroy()

    on_disk = kdb.Layout()
    on_disk.read(str(path))
    assert sorted(cell.name for cell in on_disk.top_cells()) == [_FIRST, _LAST]


def test_single_top_and_top_scoped_renders_never_swap_the_layout(tmp_path, monkeypatch):
    """Only a render that must show several top cells goes through
    ``show_layout``; a single-top stream and a ``--top`` render keep the
    ``load_layout`` path they had, byte for byte."""
    shown = _spy(monkeypatch, "show_layout")
    single = tmp_path / "single.gds"
    layout = kdb.Layout()
    layout.create_cell("TOP").shapes(layout.layer(1, 0)).insert(
        kdb.Box(0, 0, 1000, 1000)
    )
    layout.write(str(single))
    multi = _write_tops(tmp_path)

    _render(single, tmp_path, "single")
    _render(multi, tmp_path, "scoped", top=_FIRST)
    assert shown == []

    _render(multi, tmp_path, "every")

    assert len(shown) == 1
    assert isinstance(shown[0], kdb.Layout)


def test_show_every_top_leaves_a_top_scoped_view_alone(tmp_path):
    path = _write_tops(tmp_path)
    view = lay.LayoutView()
    view.load_layout(str(path), False)

    show_every_top(view, _FIRST, RenderError)

    assert sorted(cell.name for cell in view.cellview(0).layout().top_cells()) == [
        _FIRST,
        _LAST,
    ]
    view.destroy()
