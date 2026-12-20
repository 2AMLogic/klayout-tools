#!/usr/bin/env python3
"""Write ``cells.gds``, the three cells the routed-candidate cases reference.

Each cell is one 10 x 10 um block: an ``activ`` body that fills its declared
rectangle and, where the block has a port, a met1 (68/20) pad on the port's
edge. The blocks are 300 nm apart in every arrangement the search meets, the
deck's diffusion spacing, so the only metal a route can use is the met1 the
pads are on. Running the script again rewrites only the GDS timestamps; the
geometry is fixed.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

ACTIV = (65, 20)
MET1 = (68, 20)
PAD = 600
# cell name -> (rectangle, [(pad)]) or (rectangle, []); a pad is [x0, y0, x1, y1].
CELLS = {
    "cap": ((0, 0, 10000, 10000), []),
    "sink": ((0, 0, 10000, 10000), [(0, 5200, PAD, 5800)]),
    "src": ((0, 0, 10000, 10000), [(10000 - PAD, 4700, 10000, 5300)]),
}


def write(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    activ, met1 = layout.layer(*ACTIV), layout.layer(*MET1)
    for name, (rect, pads) in CELLS.items():
        cell = layout.create_cell(name)
        cell.shapes(activ).insert(kdb.Box(*rect))
        for pad in pads:
            cell.shapes(met1).insert(kdb.Box(*pad))
    layout.write(str(path))


if __name__ == "__main__":
    write(Path(__file__).with_name("cells.gds").resolve())
