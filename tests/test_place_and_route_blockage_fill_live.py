"""Live (real OpenROAD + real gf180mcu) regression for the row sites a
macro keep-out blockage left empty (issue #10894).

One small deterministic GF180 9-track design -- a 4-bit register and a hard
macro beside it, with ``macros[0].keepout: 10`` -- routed once. The rows that
meet the macro are cut 4 um from it (``ROW_CUT_HALO_DEFAULTS``) while the
placement blockage reaches 10 um, so the piece between the macro's left edge
and the core edge is 31 sites wide, with its right-hand end cap inside the
blockage. ``tapcell`` pays no attention to a blockage: it puts the end cap
there and a tap cell one site to its left, and ``filler_placement`` -- which
does honor the blockage -- used to leave that site (and the rest of the piece
under the blockage) empty. Two gf180mcu cells one site (0.56 um) apart leave
0.16 um between their implants, which the stock deck reports as
``nplus.space.1``/``pplus.space.1`` while the route reads ``status: "ok"``
with ``route_drc_violation_count: 0``. Before the fix the same run gave 4 of
each, one per N-oriented cut row, plus an ``nwell.space.1`` further under the
blockage.

The route stage now drops the blockage for its ``filler_placement`` call and
restores it afterwards, so the DEF shows every site of every cut row piece
covered and the deck shows none of those markers. Gated like the other
real-toolchain tests in ``test_place_and_route.py`` (skipped, never failed,
without both halves).
"""

from __future__ import annotations

import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.lef_rule_skips import GF180MCU_SKIPPED_LEF_RULES, assert_lef_rule_skips
from klayout_tools import drc
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_cell_libraries import (
    _FILLER_CELLS,
    _TAPCELL_CELLS,
)
from klayout_tools.synthesize import run_synthesize
from test_place_and_route import (
    _GF180MCU_CELL_LIBRARY,
    _REAL_GF180MCU_PNR_VARIANT,
    _base_request,
    _synth_netlist_path,
    _write_request,
)
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD

pytestmark = [
    pytest.mark.skipif(
        not _HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(
        _REAL_GF180MCU_PNR_VARIANT is None,
        reason="no real 5LM gf180mcu_fd_sc_mcu9t5v0 install resolves",
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]

_9T = _GF180MCU_CELL_LIBRARY
_TAPCELL, _ENDCAP, _ = _TAPCELL_CELLS[_9T]
_FILLERS = frozenset(_FILLER_CELLS[_9T])
_SITE_UM = 0.56
_ROW_UM = 5.04
#: The DEF/LEF database unit of this stack: 2000 per um.
_DBU = 2000
#: The macro: 22.4 x 25.2 um (40 x 5 sites), its edges on the site grid.
_MACRO_W, _MACRO_H = 22.4, 25.2
#: Seven rows up from the core's bottom and 39 sites from its left edge, so
#: the piece `tapcell` leaves beside the macro is exactly the reporter's 31
#: sites (5.60 .. 22.96 um): an end cap at each end around a 27-site
#: (15.12 um) gap, just over the 15 um tap pitch, so the one tap cell it
#: takes lands with its right edge at 21.28 um, one site short of the
#: right-hand end cap.
_MACRO_XY = (27.44, 40.32)
_CORE = (5.6, 5.04, 115.92, 106.24)
#: The blockage: the footprint plus the keep-out on every side.
_BLOCKAGE_UM = (
    _MACRO_XY[0] - 10,
    _MACRO_XY[1] - 10,
    _MACRO_XY[0] + _MACRO_W + 10,
    _MACRO_XY[1] + _MACRO_H + 10,
)
#: The site and row pitches in DEF units (the tech LEF's 2000 per um).
_SITE_DBU = round(_SITE_UM * _DBU)
_ROW_DBU = round(_ROW_UM * _DBU)
#: Every row `tapcell` cuts, in DEF units: the five the macro covers and
#: the one touching it below and above (the y cut is OpenROAD's own 2 um
#: default). The macro sits on the 8th row up from the core's bottom.
_CUT_ROWS_DBU = [_ROW_DBU * row for row in range(7, 14)]
#: The deck rules a one-site gap between two gf180mcu cells trips.
_RULES = ["nplus.space.1", "pplus.space.1", "nwell.space.1"]
_NWELL = (21, 0)

_RTL = """\
module tiny (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [3:0] a,
    input  wire [3:0] b,
    output reg  [3:0] q,
    output wire [3:0] y
);
    assign y = a ^ b;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) q <= 4'b0;
        else q <= a & b;
    end
endmodule
"""


def _write_macro(work: Path) -> None:
    """A hard macro with one N-well inset 1 um from its outline."""
    (work / "analog_block.lef").write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n'
        "UNITS\n  DATABASE MICRONS 2000 ;\nEND UNITS\n"
        "MACRO analog_block\n"
        "  CLASS BLOCK ;\n"
        "  FOREIGN analog_block 0.000 0.000 ;\n"
        "  ORIGIN 0.000 0.000 ;\n"
        f"  SIZE {_MACRO_W} BY {_MACRO_H} ;\n"
        "  SYMMETRY X Y ;\n"
        "  SITE GF018hv5v_green_sc9 ;\n"
        "END analog_block\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )
    layout = kdb.Layout()
    layout.dbu = 1.0 / _DBU
    cell = layout.create_cell("analog_block")
    cell.shapes(layout.layer(kdb.LayerInfo(*_NWELL))).insert(
        kdb.Box(_DBU, _DBU, (_MACRO_W - 1) * _DBU, (_MACRO_H - 1) * _DBU)
    )
    layout.write(str(work / "analog_block.gds"))


@pytest.fixture(scope="module")
def routed(tmp_path_factory) -> dict:
    """Synthesize the design, add the macro, route with the
    ``gf180mcu_9t_6M`` preset and the 10 um keep-out."""
    work = tmp_path_factory.mktemp("keepout")
    (work / "tiny.v").write_text(_RTL, encoding="utf-8")
    synth_request = _write_request(
        work / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["tiny.v"],
            "hdl_toplevel": "tiny",
            "pdk": {"cell_library": _9T},
        },
    )
    synth_report = run_synthesize(synth_request)
    netlist = Path(_synth_netlist_path(synth_request, "tiny", synth_report["run_id"]))
    text = netlist.read_text(encoding="utf-8")
    end = text.rstrip().rfind("endmodule")
    (work / "tiny_macro.v").write_text(
        text[:end] + "  analog_block u_macro ();\n" + text[end:], encoding="utf-8"
    )
    _write_macro(work)
    request = _base_request(
        netlist="tiny_macro.v",
        hdl_toplevel="tiny",
        pdk={"cell_library": _9T},
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, _CORE[2] + 5.6, _CORE[3] + 5.04],
            "core_area_um": list(_CORE),
            "site": "GF018hv5v_green_sc9",
        },
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        constraints={"clock_port": "clk", "clock_period_ns": 10.0},
        power={"preset": "gf180mcu_9t_6M"},
        macros=[
            {
                "instance": "u_macro",
                "lef": "analog_block.lef",
                "gds": "analog_block.gds",
                "x_um": _MACRO_XY[0],
                "y_um": _MACRO_XY[1],
                "orientation": "R0",
                "keepout": 10,
            }
        ],
    )
    return run_place_and_route(_write_request(work / "pnr_request.json", request))


def _master_widths() -> dict[str, float]:
    """``SIZE`` width in um of every master in the installed cell LEF."""
    root, variant = _REAL_GF180MCU_PNR_VARIANT
    widths: dict[str, float] = {}
    master = None
    lef = (Path(root) / variant / "libs.ref" / _9T / "lef" / f"{_9T}.lef").read_text(
        encoding="utf-8"
    )
    for line in lef.splitlines():
        parts = line.split()
        if parts[:1] == ["MACRO"]:
            master = parts[1]
        elif parts[:1] == ["SIZE"] and master is not None:
            widths[master] = float(parts[1])
    return widths


def _def_text(report: dict) -> str:
    return Path(report["def_path"]).read_text(encoding="utf-8")


def _cut_row_pieces(def_text: str) -> list[tuple[int, int, int]]:
    """``(x0, x1, y)`` in DEF units of both pieces of every cut row."""
    pieces = []
    for match in re.finditer(
        r"^ROW (\S+) GF018hv5v_green_sc9 (-?\d+) (-?\d+) \w+ "
        r"DO (\d+) BY 1 STEP (\d+) 0",
        def_text,
        re.MULTILINE,
    ):
        x0, y0, count, step = (int(v) for v in match.groups()[1:])
        if y0 in _CUT_ROWS_DBU:
            pieces.append((x0, x0 + count * step, y0))
    assert sorted(piece[2] for piece in pieces) == sorted(_CUT_ROWS_DBU * 2)
    return pieces


def _instances(def_text: str, y: int | None = None) -> list[tuple[int, str, str]]:
    """``(x, master, name)`` in DEF units of every placed instance, in the
    row at ``y`` only when given, sorted by x."""
    return sorted(
        (int(match.group(3)), match.group(2), match.group(1))
        for match in re.finditer(
            r"^\s*- (\S+) (\S+) \+ SOURCE \S+ \+ (?:FIXED|PLACED) \( (-?\d+) "
            r"(-?\d+) \) \w+",
            def_text,
            re.MULTILINE,
        )
        if y is None or int(match.group(4)) == y
    )


def _uncovered_sites(def_text: str, pieces: list[tuple[int, int, int]]) -> list:
    """``(row y, site x0, site x1)`` in DEF units for every site of
    ``pieces`` no placed instance covers, with the instances' widths from
    the cell LEF."""
    widths = {master: round(width * _DBU) for master, width in _master_widths().items()}
    gaps = []
    for x0, x1, y in pieces:
        cursor = x0
        for x, master, _name in _instances(def_text, y):
            if not x0 <= x < x1:
                continue
            if x > cursor:
                gaps.append((y, cursor, x))
            cursor = max(cursor, x + widths[master])
        if cursor < x1:
            gaps.append((y, cursor, x1))
    return gaps


def _widths_dbu() -> dict[str, int]:
    return {master: round(width * _DBU) for master, width in _master_widths().items()}


def test_run_is_ok_and_the_blockage_is_still_in_the_def(routed):
    report = routed
    assert report["stage_reached"] == "route"
    assert_lef_rule_skips(report, GF180MCU_SKIPPED_LEF_RULES, check_warnings=False)
    assert report["route_drc_violation_count"] == 0
    assert report["macros"][0]["keepout"] == {
        "left": 10.0,
        "bottom": 10.0,
        "right": 10.0,
        "top": 10.0,
    }
    def_text = _def_text(report)
    x1, y1, x2, y2 = (round(v * _DBU) for v in _BLOCKAGE_UM)
    assert "BLOCKAGES 1 ;" in def_text
    assert f"PLACEMENT RECT ( {x1} {y1} ) ( {x2} {y2} ) ;" in def_text


def test_route_script_drops_the_blockage_around_filler_placement(routed):
    script = Path(routed["def_path"]).with_name("pnr_tiny_route.tcl")
    lines = script.read_text(encoding="utf-8").splitlines()
    blockage = "create_blockage -region {{{} {} {} {}}}".format(*_BLOCKAGE_UM)
    assert lines.count(blockage) == 1
    destroys = [i for i, line in enumerate(lines) if "odb::dbBlockage_destroy" in line]
    filler = next(
        i for i, line in enumerate(lines) if line.startswith("filler_placement")
    )
    assert len(destroys) == 1
    assert destroys[0] < filler
    assert lines[filler + 1 : filler + 3] == ["global_connect", blockage]


def test_tap_cell_and_end_cap_sit_inside_the_blockage(routed):
    """The precondition that made the gap unfillable: in the first cut row
    the keep-out begins left of the tap cell and of the piece's right end
    cap, and the two are one site apart."""
    def_text = _def_text(routed)
    first = _CUT_ROWS_DBU[0]
    left = [piece for piece in _cut_row_pieces(def_text) if piece[2] == first]
    assert left == [
        (round(_CORE[0] * _DBU), round(22.96 * _DBU), first),
        (round(54.32 * _DBU), round(_CORE[2] * _DBU), first),
    ]
    insts = [inst for inst in _instances(def_text, first) if inst[0] < left[0][1]]
    taps = [x for x, master, _ in insts if master == _TAPCELL]
    caps = [x for x, master, _ in insts if master == _ENDCAP]
    assert len(taps) == 1 and len(caps) == 2
    tap_x, cap_x = taps[0], max(caps)
    assert round(_BLOCKAGE_UM[0] * _DBU) < tap_x < cap_x
    assert cap_x - (tap_x + _widths_dbu()[_TAPCELL]) == _SITE_DBU


def test_every_site_of_the_cut_row_pieces_is_covered(routed):
    """The fix: no site of any piece the cut left beside the macro is empty,
    including the one between the tap cell and the end cap -- which a
    filler master now holds."""
    def_text = _def_text(routed)
    assert _uncovered_sites(def_text, _cut_row_pieces(def_text)) == []
    widths = _widths_dbu()
    insts = [
        inst
        for inst in _instances(def_text, _CUT_ROWS_DBU[0])
        if inst[0] < round(_MACRO_XY[0] * _DBU)
    ]
    tap_x = next(x for x, master, _ in insts if master == _TAPCELL)
    after_tap_x, after_tap, _ = next(inst for inst in insts if inst[0] > tap_x)
    assert after_tap_x == tap_x + widths[_TAPCELL]
    assert after_tap in _FILLERS
    assert widths[after_tap] == _SITE_DBU


def test_stock_deck_reports_no_implant_spacing_marker(routed):
    """``klt drc --deck gf180mcu`` on the merged GDS: none of the three
    rules the empty sites used to trip (4 + 4 + 1 markers before the fix)
    fires anywhere in the design."""
    markers = drc.run_drc(routed["gds_path"], "gf180mcu", top="tiny", rules=_RULES)
    assert markers["violations"] == []
    assert markers["rule_counts"] == {}
