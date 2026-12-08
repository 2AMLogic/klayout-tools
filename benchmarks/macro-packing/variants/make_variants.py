#!/usr/bin/env python3
"""Write ``variants.gds``, the layouts the variant case's children reference.

Each cell is one variant of a child of ``case.json``: its bounding box is the
declared rectangle, its ``LEAF`` instances sit at the declared ``leaves[]``
rectangles and a small li1 (67/20) pad marks every declared port. Running the
script again rewrites only the GDS timestamps; the geometry is fixed.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

ACTIVE = (65, 20)
LI1 = (67, 20)
PAD = 2
# cell name -> (rectangle, [(leaf lower-left)], [(port)])
CELLS = {
    "pair_tall": ((0, 0, 20, 50), [(0, 0), (0, 30)], [(0, 10), (20, 40)]),
    "pair_wide": ((0, 0, 50, 20), [(0, 0), (30, 0)], [(0, 10), (50, 10)]),
    "pad": ((0, 0, 80, 20), [], [(0, 10), (80, 10)]),
}


def write(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    active, li1 = layout.layer(*ACTIVE), layout.layer(*LI1)
    leaf = layout.create_cell("LEAF")
    leaf.shapes(active).insert(kdb.Box(0, 0, 20, 20))
    for name, (rect, leaves, ports) in CELLS.items():
        cell = layout.create_cell(name)
        x0, y0, x1, y1 = rect
        if not leaves:
            cell.shapes(active).insert(kdb.Box(x0, y0, x1, y1))  # a plain macro's body
        for lx, ly in leaves:
            cell.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(lx, ly)))
        for px, py in ports:
            # The pad reaches PAD nm inward from the port on its own edge.
            left = 0 if px == x0 else -PAD
            right = PAD if px == x0 else 0
            cell.shapes(li1).insert(kdb.Box(px + left, py - PAD, px + right, py + PAD))
    layout.write(str(path))


if __name__ == "__main__":
    write(Path(__file__).with_name("variants.gds").resolve())
