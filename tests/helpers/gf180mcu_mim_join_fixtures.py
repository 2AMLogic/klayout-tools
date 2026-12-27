"""Plate layouts for the gf180mcu MiM lead-join regressions (`mim.space.1`)."""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.drc import run_drc

METAL4 = (46, 0)
FUSE_TOP = (75, 0)


def plate_layout_report(path, metal4, *, fusetop, rotation=0.0):
    """Write the ``Metal4`` shapes ``metal4`` under the ``FuseTop`` shape
    ``fusetop``, turn the whole layout by ``rotation`` degrees and return its
    ``run_drc`` report.

    ``metal4`` is merged before it is written, so a rotation turns one whole
    polygon and snaps its corners to the database grid the way a cell placed
    at an angle is snapped. It cannot open a seam between the shapes that
    make up the polygon, which would be a real gap and not the join under
    test.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal4_layer = layout.layer(*METAL4)
    layout.set_info(metal4_layer, kdb.LayerInfo(*METAL4, "Metal4"))
    fusetop_layer = layout.layer(*FUSE_TOP)
    layout.set_info(fusetop_layer, kdb.LayerInfo(*FUSE_TOP, "FuseTop"))

    plate_bearing = kdb.Region()
    for shape in metal4:
        plate_bearing.insert(shape)
    for polygon in plate_bearing.merged().each():
        top.shapes(metal4_layer).insert(polygon)
    top.shapes(fusetop_layer).insert(fusetop)
    if rotation:
        turn = kdb.ICplxTrans(1.0, rotation, False, 0, 0)
        top.shapes(metal4_layer).transform(turn)
        top.shapes(fusetop_layer).transform(turn)
    layout.write(str(path))
    return run_drc(str(path), "gf180mcu")
