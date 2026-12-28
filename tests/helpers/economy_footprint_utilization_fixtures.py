"""Shared fixtures for the ``klt economy --footprint-boundary`` tests
(issue #10496).

Used by ``tests/test_economy_footprint_utilization.py`` (what the block
measures) and ``tests/test_economy_footprint_utilization_cli.py`` (the
flags, errors and output contract). Test-scoped, not shipped (see
``helpers/__init__.py``).

Layouts are drawn with ``klayout.db`` at 1 nm dbu, after
``tests/test_economy.py``'s convention. Both of the issue's own examples
are here, and the tests hand-compute every expected area beside the
geometry that produces it.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.cli import main
from klayout_tools.economy import economy_report
from klayout_tools.economy_footprint_utilization import FootprintRequest

#: A [0,20] x [0,20] um boundary, and how the report echoes it.
BOUNDARY = (0.0, 0.0, 20.0, 20.0)
SQUARE = {
    "left": 0.0,
    "bottom": 0.0,
    "right": 20.0,
    "top": 20.0,
    "width": 20.0,
    "height": 20.0,
}

#: The three ``LEAF`` members under ``WRAP[0]``, by position.
MEMBER_NAMES = ["WRAP[0]/LEAF[0]", "WRAP[0]/LEAF[1]", "WRAP[0]/LEAF[2]"]


def single_leaf_layout(path) -> str:
    """The issue's first example: ``TOP`` draws a 20 x 20 um box on 100/0
    and places a 10 x 10 um ``LEAF`` (two 1 x 1 um squares on 1/0 at
    opposite corners) at (4, 5) um, so ``LEAF[0]`` spans (4, 5) - (14, 15)
    um and covers a quarter of ``BOUNDARY``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(100, 0)).insert(kdb.Box(0, 0, 20000, 20000))
    leaf = layout.create_cell("LEAF")
    li = layout.layer(1, 0)
    leaf.shapes(li).insert(kdb.Box(0, 0, 1000, 1000))
    leaf.shapes(li).insert(kdb.Box(9000, 9000, 10000, 10000))
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(4000, 5000)))
    layout.write(str(path))
    return str(path)


def rotated_array_layout(path, rot=kdb.Trans.R90, disp=(13000, 0), count=1) -> str:
    """The issue's second example: ``WRAP`` holds a three-member ``LEAF``
    array (10 x 10 um cells on 1/0, 5 um pitch) and ``TOP`` places ``WRAP``
    rotated 90 degrees at (13, 0) um, so the members span x = [3,13], [8,18]
    and [13,23] um, all at y = [5,15] um. ``count`` > 1 arrays ``WRAP``
    itself with a 30 um pitch; ``rot``/``disp`` replace its transform."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    li = layout.layer(1, 0)
    leaf = layout.create_cell("LEAF")
    leaf.shapes(li).insert(kdb.Box(0, 0, 10000, 10000))
    wrap = layout.create_cell("WRAP")
    wrap.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(5000, 0),
            kdb.Vector(0, -5000),
            kdb.Vector(0, 0),
            3,
            1,
        )
    )
    top = layout.create_cell("TOP")
    top.insert(
        kdb.CellInstArray(
            wrap.cell_index(),
            kdb.Trans(rot, *disp),
            kdb.Vector(30000, 0),
            kdb.Vector(0, 0),
            count,
            1,
        )
    )
    layout.write(str(path))
    return str(path)


def two_wrapper_layout(path) -> str:
    """``TOP`` holding wrapper ``COMP`` (leaves ``A`` at x = 0..2 um and
    ``B`` at x = 5..7 um, both 1 um tall) beside a 1 um ``GUARD`` square at
    x = 10; the names ``--attribute --flatten-wrappers`` reports are
    ``COMP[0]/A[0]``, ``COMP[0]/B[0]`` and ``GUARD[0]``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    li = layout.layer(1, 0)
    leaves = {}
    for name, x in (("A", 0), ("B", 5000)):
        cell = layout.create_cell(name)
        cell.shapes(li).insert(kdb.Box(0, 0, 2000, 1000))
        leaves[name] = (cell.cell_index(), x)
    guard = layout.create_cell("GUARD")
    guard.shapes(li).insert(kdb.Box(0, 0, 1000, 1000))
    comp = layout.create_cell("COMP")
    for index, x in leaves.values():
        comp.insert(kdb.CellInstArray(index, kdb.Trans(x, 0)))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(comp.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(guard.cell_index(), kdb.Trans(10000, 0)))
    layout.write(str(path))
    return str(path)


def block(gds, selectors, boundary=BOUNDARY, **kwargs) -> dict:
    """The ``footprint_utilization`` block of ``economy_report`` for
    ``selectors`` inside ``boundary``."""
    request = FootprintRequest(boundary, tuple(selectors))
    return economy_report(gds, footprint=request, **kwargs)["footprint_utilization"]


def flags(*selectors, boundary="0,0,20,20") -> tuple[str, ...]:
    """The ``--footprint-boundary``/``--footprint-select`` argv for a request."""
    return (
        "--footprint-boundary",
        boundary,
        *(part for name in selectors for part in ("--footprint-select", name)),
    )


def run_economy(capsys, gds, *extra) -> tuple[int, dict | None, str]:
    """Run the ``economy`` verb on ``TOP`` with JSON output; ``(rc, payload,
    stderr)``, the payload ``None`` unless the run succeeded."""
    rc = main(["economy", gds, "--top", "TOP", *extra, "--format", "json"])
    captured = capsys.readouterr()
    return rc, (json.loads(captured.out) if rc == 0 else None), captured.err
