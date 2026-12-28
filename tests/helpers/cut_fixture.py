"""Programmatic GDSII/OASIS fixtures for the ``klt cut`` tests (issue #9567).

Built with ``klayout.db`` at a 1 nm database unit -- no external corpus, no
PDK deck. One three-cell hierarchy covers every selector:

- ``CHILD``, in its own frame, holds the shapes a ``[10, 10, 20, 20]`` um
  window selects on the cut layer -- one inside, one straddling the window
  edge, a path, and one only touching the window boundary -- plus one
  outside, a label on the cut layer, and a shape on another layer at the same
  place as the inside box.
- ``TOP`` places ``CHILD`` once plainly and once as a rotated 2 x 1 array, and
  ``OTHER`` once, and draws a three-piece rail on the cut layer.
- ``OTHER`` is never named by a rule.

``build_rail_fixture`` is the minimal severed-rail negative control: one
top cell whose cut layer is a rail of three touching boxes.
"""

from __future__ import annotations

import klayout.db as kdb

DBU = 0.001
CUT = (71, 20)
OTHER_LAYER = (68, 20)
LABEL = (71, 5)
#: Removal window in CHILD's frame, in micrometres.
WINDOW = (10.0, 10.0, 20.0, 20.0)
#: Shape key of CHILD's one cut-layer shape outside ``WINDOW``.
OUTSIDE = ("box", 30000, 30000, 40000, 40000)


def build_fixture(path, *, oasis: bool = False) -> None:
    """Write the fixture to ``path``; GDSII, or OASIS when ``oasis`` is set."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    child = layout.create_cell("CHILD")
    other = layout.create_cell("OTHER")
    cut = layout.layer(*CUT)
    other_layer = layout.layer(*OTHER_LAYER)

    child.shapes(cut).insert(kdb.Box(11000, 11000, 12000, 12000))  # inside the window
    child.shapes(cut).insert(
        kdb.Polygon(
            [kdb.Point(18000, 18000), kdb.Point(24000, 18000), kdb.Point(21000, 24000)]
        )
    )  # straddles the window's right edge
    child.shapes(cut).insert(
        kdb.Path([kdb.Point(10500, 15000), kdb.Point(19500, 15000)], 500)
    )
    child.shapes(cut).insert(kdb.Box(5000, 12000, 10000, 13000))  # touches the boundary
    child.shapes(cut).insert(kdb.Box(30000, 30000, 40000, 40000))  # outside the window
    child.shapes(cut).insert(kdb.Text("M1LBL", kdb.Trans(15000, 19000)))
    child.shapes(other_layer).insert(kdb.Box(11000, 11000, 12000, 12000))  # other layer
    child.shapes(layout.layer(*LABEL)).insert(kdb.Text("PIN", kdb.Trans(15000, 15000)))

    for left, right in ((0, 5000), (5000, 10000), (10000, 20000)):
        top.shapes(cut).insert(kdb.Box(left, 0, right, 1000))
    top.shapes(other_layer).insert(kdb.Box(5000, 0, 10000, 1000))
    top.shapes(layout.layer(*LABEL)).insert(kdb.Text("VDD", kdb.Trans(2500, 500)))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(kdb.Vector(100000, 0))))
    top.insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(kdb.Trans.R90, kdb.Vector(200000, 0)),
            kdb.Vector(0, 30000),
            kdb.Vector(0, 0),
            2,
            1,
        )
    )
    top.insert(kdb.CellInstArray(other.cell_index(), kdb.Trans(kdb.Vector(0, 100000))))

    other.shapes(cut).insert(kdb.Box(0, 0, 10000, 10000))

    if oasis:
        options = kdb.SaveLayoutOptions()
        options.set_format_from_filename(str(path))
        layout.write(str(path), options)
    else:
        layout.write(str(path))


def build_rail_fixture(path) -> None:
    """One top cell, a rail of three touching cut-layer boxes: 0-5, 5-10 and
    10-20 um along x, 1 um tall."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    cut = layout.layer(*CUT)
    for left, right in ((0, 5000), (5000, 10000), (10000, 20000)):
        top.shapes(cut).insert(kdb.Box(left, 0, right, 1000))
    layout.write(str(path))


def build_multi_top_fixture(path) -> None:
    """Two top cells, one cut-layer box each."""
    layout = kdb.Layout()
    layout.dbu = DBU
    cut = layout.layer(*CUT)
    for name in ("TOP1", "TOP2"):
        layout.create_cell(name).shapes(cut).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(path))


def read(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def shape_key(shape):
    """A comparable tuple for one shape: kind plus its geometry or text."""
    if shape.is_text():
        text = shape.text
        return ("text", text.string, text.x, text.y)
    if shape.is_box():
        box = shape.box
        return ("box", box.left, box.bottom, box.right, box.top)
    if shape.is_path():
        path = shape.path
        return ("path", path.width, tuple((p.x, p.y) for p in path.each_point()))
    return ("polygon", tuple((p.x, p.y) for p in shape.polygon.each_point_hull()))


def geometry(layout, cell, pair=CUT):
    """Sorted shape keys of the cell's own non-text shapes on ``pair``."""
    shapes = layout.cell(cell).shapes(layout.find_layer(*pair))
    return sorted(shape_key(shape) for shape in shapes.each() if not shape.is_text())


def labels(layout, cell, pair=CUT):
    """Sorted strings of the cell's own labels on ``pair``."""
    shapes = layout.cell(cell).shapes(layout.find_layer(*pair))
    return sorted(shape.text.string for shape in shapes.each() if shape.is_text())


def instances(layout, cell="TOP"):
    """Sorted placements of the cell's own instances, by child name."""
    rows = []
    for inst in layout.cell(cell).each_inst():
        placed = inst.cell_inst.to_s().split(" ", 1)[1]
        rows.append(f"{layout.cell(inst.cell_index).name} {placed}")
    return sorted(rows)
