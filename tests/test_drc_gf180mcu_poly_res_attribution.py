"""Who owns an `HRES.*` marker (issue #11185): a gap between shapes of two
cells belongs to neither, so no cell waiver reaches it."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc
from test_drc_gf180mcu_poly_res import _draw, _resistor


@pytest.mark.parametrize(
    "rule_id, neighbour",
    [
        ("hres.separation.poly2.1", {"poly": [(-1260, 1600, 0, 2000)]}),
        ("hres.separation.comp.1", {"comp": [(0, 1600, 1000, 2200)]}),
    ],
)
def test_a_cell_waiver_cannot_reach_a_marker_between_two_cells(
    tmp_path, rule_id, neighbour
):
    """`RES` is clean on its own; the gap from its `Resistor` marker to a
    sibling's shape belongs to neither cell, so waiving `RES` hides nothing."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, geometry in (("RES", _resistor()), ("NEIGHBOUR", neighbour)):
        cell = layout.create_cell(name)
        _draw(cell, geometry)
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans()))
    path = tmp_path / "assembly.gds"
    layout.write(str(path))
    waivers = tmp_path / "waivers.json"
    waiver = {"cell": "RES", "rule": rule_id, "justification": "RES's own marker"}
    waivers.write_text(json.dumps({"waivers": [waiver]}))

    report = run_drc(str(path), "gf180mcu", waivers_file=str(waivers))

    assert report["status"] == "violations"
    assert [
        (v["source_cell"], v["source_path"])
        for v in report["violations"]
        if v["rule"] == rule_id
    ] == [(None, None)]
    assert [w["cell"] for w in report["unused_waivers"]] == ["RES"]
