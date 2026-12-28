"""Programmatic GDSII/OASIS fixtures for the ``klt rescale`` tests (issue
#10340).

Built with ``klayout.db`` and written by klt's own ``write_layout`` -- no
external corpus, no PDK deck -- so a source and its twin differ only in the
database unit.

``build_fixture(path, scale)`` writes one stream whose every stored value is
``scale`` times a base integer, at the database unit ``0.001 / scale``:
``scale=2`` is a 0.0005 um source and ``scale=1`` the 0.001 um twin written
natively at the target unit. Rescaling a source must give the twin's bytes.
``TOP`` draws one of every shape kind -- a box, a polygon with a hole, a
flush path, a path with begin/end extensions (GDSII ``PATHTYPE 4``), default
and sized texts -- and places ``CHILD`` plain, rotated, mirrored and as two
arrays; ``plain_only`` keeps only the plain placement. With ``extra_tops``
the stream also carries ``TOP2``, a second top cell placing ``CHILD``, and
``ORPHAN``, which no cell calls and so is a third top cell by KLayout's
definition, drawing a path and placing nothing: "every cell in the stream".

Which fixtures can be compared byte-for-byte with the natively built twin is
a property of KLayout's reader and writer, not of the rescale. They do not
make a built layout a fixed point of write-read-write everywhere: GDSII
writes the cells of a multi-top layout in another order than they were
built, and OASIS writes a cell's placements and texts in another order than
they were built and reads a text back without its explicit size (KLayout
0.30.14). So the direct comparison is made on the two-cell GDSII fixture;
every other fixture is compared on its stored values (``integer_values``),
which no reordering changes.

``build_odd_fixture(path, kind, cell)`` adds, at 0.0005 um, one stored value
a factor of 2 does not divide in cell ``cell``; ``ODD_KINDS`` maps each kind
to the words its refusal names it by. KLayout's reader gives an array its
own canonical vector order, so an array kind is built to come back from the
file with its odd vector under the name the refusal gives it.

``build_box_fixture(path, box)`` writes one cell drawing one box, for the
OASIS coordinate-span tests of issue #10534: ``TOO_WIDE`` are the two streams
measured there, ``on_axis`` moves either onto the y axis, and ``box_corners``
reads a stream's boxes back.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import klayout.db as kdb

from klayout_tools._layout import write_layout

SOURCE_DBU = 0.0005
TARGET_DBU = 0.001
METAL = (68, 20)
LABEL = (64, 44)


def _text(
    string: str, x: int, y: int, size: int | None = None, rot: Any = None
) -> kdb.Text:
    trans = (
        kdb.Trans(rot, kdb.Vector(x, y))
        if rot is not None
        else kdb.Trans(kdb.Vector(x, y))
    )
    text = kdb.Text(string, trans)
    if size is not None:
        text.size = size
    return text


def _square(s: int, left: int, bottom: int, side: int = 100) -> list[kdb.Point]:
    return [
        kdb.Point(left * s, bottom * s),
        kdb.Point((left + side) * s, bottom * s),
        kdb.Point((left + side) * s, (bottom + side) * s),
        kdb.Point(left * s, (bottom + side) * s),
    ]


def _build(
    scale: int, dbu: float, *, plain_only: bool = False, extra_tops: bool = False
) -> kdb.Layout:
    """The fixture in memory with every value multiplied by ``scale``.

    ``CHILD`` is created before ``TOP``: a stream carries a child first, so
    the two-cell GDSII fixture reads back in the order it was written.
    """
    s = scale
    layout = kdb.Layout()
    layout.dbu = dbu
    child = layout.create_cell("CHILD")
    top = layout.create_cell("TOP")
    metal = layout.layer(*METAL)
    label = layout.layer(*LABEL)

    child.shapes(metal).insert(kdb.Box(0, 0, 6 * s, 2 * s))
    child.shapes(label).insert(_text("C", 1 * s, 1 * s))

    top.shapes(metal).insert(kdb.Box(2 * s, 4 * s, 20 * s, 40 * s))
    holed = kdb.Polygon(_square(s, 0, 0))
    holed.insert_hole(_square(s, 20, 20, 60))
    top.shapes(metal).insert(holed)
    top.shapes(metal).insert(
        kdb.Path([kdb.Point(200 * s, 300 * s), kdb.Point(400 * s, 300 * s)], 10 * s)
    )
    top.shapes(metal).insert(
        kdb.Path(
            [kdb.Point(200 * s, 400 * s), kdb.Point(400 * s, 400 * s)],
            10 * s,
            5 * s,
            6 * s,
        )
    )
    top.shapes(label).insert(_text("IN", 50 * s, 60 * s))
    top.shapes(label).insert(_text("SIZED", 50 * s, 80 * s, size=20 * s))
    top.shapes(label).insert(
        _text("ROT", 50 * s, 90 * s, size=10 * s, rot=kdb.Trans.R90)
    )
    plain = top.insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(kdb.Vector(200 * s, 100 * s)))
    )
    plain.set_property(3, "keep")
    next(iter(top.shapes(metal).each())).set_property(1, "kept")
    if not plain_only:
        top.insert(
            kdb.CellInstArray(
                child.cell_index(), kdb.Trans(kdb.Trans.R90, kdb.Vector(10 * s, 10 * s))
            )
        )
        top.insert(
            kdb.CellInstArray(
                child.cell_index(),
                kdb.Trans(kdb.Trans.M90, kdb.Vector(800 * s, 50 * s)),
            )
        )
        top.insert(
            kdb.CellInstArray(
                child.cell_index(),
                kdb.Trans(kdb.Vector(600 * s, 0)),
                kdb.Vector(0, 40 * s),
                kdb.Vector(0, 0),
                2,
                1,
            )
        )
        top.insert(
            kdb.CellInstArray(
                child.cell_index(),
                kdb.Trans(kdb.Vector(700 * s, 0)),
                kdb.Vector(8 * s, 0),
                kdb.Vector(0, 8 * s),
                2,
                2,
            )
        )

    if extra_tops:
        top2 = layout.create_cell("TOP2")
        top2.shapes(metal).insert(kdb.Box(4 * s, 4 * s, 40 * s, 60 * s))
        top2.insert(
            kdb.CellInstArray(child.cell_index(), kdb.Trans(kdb.Vector(50 * s, 50 * s)))
        )
        orphan = layout.create_cell("ORPHAN")
        orphan.shapes(metal).insert(
            kdb.Path([kdb.Point(2 * s, 2 * s), kdb.Point(30 * s, 2 * s)], 4 * s)
        )
    return layout


def build_fixture(
    path: Path,
    *,
    scale: int = 2,
    oasis: bool = False,
    plain_only: bool = False,
    extra_tops: bool = False,
) -> None:
    """Write the fixture at ``0.001 / scale`` um; OASIS when ``oasis`` is set."""
    layout = _build(
        scale, TARGET_DBU / scale, plain_only=plain_only, extra_tops=extra_tops
    )
    write_layout(
        layout, str(path.with_suffix(".oas" if oasis else ".gds")), RuntimeError
    )


_SHAPE = "on layer 68/20 in cell '{cell}' carries "
_TEXT = "in cell '{cell}' on layer 64/44 carries "
_INSTANCE = "instance of cell 'CHILD' in cell '{cell}''s "

#: Each odd value kind and the words its refusal names it by.
ODD_KINDS: dict[str, str] = {
    "vertex": f"a shape vertex {_SHAPE}coordinate (2001, 300) dbu",
    "hole_vertex": f"a shape vertex {_SHAPE}coordinate (2001, 260) dbu",
    "box_corner": f"a shape vertex {_SHAPE}coordinate (1001, 300) dbu",
    "path_point": f"a path {_SHAPE}path point (2001, 500) dbu",
    "path_width": f"a path {_SHAPE}path width 11 dbu",
    "path_begin_ext": f"a path {_SHAPE}path begin extension 5 dbu",
    "path_end_ext": f"a path {_SHAPE}path end extension 5 dbu",
    "text_anchor": f"text 'ODD' {_TEXT}coordinate (50, 61) dbu",
    "text_size": f"text 'ODD' {_TEXT}text size 21 dbu",
    "instance_displacement": (
        f"{_INSTANCE}displacement carries coordinate (900, 51) dbu"
    ),
    "array_a_vector": f"{_INSTANCE}array a-vector carries coordinate (0, 41) dbu",
    "array_b_vector": f"{_INSTANCE}array b-vector carries coordinate (9, 0) dbu",
}


def _odd_value(layout: kdb.Layout, kind: str) -> object:
    """One shape or instance of kind ``kind`` holding one value 2 does not
    divide; every other stored value of the fixture is even, so the refusal
    names this one."""
    child = layout.cell("CHILD").cell_index()
    odd: dict[str, object] = {
        "vertex": kdb.Polygon(
            [kdb.Point(0, 500), kdb.Point(100, 500), kdb.Point(2001, 300)]
        ),
        "hole_vertex": holed_polygon(2001),
        "box_corner": kdb.Box(1001, 300, 1100, 400),
        "path_point": kdb.Path([kdb.Point(200, 500), kdb.Point(2001, 500)], 10),
        "path_width": kdb.Path([kdb.Point(200, 500), kdb.Point(300, 500)], 11),
        "path_begin_ext": kdb.Path(
            [kdb.Point(200, 500), kdb.Point(300, 500)], 10, 5, 6
        ),
        "path_end_ext": kdb.Path([kdb.Point(200, 500), kdb.Point(300, 500)], 10, 6, 5),
        "text_anchor": _text("ODD", 50, 61),
        "text_size": _text("ODD", 50, 70, size=21),
        "instance_displacement": kdb.CellInstArray(
            child, kdb.Trans(kdb.Vector(900, 51))
        ),
        "array_a_vector": kdb.CellInstArray(
            child,
            kdb.Trans(kdb.Vector(900, 100)),
            kdb.Vector(0, 41),
            kdb.Vector(0, 0),
            2,
            1,
        ),
        "array_b_vector": kdb.CellInstArray(
            child,
            kdb.Trans(kdb.Vector(900, 200)),
            kdb.Vector(0, 16),
            kdb.Vector(9, 0),
            2,
            2,
        ),
    }
    return odd[kind]


def holed_polygon(tip_x: int) -> kdb.Polygon:
    """A square with a triangular hole whose tip is ``(tip_x, 260)``; every
    other point, hull and hole, is even."""
    polygon = kdb.Polygon(_square(1, 0, 200, 3000))
    polygon.insert_hole([kdb.Point(20, 220), kdb.Point(tip_x, 260), kdb.Point(20, 260)])
    return polygon


def build_odd_fixture(path: Path, kind: str, cell: str = "TOP") -> None:
    """Write the 0.0005 um GDSII fixture carrying one odd value of kind
    ``kind`` drawn in cell ``cell`` (``TOP``, ``TOP2`` or ``ORPHAN``)."""
    layout = _build(2, SOURCE_DBU, extra_tops=True)
    value = _odd_value(layout, kind)
    if isinstance(value, kdb.CellInstArray):
        layout.cell(cell).insert(value)
    elif isinstance(value, kdb.Text):
        layout.cell(cell).shapes(layout.layer(*LABEL)).insert(value)
    else:
        layout.cell(cell).shapes(layout.layer(*METAL)).insert(value)
    write_layout(layout, str(path), RuntimeError)


def read(path: Path) -> kdb.Layout:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def integer_values(layout: kdb.Layout) -> dict[str, list[int]]:
    """Per cell, sorted, every integer the stream stores in database units:
    box and polygon coordinates (holes included), path points, width and
    extensions, text anchors and sizes, instance displacements and array
    vectors."""
    out: dict[str, list[int]] = {}
    for index in range(layout.cells()):
        cell = layout.cell(index)
        values: list[int] = []
        for layer in layout.layer_indexes():
            for shape in cell.shapes(layer).each():
                if shape.is_text():
                    text = shape.text
                    values += [text.x, text.y, text.size]
                    continue
                polygon = shape.polygon
                points = list(polygon.each_point_hull())
                for hole in range(polygon.holes()):
                    points += list(polygon.each_point_hole(hole))
                values += [c for point in points for c in (point.x, point.y)]
                if shape.is_path():
                    path = shape.path
                    values += [path.width, path.bgn_ext, path.end_ext]
        for inst in cell.each_inst():
            values += [inst.trans.disp.x, inst.trans.disp.y]
            if inst.is_regular_array():
                values += [inst.a.x, inst.a.y, inst.b.x, inst.b.y]
        out[cell.name] = sorted(values)
    return out


def boxes_um(layout: kdb.Layout) -> dict[str, tuple[float, ...]]:
    """Per cell, its own bounding box in micrometres (an empty tuple for a
    cell that draws nothing)."""
    out: dict[str, tuple[float, ...]] = {}
    for index in range(layout.cells()):
        cell = layout.cell(index)
        box = cell.dbbox()
        out[cell.name] = (
            () if box.empty() else (box.left, box.bottom, box.right, box.top)
        )
    return out


#: The largest x or y span, the cell origin included, that OASIS carries in a
#: cell, in database units: the rule ``klt draw`` applies (issue #10531).
OASIS_SPAN_LIMIT = 2**31 - 1

WIDE_LAYER = (66, 20)

#: Each measured stream of issue #10534, an extent on the x axis, and the span
#: its refusal names: a rectangle spanning 2,200,000,000 dbu, which KLayout's
#: OASIS writer reads back with the wrong corners, and an 8-unit box at the
#: int32 minimum, which it writes as a stream it cannot read back.
TOO_WIDE = {
    "report_box": ((-1100000000, 0, 1100000000, 1000), 2200000000),
    "box_at_int32_min": ((-(2**31), 0, -(2**31) + 8, 10), 2**31),
}


def on_axis(corners: tuple[int, int, int, int], axis: str) -> kdb.Box:
    """``corners``, an extent along the x axis, moved onto ``axis``."""
    left, bottom, right, top = corners
    if axis == "y":
        return kdb.Box(bottom, left, top, right)
    return kdb.Box(left, bottom, right, top)


def build_box_fixture(
    path: Path, box: kdb.Box, *, dbu: float = 0.001, cell: str = "TOP"
) -> None:
    """Write a GDSII stream at ``dbu`` whose one cell ``cell`` draws ``box``
    on layer 66/20."""
    layout = kdb.Layout()
    layout.dbu = dbu
    layout.create_cell(cell).shapes(layout.layer(*WIDE_LAYER)).insert(box)
    write_layout(layout, str(path), RuntimeError)


def box_corners(path: Path, cell: str = "TOP") -> list[tuple[int, int, int, int]]:
    """Sorted ``(left, bottom, right, top)`` of every box ``cell`` of the
    stream at ``path`` draws on layer 66/20."""
    layout = read(path)
    shapes = layout.cell(cell).shapes(layout.layer(*WIDE_LAYER))
    return sorted(
        (s.box.left, s.box.bottom, s.box.right, s.box.top)
        for s in shapes.each()
        if s.is_box()
    )
