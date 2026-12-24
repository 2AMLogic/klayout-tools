"""Live (real OpenROAD + real sky130A) regression for the tap cells inside a
macro keep-out blockage (issue #10925).

The reporter's reproducer: one hard macro with ``keepout: 8``, two logic
cells and a ``request.power`` block, run to ``"place"``. The blockage binds
the placer only -- ``tapcell`` reads neither ``halo`` nor ``keepout`` -- so
its tap cells land inside it: 14 of 74 at OpenROAD's default row cut, none
once ``library.tapcell.row_cut_halo`` cuts every row in the band on both axes
(OpenROAD ``26Q3-1510-g6cb3f2b704``, 2026-12-24). The response now counts
them in ``power.placed.tapcells_in_blockage`` and warns on a nonzero count,
where it used to answer ``status: "ok"`` with ``warnings: []``. Each count is
also checked against the DEF by hand, with the issue's own rule: a tap cell
is its placement point plus the master's LEF ``SIZE``, inside when its
intersection with the DEF's own ``BLOCKAGES`` rectangle has positive area.
Gated like the other real-toolchain tests in ``test_place_and_route.py``
(skipped, never failed, without ``openroad`` or a real ``sky130A`` install).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_blockage_audit import (
    _WARNING,
    blockage_overlap_warning,
)
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _base_request,
    _write_request,
)
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD

pytestmark = [
    pytest.mark.skipif(
        not _HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(
        _REAL_SKY130_PNR_VARIANT is None,
        reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves",
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]

_TAP = "sky130_fd_sc_hd__tapvpwrvgnd_1"
#: The tap master's LEF ``SIZE``, 0.46 x 2.72 um, in the DEF's units per um.
_TAP_W_DBU, _TAP_H_DBU = 460, 2720
#: The reporter's counts at the default row cut, as of OpenROAD
#: ``26Q3-1510-g6cb3f2b704``. A different count from another build means
#: ``tapcell``'s insertion moved, and the numbers ``docs/cli/place-and-route.md``
#: cites under "Macro keep-outs" need re-reading.
_TAPCELLS, _TAPCELLS_INSIDE = 74, 14

_MACRO_LEF = """VERSION 5.7 ;
MACRO blk
  CLASS BLOCK ;
  FOREIGN blk 0.000 0.000 ;
  ORIGIN 0.000 0.000 ;
  SIZE 27.6 BY 21.76 ;
  SYMMETRY X Y ;
  SITE unithd ;
END blk
END LIBRARY
"""

_NETLIST = """module tiny (input clk, input a, input b, output y);
  wire n0;
  sky130_fd_sc_hd__nand2_1 u0 (.A(a), .B(b), .Y(n0));
  sky130_fd_sc_hd__inv_1 u1 (.A(n0), .Y(y));
  blk u_blk ();
endmodule
"""

#: ``request.library.tapcell`` restated with a row cut that reaches the 8 um
#: keep-out on both axes, so every row in the band is cut and none crosses it.
_BOTH_AXES = {
    "tapcell": {
        "master": _TAP,
        "endcap": None,
        "distance_um": 14,
        "row_cut_halo": {"x_um": 8, "y_um": 8},
    }
}

_BLOCKAGE_RE = re.compile(
    r"^\s*-\s+PLACEMENT RECT \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \) ;$",
    re.MULTILINE,
)
_PLACED_RE = re.compile(
    rf"^\s*-\s+\S+\s+{re.escape(_TAP)}\s+[^;]*?\+\s*(?:PLACED|FIXED|COVER)"
    r"\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)",
    re.MULTILINE,
)


def _place(work: Path, library: dict | None) -> dict:
    """The reproducer, at the ``"place"`` stage: the first stage that writes
    a DEF, holding the tap cells the ``"floorplan"`` stage's own ``tapcell``
    call inserted."""
    (work / "blk.lef").write_text(_MACRO_LEF, encoding="utf-8")
    (work / "tiny.v").write_text(_NETLIST, encoding="utf-8")
    request = _base_request(
        netlist="tiny.v",
        hdl_toplevel="tiny",
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 110.4, 81.6],
            "core_area_um": [9.2, 8.16, 101.2, 73.44],
            "site": "unithd",
        },
        constraints={"clock_port": "clk", "clock_period_ns": 20.0},
        power={
            "power_net": "VDD",
            "ground_net": "VSS",
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "offset_um": 0,
                    "followpins": True,
                },
                {
                    "layer": "met4",
                    "width_um": 1.6,
                    "pitch_um": 27.14,
                    "offset_um": 13.57,
                },
                {"layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6},
            ],
        },
        macros=[
            {
                "instance": "u_blk",
                "lef": "blk.lef",
                "x_um": 27.6,
                "y_um": 24.48,
                "orientation": "R0",
                "keepout": 8,
            }
        ],
        target_stage="place",
    )
    if library is not None:
        request["library"] = library
    return run_place_and_route(_write_request(work / "pnr_request.json", request))


def _taps_inside(def_text: str) -> int:
    """Tap cells whose footprint overlaps the DEF's own placement blockage,
    counted by hand in integer DEF units."""
    bx1, by1, bx2, by2 = (int(v) for v in _BLOCKAGE_RE.search(def_text).groups())
    inside = 0
    for x, y in ((int(m[1]), int(m[2])) for m in _PLACED_RE.finditer(def_text)):
        inside += x < bx2 and bx1 < x + _TAP_W_DBU and y < by2 and by1 < y + _TAP_H_DBU
    return inside


def _blockage_warnings(report: dict) -> list[str]:
    return [w for w in report["warnings"] if w.startswith(_WARNING)]


def test_default_row_cut_leaves_tap_cells_inside_the_keepout(tmp_path):
    report = _place(tmp_path, None)
    assert report["status"] == "ok"
    assert report["schema_version"] == 1  # additive fields, no bump
    placed = report["power"]["placed"]
    assert placed["status"] == "complete"
    def_text = Path(placed["def_path"]).read_text(encoding="utf-8")
    assert placed["tapcells"] == _TAPCELLS
    assert _taps_inside(def_text) == _TAPCELLS_INSIDE
    assert placed["tapcells_in_blockage"] == _TAPCELLS_INSIDE
    # `sky130_fd_sc_hd` names no end-cap master, so none exists to be inside.
    assert placed["endcaps_in_blockage"] == 0
    assert _blockage_warnings(report) == blockage_overlap_warning(placed)
    assert len(_blockage_warnings(report)) == 1


def test_row_cut_on_both_axes_empties_the_keepout(tmp_path):
    report = _place(tmp_path, _BOTH_AXES)
    assert report["status"] == "ok"
    placed = report["power"]["placed"]
    def_text = Path(placed["def_path"]).read_text(encoding="utf-8")
    assert placed["tapcells"] > 0
    assert _taps_inside(def_text) == 0
    assert placed["tapcells_in_blockage"] == 0
    assert _blockage_warnings(report) == []
