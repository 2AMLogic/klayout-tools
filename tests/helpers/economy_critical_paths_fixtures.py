"""Shared fixtures for the ``klt economy --critical-paths`` tests
(issue #11305).

Test-scoped, not shipped (see ``helpers/__init__.py``). Layouts are drawn
with ``klayout.db`` at 1 nm dbu, after ``tests/test_economy.py``'s
convention: content on 1/0, whatever a test needs unselected on 99/0. The
tests hand-compute every expected chain, gap and slack beside the geometry
that produces it.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.cli import main
from klayout_tools.economy import economy_report

DBU = 0.001


def new_layout() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = DBU
    layout.layer(1, 0)
    layout.layer(99, 0)
    return layout


def cell(layout, name, boxes, layer=1) -> kdb.Cell:
    """``name`` drawing one box per ``(left, bottom, right, top)`` in dbu."""
    cell = layout.create_cell(name)
    for box in boxes:
        cell.shapes(layout.find_layer(layer, 0)).insert(kdb.Box(*box))
    return cell


def place(top, cell, x, y=0, *, rot=0, mirror=False, pitch=None, rows=None) -> None:
    """Insert ``cell`` at (x, y) dbu, optionally rotated/mirrored and as a
    two-row array with ``pitch`` (dx, dy) column steps and ``rows`` (count,
    dy)."""
    trans = kdb.Trans(rot, mirror, x, y)
    if pitch is None:
        top.insert(kdb.CellInstArray(cell.cell_index(), trans))
        return
    count, dy = rows
    top.insert(
        kdb.CellInstArray(
            cell.cell_index(),
            trans,
            kdb.Vector(*pitch),
            kdb.Vector(0, dy),
            count,
            2,
        )
    )


def row_layout(layout, cells_x, height=5000) -> kdb.Cell:
    """``TOP`` placing one 10 x ``height`` um cell per ``(name, x)`` in a row
    at y = 0."""
    top = layout.create_cell("TOP")
    for name, x in cells_x:
        place(top, cell(layout, name, [(0, 0, 10000, height)]), x)
    return top


def write(tmp_path, layout, name="block.gds") -> str:
    gds = str(tmp_path / name)
    layout.write(gds)
    return gds


def critical_paths(gds, **kwargs) -> dict:
    """The ``critical_paths`` block of the report, flag on."""
    return economy_report(gds, critical_paths=True, **kwargs)["critical_paths"]


def slack(block) -> dict[str, tuple[float, float]]:
    """``{contributor: (slack_x_um, slack_y_um)}``."""
    return {
        c["name"]: (c["slack_x_um"], c["slack_y_um"]) for c in block["contributors"]
    }


def assert_accounts(block, tight_bbox_um) -> None:
    """Spans plus gaps are the tight extent on each axis, within one dbu,
    and every gap is nonnegative."""
    for axis, extent in (("critical_path_x", "width"), ("critical_path_y", "height")):
        path = block[axis]
        assert abs(path["span_um"] - tight_bbox_um[extent]) <= DBU
        assert abs(path["covered_um"] + path["gap_um"] - path["span_um"]) <= DBU
        assert abs(sum(s["span_um"] for s in path["spans"]) - path["covered_um"]) <= DBU
        assert len(path["edges"]) == len(path["spans"]) - 1
        assert all(edge["gap_um"] >= 0.0 for edge in path["edges"])
    assert block["critical_path_x"]["spans"][0]["low_um"] == tight_bbox_um["left"]
    assert block["critical_path_y"]["spans"][0]["low_um"] == tight_bbox_um["bottom"]


def run_economy(capsys, gds, *extra) -> tuple[int, dict | None, str]:
    """Run ``klt economy`` on ``TOP`` with JSON output: ``(rc, payload, the
    stdout text)``, the payload ``None`` unless the run succeeded."""
    rc = main(["economy", gds, "--top", "TOP", *extra, "--format", "json"])
    captured = capsys.readouterr()
    return rc, (json.loads(captured.out) if rc == 0 else None), captured.out
