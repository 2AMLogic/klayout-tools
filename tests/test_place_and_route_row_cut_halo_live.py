"""Live (real OpenROAD + real gf180mcu) regression for the row cut around a
hard macro (issue #10203).

One small deterministic GF180 9-track design -- a 4-bit register, a hard
macro with its own wells near each lateral edge, standard-cell rows on both
sides of it -- routed twice with the macro, the floorplan and the seed held
constant. The only difference is the row-cut halo: OpenROAD's own 2 um
(what every run applied before this issue, restated explicitly) against the
library default. The DEF shows where the cut rows and their end caps end
up, and ``klt drc --deck gf180mcu`` on each merged GDS shows the
``nwell.space.1``/``nwell.enclosing.comp.1`` markers at the macro's lateral
edges -- 14 of them at the old clearance, none at the default -- while the
route itself reads ``status: "ok"`` with ``route_drc_violation_count: 0``
both times. Gated like the other real-toolchain tests in
``test_place_and_route.py`` (skipped, never failed, without both halves).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.lef_rule_skips import GF180MCU_SKIPPED_LEF_RULES, assert_lef_rule_skips
from klayout_tools import drc
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_cell_libraries import _TAPCELL_CELLS
from klayout_tools.place_and_route_row_cut_halo import (
    ENDCAP_NWELL_OVERHANG_UM,
    ROW_CUT_HALO_DEFAULTS,
)
from klayout_tools.place_and_route_well_overlap import _WARNING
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
_SITE_UM = 0.56
#: The macro: 22.4 x 25.2 um (40 x 5 sites), its edges on the site grid.
_MACRO_W, _MACRO_H = 22.4, 25.2
#: Site- and row-aligned, seven rows from the core's bottom, rows on both sides.
_MACRO_XY = (50.4, 40.32)
_CORE = (5.6, 5.04, 115.92, 106.24)
#: The deck rules the reporter's macro tripped at its lateral edges.
_RULES = ["nwell.space.1", "nwell.enclosing.comp.1"]
_NWELL, _COMP, _PPLUS = (21, 0), (22, 0), (31, 0)
_DBU = 2000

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
    """A hard macro whose own N-well starts 0.95 um inside each lateral edge
    and whose P-diffusion at each edge ends 0.62 um in: an end cap's well
    reaching 0.69 um into the outline leaves the well 0.26 um away (less
    than the deck's 0.60) and encloses the diffusion by 0.07 um (less than
    0.12). One well ending outside the outline breaks neither."""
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
    layers = {
        layer: layout.layer(kdb.LayerInfo(*layer)) for layer in (_NWELL, _COMP, _PPLUS)
    }

    def box(x1: float, y1: float, x2: float, y2: float) -> kdb.Box:
        return kdb.Box(*(round(v * _DBU) for v in (x1, y1, x2, y2)))

    for x1, x2 in ((0.95, 4.0), (_MACRO_W - 4.0, _MACRO_W - 0.95)):
        cell.shapes(layers[_NWELL]).insert(box(x1, 0.5, x2, _MACRO_H - 0.5))
    for x1, x2 in ((0.2, 0.62), (_MACRO_W - 0.62, _MACRO_W - 0.2)):
        cell.shapes(layers[_COMP]).insert(box(x1, 6.0, x2, _MACRO_H - 6.0))
        cell.shapes(layers[_PPLUS]).insert(
            box(x1 - 0.16, 5.84, x2 + 0.16, _MACRO_H - 5.84)
        )
    layout.write(str(work / "analog_block.gds"))


def _route(work: Path, library: dict | None) -> dict:
    """Synthesize the design, add the macro instance, route with the
    ``gf180mcu_9t_6M`` preset and (optionally) a ``library.tapcell``."""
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
            }
        ],
    )
    if library is not None:
        request["library"] = library
    return run_place_and_route(_write_request(work / "pnr_request.json", request))


#: ``request.library.tapcell`` restating the 9-track masters with OpenROAD's
#: own 2 um cut on both axes: the clearance every run applied before #10203.
_OLD_CLEARANCE = {
    "tapcell": {
        "master": _TAPCELL,
        "endcap": _ENDCAP,
        "distance_um": 15,
        "row_cut_halo": {"x_um": 2, "y_um": 2},
    }
}


def _tapcell_call(report: dict) -> str:
    script = Path(report["def_path"]).with_name("pnr_tiny_floorplan.tcl")
    calls = [
        line
        for line in script.read_text(encoding="utf-8").splitlines()
        if line.startswith("tapcell")
    ]
    assert len(calls) == 1
    return calls[0]


def _rows_beside_the_macro(report: dict) -> list[tuple[float, float, float]]:
    """``(x0, x1, y)`` in um of every DEF row that meets the macro's
    y-range: the pieces the cut left on its left and right."""
    x, y = _MACRO_XY
    def_text = Path(report["def_path"]).read_text(encoding="utf-8")
    rows = []
    for match in re.finditer(
        r"^ROW (\S+) GF018hv5v_green_sc9 (-?\d+) (-?\d+) \w+ "
        r"DO (\d+) BY 1 STEP (\d+) 0",
        def_text,
        re.MULTILINE,
    ):
        x0, y0, count, step = (int(v) for v in match.groups()[1:])
        if y <= y0 / _DBU < y + _MACRO_H:
            rows.append((x0 / _DBU, (x0 + count * step) / _DBU, y0 / _DBU))
    assert len(rows) == 2 * round(_MACRO_H / 5.04)
    return rows


def _edge_markers(report: dict) -> list[dict]:
    """The deck's ``_RULES`` hits on ``gds_path`` whose bbox lies inside the
    macro's y-range and within 1 um of one of its lateral edges."""
    markers = drc.run_drc(report["gds_path"], "gf180mcu", top="tiny", rules=_RULES)
    assert set(markers["rule_counts"]) <= set(_RULES)
    x, y = _MACRO_XY
    dbu = markers["dbu_um"]
    hits = []
    for violation in markers["violations"]:
        box = violation["bbox"]
        left, bottom, right, top = (
            box[k] * dbu for k in ("left", "bottom", "right", "top")
        )
        at_edge = (x - 1.5 <= left and right <= x + 1.5) or (
            x + _MACRO_W - 1.5 <= left and right <= x + _MACRO_W + 1.5
        )
        assert at_edge and y - 0.5 <= bottom and top <= y + _MACRO_H + 0.5, violation
        hits.append(violation)
    return hits


def _overlap_warnings(report: dict) -> list[str]:
    return [w for w in report["warnings"] if w.startswith(_WARNING)]


def _route_on_gate_variant(work: Path, library: dict | None) -> dict:
    """:func:`_route` on the 5LM variant the skip gate resolved. Without
    this, default PDK resolution may load a 3-metal variant's tech LEF and
    the preset's ``Metal5`` straps fail with PDN-1023 (issue #11134)."""
    root, variant = _REAL_GF180MCU_PNR_VARIANT
    # The fixtures are module-scoped, so not the function-scoped monkeypatch.
    with pytest.MonkeyPatch.context() as env:
        env.setenv("PDK_ROOT", root)
        env.setenv("PDK", variant)
        return _route(work, library)


@pytest.fixture(scope="module")
def old_clearance(tmp_path_factory) -> dict:
    return _route_on_gate_variant(tmp_path_factory.mktemp("old"), _OLD_CLEARANCE)


@pytest.fixture(scope="module")
def default_halo(tmp_path_factory) -> dict:
    return _route_on_gate_variant(tmp_path_factory.mktemp("default"), None)


# --------------------------------------------------------------------------- #
# The regression
# --------------------------------------------------------------------------- #


def test_installed_endcap_well_overhang_matches_the_table():
    """The default is derived from the end cap's LEF: pin the installed
    master's own N-well overhang against the table's 2.93 um."""
    root, variant = _REAL_GF180MCU_PNR_VARIANT
    lef = (Path(root) / variant / "libs.ref" / _9T / "lef" / f"{_9T}.lef").read_text(
        encoding="utf-8"
    )
    body = re.search(
        rf"MACRO {re.escape(_ENDCAP)}\n(.*?)END {re.escape(_ENDCAP)}", lef, re.S
    )
    rect = re.search(
        r"LAYER Nwell ;\s*RECT (-?[\d.]+) (-?[\d.]+) (-?[\d.]+) (-?[\d.]+)",
        body.group(1),
    )
    assert rect is not None
    assert -float(rect.group(1)) == ENDCAP_NWELL_OVERHANG_UM[_9T] == 2.93
    assert ROW_CUT_HALO_DEFAULTS[_9T]["x_um"] > 2.93 + 0.6


def test_old_clearance_leaves_the_endcap_wells_inside_the_macro(old_clearance):
    report = old_clearance
    assert report["stage_reached"] == "route"
    assert_lef_rule_skips(report, GF180MCU_SKIPPED_LEF_RULES, check_warnings=False)
    assert report["route_drc_violation_count"] == 0
    assert _tapcell_call(report).endswith("-halo_width_x 2 -halo_width_y 2")
    assert report["power"]["row_cut_halo_um"] == {"x_um": 2, "y_um": 2}

    x = _MACRO_XY[0]
    rows = _rows_beside_the_macro(report)
    # 2 um, snapped outward to the site grid: the row ends 2.24 um out.
    assert {round(x - x1, 2) for x0, x1, _ in rows if x0 < x} == {2.24}
    assert {round(x0 - (x + _MACRO_W), 2) for x0, _, _ in rows if x0 > x} == {2.24}

    markers = _edge_markers(report)
    assert {m["rule"] for m in markers} == set(_RULES)
    assert len(markers) == 14
    block = report["physical_only_well_overlap"]
    assert block["status"] == "overlap"
    # At least the end cap of every row beside the macro, on both edges.
    assert block["count"] >= len(rows)
    assert {o["master"] for o in block["overlaps"]} == {_ENDCAP}
    assert {
        o["bbox_um"][2] == x or o["bbox_um"][0] == x + _MACRO_W
        for o in block["overlaps"]
    }
    assert all(o["macro"] == "u_macro" for o in block["overlaps"])
    warnings = _overlap_warnings(report)
    assert len(warnings) == 1
    assert f"{block['count']} {_ENDCAP} instances beside macro 'u_macro'" in warnings[0]


def test_default_halo_clears_the_endcap_wells_from_the_macro(default_halo):
    report = default_halo
    assert report["stage_reached"] == "route"
    assert_lef_rule_skips(report, GF180MCU_SKIPPED_LEF_RULES, check_warnings=False)
    assert report["route_drc_violation_count"] == 0
    call = _tapcell_call(report)
    assert call.endswith("-halo_width_x 4.0") and "-halo_width_y" not in call
    assert report["power"]["row_cut_halo_um"] == {"x_um": 4.0, "y_um": None}
    # The tap pitch is untouched (#9238).
    assert "-distance 15 -tapcell_master" in call
    assert report["power"]["endcap_master"] == _ENDCAP
    assert report["power"]["placed"]["endcaps"] > 0

    x = _MACRO_XY[0]
    rows = _rows_beside_the_macro(report)
    # 4 um, snapped outward to the site grid: the row ends 4.48 um out, so
    # the end cap's 2.93 um well ends 1.55 um outside the outline.
    assert {round(x - x1, 2) for x0, x1, _ in rows if x0 < x} == {4.48}
    assert {round(x0 - (x + _MACRO_W), 2) for x0, _, _ in rows if x0 > x} == {4.48}

    assert _edge_markers(report) == []
    assert report["physical_only_well_overlap"] == {
        "status": "clear",
        "reason": None,
        "layer": [21, 0],
        "count": 0,
        "overlaps": [],
    }
    assert _overlap_warnings(report) == []
    assert os.path.isfile(report["gds_path"])
