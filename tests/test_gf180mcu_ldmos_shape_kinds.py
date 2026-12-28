"""Shapes the drain widening does not move must survive it (#8839).

``widen_ldmos_drain`` rewrites every layer of the cell. Boxes, polygons,
paths and texts are moved; every other kind of shape (edges, edge pairs)
is carried across unmoved, as fd_pr#59 does. Those are borrowed ``Shape``
handles into the layer being rewritten, and re-inserting one after
``Shapes.clear()`` crashes KLayout outright (SIGSEGV), so the check runs in a
subprocess: a regression fails here with the return code instead of taking
the pytest worker down with it.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys

#: Stock drain (220 dbu COMP and contact on x = 0), plus shapes that are not
#: moved. Layer 98/0 holds only an edge (the crash's smallest reproducer);
#: layer 99/0 mixes an edge, an edge pair and a box, so kept and moved shapes
#: are reinserted onto one layer.
_PROBE = """
import json

import klayout.db as kdb

from klayout_tools import gf180mcu_ldmos as ldmos

layout = kdb.Layout()
layout.dbu = 0.001
cell = layout.create_cell("probe")
cell.shapes(layout.layer(22, 0)).insert(kdb.Box(-110, -500, 110, 500))
cell.shapes(layout.layer(33, 0)).insert(kdb.Box(-110, -110, 110, 110))
lonely = layout.layer(98, 0)
mixed = layout.layer(99, 0)
cell.shapes(lonely).insert(kdb.Edge(-300, 0, 300, 0))
cell.shapes(mixed).insert(kdb.Edge(-300, 50, 300, 50))
cell.shapes(mixed).insert(
    kdb.EdgePair(kdb.Edge(-300, 100, 300, 100), kdb.Edge(-300, 200, 300, 200))
)
cell.shapes(mixed).insert(kdb.Box(100, 300, 200, 400))

fix = ldmos.fix_ldmos_drain(cell)


def kinds(index):
    out = []
    for shape in cell.shapes(index).each():
        if shape.is_edge():
            out.append(["edge", shape.edge.to_s()])
        elif shape.is_edge_pair():
            out.append(["edge_pair", shape.edge_pair.to_s()])
        else:
            out.append(["polygon", shape.polygon.bbox().to_s()])
    return sorted(out)


print(
    json.dumps(
        {
            "source": fix.source,
            "warning": fix.warning,
            "drain": ldmos.drain_comp_width(cell)[0],
            "lonely": kinds(lonely),
            "mixed": kinds(mixed),
        }
    )
)
"""


def test_fix_carries_edges_and_edge_pairs_across_unmoved():
    run = subprocess.run(
        [sys.executable, "-I", "-c", _PROBE],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert run.returncode == 0, (
        f"probe died with {signal.Signals(-run.returncode).name}"
        if run.returncode < 0
        else run.stderr
    )
    probe = json.loads(run.stdout)
    assert probe["source"] == "klt-substitute"
    assert probe["warning"] is None
    assert probe["drain"] == 360
    assert probe["lonely"] == [["edge", "(-300,0;300,0)"]]
    assert probe["mixed"] == sorted(
        [
            ["edge", "(-300,50;300,50)"],
            ["edge_pair", "(-300,100;300,100)/(-300,200;300,200)"],
            # The box is moved like any polygon: it lies right of x = 0, so
            # both vertices shift out by 0.07 um (70 dbu).
            ["polygon", "(170,300;270,400)"],
        ]
    )
