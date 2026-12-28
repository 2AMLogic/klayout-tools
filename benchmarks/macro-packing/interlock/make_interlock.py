#!/usr/bin/env python3
"""Write ``interlock.gds``, the layouts the interlock cases' children reference.

Each cell is one realizable rectangle of a child of ``interlock-case.json``,
``snug-case.json`` or ``exchange-case.json``: its bounding box is the declared
rectangle, its ``LEAF_wxh`` instances sit at the declared ``leaves[]``
rectangles and a small li1 (67/20) pad marks every declared port. A flexible
group's cell is drawn in the frame its declaration uses, so a declared
orientation is applied by the replay, never baked in here. Running the script
again rewrites only the GDS timestamps; the geometry is fixed.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

ACTIVE = (65, 20)
LI1 = (67, 20)
PAD = 2
# cell name -> (rectangle, [(leaf lower-left, leaf size)], [(port)])
CELLS = {
    # interlock cases: an L-shaped control group and its complement, both
    # offered with the notch mirrored, and a fixed analog pair.
    "ctl_open_tr": (
        (0, 0, 30, 32),
        [((0, 0), (30, 10)), ((0, 12), (10, 20))],
        [(0, 5), (30, 5)],
    ),
    "ctl_open_tl": (
        (0, 0, 30, 32),
        [((0, 0), (30, 10)), ((20, 12), (10, 20))],
        [(0, 5), (30, 5)],
    ),
    # drawn as placed after ``mirror_x``: the bars sit on the other side.
    "dll_a": (
        (0, 0, 30, 30),
        [((0, 20), (30, 10)), ((0, 0), (10, 20))],
        [(0, 25), (30, 25)],
    ),
    "dll_b": (
        (0, 0, 30, 30),
        [((0, 20), (30, 10)), ((20, 0), (10, 20))],
        [(0, 25), (30, 25)],
    ),
    "ana_pair_small": (
        (0, 0, 16, 8),
        [((0, 0), (8, 8)), ((8, 0), (8, 8))],
        [(0, 4), (16, 4)],
    ),
    # exchange case: two banks of unit blocks and a fixed analog column.
    "west_column": (
        (0, 0, 30, 64),
        [((0, 0), (30, 30)), ((0, 34), (30, 30))],
        [(0, 32), (30, 32)],
    ),
    "west_row": (
        (0, 0, 64, 30),
        [((0, 0), (30, 30)), ((34, 0), (30, 30))],
        [(0, 15), (64, 15)],
    ),
    "west_with_pa": (
        (0, 0, 64, 64),
        [
            ((0, 0), (30, 30)),
            ((34, 0), (30, 30)),
            ((0, 34), (30, 30)),
            ((34, 34), (30, 30)),
        ],
        [(0, 32), (64, 32)],
    ),
    "east_dc_dd": (
        (0, 0, 64, 30),
        [((0, 0), (30, 30)), ((34, 0), (30, 30))],
        [(0, 15), (64, 15)],
    ),
    "east_db_dc": (
        (0, 0, 64, 30),
        [((0, 0), (30, 30)), ((34, 0), (30, 30))],
        [(0, 15), (64, 15)],
    ),
    "ana_pair": (
        (0, 0, 30, 64),
        [((0, 0), (30, 30)), ((0, 34), (30, 30))],
        [(0, 32), (30, 32)],
    ),
}


def write(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    active, li1 = layout.layer(*ACTIVE), layout.layer(*LI1)
    leaves = {}
    for name, (rect, blocks, ports) in CELLS.items():
        cell = layout.create_cell(name)
        x0, y0, x1, y1 = rect
        for (lx, ly), (w, h) in blocks:
            key = (w, h)
            if key not in leaves:
                leaves[key] = layout.create_cell(f"LEAF_{w}x{h}")
                leaves[key].shapes(active).insert(kdb.Box(0, 0, w, h))
            cell.insert(kdb.CellInstArray(leaves[key].cell_index(), kdb.Trans(lx, ly)))
        for px, py in ports:
            # The pad reaches PAD nm inward from the port on its own edge.
            left = 0 if px == x0 else -PAD
            right = PAD if px == x0 else 0
            cell.shapes(li1).insert(kdb.Box(px + left, py - PAD, px + right, py + PAD))
    layout.write(str(path))


if __name__ == "__main__":
    write(Path(__file__).with_name("interlock.gds").resolve())
