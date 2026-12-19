"""Fixtures and pixel probes for the ``klt render`` display-option tests.

``tests/test_render_lyp.py`` and ``tests/test_render_overview_only.py``
(issue #9380) share one small layout and one KLayout ``.lyp`` palette that
covers every visibility case ``--lyp`` has to preserve, plus a stdlib PNG
decoder: Pillow is not a dependency, and the images ``LayoutView`` writes
are 8-bit RGB(A), non-interlaced. ``tests/test_render_exclude*.py``
(issue #9381) add a die-sized fill fixture (:func:`fill_layout`) and
micrometre-addressed probes over the same decoder.

The palette text uses the nesting KLayout itself writes: a group is a
``*/*@*`` node whose ``<group-members>`` elements each hold one child's
fields directly.
"""

from __future__ import annotations

import struct
import zlib
from collections import Counter
from pathlib import Path

import klayout.db as kdb

from klayout_tools.render import render_report

#: Left edge (um) of each layer's 1 x 1 um square; (5, 0) is declared empty.
SQUARES = {1: 0, 2: 2, 3: 4, 4: 6, 6: 8}

#: The whole strip, framed at 50 px/um with a 1 x 1 um square every 2 um.
FRAME = (-0.5, -0.5, 9.5, 1.5)
SIZE = {"width": 500, "height": 100, "bbox": FRAME}

WHITE = (255, 255, 255)
RED, BLUE = (255, 0, 0), (0, 0, 255)
MAGENTA = (255, 0, 255)
DARK_RED = (128, 0, 0)

HEAD = '<?xml version="1.0" encoding="utf-8"?>\n<layer-properties>\n'
TAIL = "</layer-properties>\n"


def palette_entry(
    name: str,
    source: str,
    fill: str = "",
    *,
    frame: str | None = None,
    visible: bool = True,
    dither: str = "I0",
    transparent: bool = False,
    tag: str = "properties",
    members: tuple[str, ...] = (),
) -> str:
    """One palette entry; ``members`` are a group's ``<group-members>``."""
    style = (
        f"  <frame-color>{frame or fill}</frame-color>\n"
        f"  <fill-color>{fill}</fill-color>\n"
        f"  <dither-pattern>{dither}</dither-pattern>\n"
        if fill
        else ""
    )
    flags = (
        "  <valid>true</valid>\n"
        f"  <visible>{str(visible).lower()}</visible>\n"
        f"  <transparent>{str(transparent).lower()}</transparent>\n"
    )
    return (
        f" <{tag}>\n{style}{flags}  <name>{name}</name>\n"
        f"  <source>{source}</source>\n{''.join(members)} </{tag}>\n"
    )


def _member(name: str, source: str, fill: str, **options) -> str:
    return palette_entry(name, source, fill, tag="group-members", **options)


#: (1, 0) plain red; a visible group whose (2, 0) member is shown (stippled,
#: transparent) and whose (4, 0) member is hidden; a hidden group holding
#: (3, 0). Nothing mentions (6, 0), which keeps KLayout's default style.
PALETTE = (
    HEAD
    + palette_entry("one", "1/0@1", "#ff0000", frame="#800000")
    + palette_entry(
        "visible group",
        "*/*@*",
        members=(
            _member(
                "shown child",
                "2/0@1",
                "#ff00ff",
                frame="#800080",
                dither="I5",
                transparent=True,
            ),
            _member("hidden child", "4/0@1", "#00ffff", frame="#008080", visible=False),
        ),
    )
    + palette_entry(
        "hidden group",
        "*/*@*",
        visible=False,
        members=(_member("in hidden group", "3/0@1", "#0000ff", frame="#000080"),),
    )
    + TAIL
)


def write_layout(tmp_path: Path) -> Path:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, left in SQUARES.items():
        top.shapes(layout.layer(layer, 0)).insert(
            kdb.Box(left * 1000, 0, (left + 1) * 1000, 1000)
        )
    layout.set_info(layout.layer(5, 0), kdb.LayerInfo(5, 0, "empty"))
    path = tmp_path / "strip.oas"
    layout.write(str(path))
    return path


def write_palette(
    tmp_path: Path, text: str = PALETTE, name: str = "palette.lyp"
) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def styled(tmp_path: Path, path: Path, out: str, lyp: Path | None = None, **options):
    """Render ``path`` with the standard palette (or ``lyp``) in the frame;
    ``options`` override the frame and add any other ``render_report`` flag."""
    return render_report(
        str(path),
        output_dir=str(tmp_path / out),
        lyp=str(lyp or write_palette(tmp_path)),
        **{**SIZE, **options},
    )


def png_rows(path: Path) -> list[list[tuple[int, int, int]]]:
    """Decode an 8-bit RGB(A), non-interlaced PNG into ``(r, g, b)`` rows."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    idat = b""
    pos = 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(
                ">IIBBBBB", body
            )
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    assert (depth, interlace) == (8, 0) and color in (2, 6), "unexpected PNG layout"
    bpp = 3 if color == 2 else 4
    raw = zlib.decompress(idat)
    rows: list[list[tuple[int, int, int]]] = []
    prev = bytearray(width * bpp)
    pos = 0
    for _ in range(height):
        filt = raw[pos]
        line = bytearray(raw[pos + 1 : pos + 1 + width * bpp])
        pos += 1 + width * bpp
        for x in range(width * bpp):
            left = line[x - bpp] if x >= bpp else 0
            up, corner = prev[x], prev[x - bpp] if x >= bpp else 0
            if filt == 1:
                line[x] = (line[x] + left) & 255
            elif filt == 2:
                line[x] = (line[x] + up) & 255
            elif filt == 3:
                line[x] = (line[x] + ((left + up) >> 1)) & 255
            elif filt == 4:
                pa, pb, pc = (
                    abs(up - corner),
                    abs(left - corner),
                    abs(left + up - 2 * corner),
                )
                near = left if (pa <= pb and pa <= pc) else (up if pb <= pc else corner)
                line[x] = (line[x] + near) & 255
        rows.append([tuple(line[x : x + 3]) for x in range(0, width * bpp, bpp)])
        prev = line
    return rows


def ink(rows, cx: int, cy: int = 50) -> Counter:
    """Non-canvas colors in the 20 x 20 patch centered on ``(cx, cy)``.

    The patch sits well inside a 1 um (50 px) square, away from the frame
    outline KLayout draws around every shape.
    """
    return Counter(
        rows[y][x]
        for y in range(cy - 10, cy + 10)
        for x in range(cx - 10, cx + 10)
        if rows[y][x] != WHITE
    )


def patch(layer: int) -> int:
    """Pixel x of ``layer``'s square center in the standard frame."""
    return round((SQUARES[layer] + 0.5 - FRAME[0]) * 50)


def by_pair(entries: list[dict]) -> dict[tuple[int, int], dict]:
    return {(e["layer"], e["datatype"]): e for e in entries}


# --- fill fixture and micrometre probes (issue #9381) -----------------------

#: The headless view dots a 1 um grid in this gray over every image,
#: whatever the layers hold (``grid-visible``), so it is canvas to the probes.
GRID = (128, 128, 128)
CANVAS = (WHITE, GRID)

#: 10 x 10 um die at 1 nm database units: every whole-die shape's extent.
DIE = kdb.Box(0, 0, 10000, 10000)

#: Rendering size of :func:`render_fill`; the die fills the frame.
FILL_SIZE = {"width": 400, "height": 400}


def fill_layout(*, fill: bool = True, datatype4: bool = True) -> kdb.Layout:
    """``TOP`` draws the die on (1, 0) plus, unless disabled, the clutter:

    - (1, 4): the whole die on datatype 4, in ``TOP`` itself;
    - ``METAL1_FILL``, instanced in ``TOP``: the whole die on (67, 20) and
      on (67, 4);
    - ``FILL_UNIT``, instanced only inside ``METAL1_FILL`` at (5, 5) um: a
      1 x 1 um box on (68, 0);
    - ``KEEP``, instanced in ``TOP``: a 1 x 1 um box on (2, 0) at (1, 1) um,
      the control that survives every exclusion.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    keep = layout.create_cell("KEEP")
    top.shapes(layout.layer(1, 0)).insert(DIE)
    if datatype4:
        top.shapes(layout.layer(1, 4)).insert(DIE)
    top.insert(kdb.CellInstArray(keep.cell_index(), kdb.Trans()))
    keep.shapes(layout.layer(2, 0)).insert(kdb.Box(1000, 1000, 2000, 2000))
    if fill:
        fill_cell = layout.create_cell("METAL1_FILL")
        unit = layout.create_cell("FILL_UNIT")
        top.insert(kdb.CellInstArray(fill_cell.cell_index(), kdb.Trans()))
        fill_cell.shapes(layout.layer(67, 20)).insert(DIE)
        if datatype4:
            fill_cell.shapes(layout.layer(67, 4)).insert(DIE)
        fill_cell.insert(
            kdb.CellInstArray(unit.cell_index(), kdb.Trans(kdb.Vector(5000, 5000)))
        )
        unit.shapes(layout.layer(68, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    return layout


def write_fill_design(
    tmp_path: Path, layout: kdb.Layout | None = None, name: str = "design.gds"
) -> Path:
    """Write ``layout`` (by default :func:`fill_layout`) under ``tmp_path``."""
    path = tmp_path / name
    (layout if layout is not None else fill_layout()).write(str(path))
    return path


def render_fill(tmp_path: Path, out: str, path: Path, **options) -> dict:
    """Render ``path`` at :data:`FILL_SIZE` into ``tmp_path / out``;
    ``options`` are any other ``render_report`` flag."""
    return render_report(
        str(path), output_dir=str(tmp_path / out), **FILL_SIZE, **options
    )


def center_px(
    rows: list[list[tuple[int, int, int]]],
    extent: dict[str, float],
    x_um: float,
    y_um: float,
) -> tuple[int, int]:
    """The pixel ``(x_um, y_um)`` lands on, given the image and the
    ``actual_extent`` it was rendered with."""
    x = (
        (x_um - extent["left"])
        / (extent["right"] - extent["left"])
        * (len(rows[0]) - 1)
    )
    y = (extent["top"] - y_um) / (extent["top"] - extent["bottom"]) * (len(rows) - 1)
    return round(x), round(y)


def um_ink(
    rows: list[list[tuple[int, int, int]]],
    extent: dict[str, float],
    x_um: float = 5,
    y_um: float = 5,
) -> int:
    """Non-canvas pixels in the 20 x 20 patch centered on ``(x_um, y_um)``,
    grid dots aside."""
    cx, cy = center_px(rows, extent, x_um, y_um)
    return sum(
        rows[y][x] not in CANVAS
        for y in range(cy - 10, cy + 10)
        for x in range(cx - 10, cx + 10)
    )


def um_pixel(
    rows: list[list[tuple[int, int, int]]],
    extent: dict[str, float],
    x_um: float,
    y_um: float,
) -> tuple[int, int, int]:
    cx, cy = center_px(rows, extent, x_um, y_um)
    return rows[cy][cx]
