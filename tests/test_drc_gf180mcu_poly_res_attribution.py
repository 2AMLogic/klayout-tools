"""Who owns an `HRES.*` marker (issue #11185) or a `PRES.*`/`LRES.*` one
(issue #11191): a gap between shapes of two cells belongs to neither, so no
cell waiver reaches it."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc
from test_drc_gf180mcu_poly_res import _resistor as _high_sheet
from test_drc_gf180mcu_poly_res_low_sheet import _draw
from test_drc_gf180mcu_poly_res_low_sheet import _resistor as _low_sheet


@pytest.mark.parametrize(
    "rule_id, neighbour, resistor, implant",
    [
        (
            "hres.separation.poly2.1",
            {"poly": [(-1260, 1600, 0, 2000)]},
            _high_sheet,
            None,
        ),
        (
            "hres.separation.comp.1",
            {"comp": [(0, 1600, 1000, 2200)]},
            _high_sheet,
            None,
        ),
        (
            "pres.separation.poly2.1",
            {"poly": [(0, 1500, 10000, 2000)]},
            _low_sheet,
            "pplus",
        ),
        (
            "lres.separation.comp.1",
            {"comp": [(2000, 1500, 4000, 2500)]},
            _low_sheet,
            "nplus",
        ),
    ],
)
def test_a_cell_waiver_cannot_reach_a_marker_between_two_cells(
    tmp_path, rule_id, neighbour, resistor, implant
):
    """`RES` is clean on its own; the gap from its body to a sibling's shape
    belongs to neither cell, so waiving `RES` hides nothing."""
    own = resistor(implant) if implant else resistor()
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, geometry in (("RES", own), ("NEIGHBOUR", neighbour)):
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
