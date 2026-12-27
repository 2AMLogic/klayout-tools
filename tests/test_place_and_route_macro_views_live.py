"""Live (real OpenROAD + real sky130A) hierarchical composition (issue #11290).

A leaf block is hardened; a child places it as a hard macro beside logic of
its own and is hardened in turn -- routed, its SPEF extracted, and a Liberty
timing model written per swept corner; and that one child layout is stamped
twice into a parent through ``request.macros[]``: the one ``gds``, the one
abstract LEF, and the per-corner ``lib`` map the child's report hands over.
Checked on the real engine: every model passes ``klt liberty check`` against
the LEF and its tables differ between corners, the child's LEF carries
obstructions, the parent times both corners, its GDS holds each hardened
master once, and no library cell the child's GDS carries is laid over, or
split from, the library's own copy.

Gated like the other real-toolchain tests: ``_LIVE_ONLY`` skips without a
live ``openroad`` and a ``PDK_ROOT`` sky130A install, and registers the test
in the ``post-route-sta-live`` CI lane (``-m live_openroad``).
"""

from __future__ import annotations

import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.liberty_check import check_liberty
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.synthesize import run_synthesize
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _base_request,
    _synth_netlist_path,
    _write_request,
)
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]
_CELL = "sky130_fd_sc_hd"

_LEAF = """\
module ctr8 (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       en,
    output wire [7:0] q,
    output wire       zero
);
    reg [7:0] count;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) count <= 8'h00;
        else if (en) count <= count + 8'h1;
    end
    assign q = count;
    assign zero = (count == 8'h00);
endmodule
"""

_CHILD = """\
module wrap8 (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       en,
    output reg  [7:0] q,
    output wire       zero
);
    wire [7:0] count;
    ctr8 u_core (.clk(clk), .rst_n(rst_n), .en(en), .q(count), .zero(zero));
    always @(posedge clk) q <= count ^ {8{en}};
endmodule
"""

_PARENT = """\
module top2 (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       start,
    output reg  [7:0] q0,
    output reg  [7:0] q1,
    output wire       done
);
    wire zero0;
    wire [7:0] d0, d1;
    wrap8 u_lo (.clk(clk), .rst_n(rst_n), .en(start), .q(d0), .zero(zero0));
    wrap8 u_hi (.clk(clk), .rst_n(rst_n), .en(zero0 & start), .q(d1), .zero(done));
    // Logic of the parent's own: global placement diverges on a single gate.
    always @(posedge clk) begin
        q0 <= d0 ^ {8{start}};
        q1 <= d1 ^ d0;
    end
endmodule
"""


def _synthesize(work: Path, name: str, **request: object) -> str:
    """``klt synthesize`` ``<name>.v`` in ``work``; the mapped netlist path."""
    rtl = work / f"{name}.v"
    sources = {"ctr8": _LEAF, "wrap8": _CHILD, "top2": _PARENT}
    rtl.write_text(sources[name], encoding="utf-8")
    synth_request = _write_request(
        work / f"{name}_synth.json",
        {
            "engine": "yosys",
            "sources": [rtl.name],
            "hdl_toplevel": name,
            "pdk": {"cell_library": _CELL, "corner": _CORNERS[0]},
            **request,
        },
    )
    report = run_synthesize(synth_request)
    return _synth_netlist_path(synth_request, name, report["run_id"])


def _pdk(**extra: object) -> dict[str, object]:
    return {
        "cell_library": _CELL,
        "corner": _CORNERS[0],
        "sweep_corners": _CORNERS,
        **extra,
    }


def _shapes(layout: kdb.Layout, cell: kdb.Cell) -> int:
    return sum(cell.shapes(index).size() for index in layout.layer_indexes())


def _harden(work: Path, name: str, **request: object) -> dict:
    """One routed block with its SPEF and per-corner views."""
    netlist = _synthesize(
        work,
        name,
        **(
            {"macros": [_blackbox(macro) for macro in request["macros"]]}
            if "macros" in request
            else {}
        ),
    )
    report = run_place_and_route(
        _write_request(
            work / f"{name}_pnr.json",
            _base_request(
                netlist=netlist,
                hdl_toplevel=name,
                pdk=_pdk(),
                macro_views=True,
                post_route_spef=True,
                **request,
            ),
        )
    )
    assert report["status"] == "ok", report["warnings"]
    complete = report["spef_sta"]["annotation_complete"]
    # Extraction over an embedded macro can leave a net on one of its pins
    # unannotated. That is never silent: the report must say the models were
    # not written from a fully annotated session.
    assert complete or "macros" in request
    assert complete != any("incomplete annotation" in w for w in report["warnings"])
    assert not [w for w in report["warnings"] if "finding(s)" in w]
    return report


def _blackbox(macro: dict) -> dict:
    return {key: macro[key] for key in ("lef", "lib", "gds")}


def _as_macro(report: dict) -> dict:
    """A hardened block's views as a ``macros[]`` entry, less its placement."""
    views = report["macro_views"]
    return {
        "lef": views["lef"]["path"],
        "gds": report["gds_path"],
        "lib": {m["corner"]: m["lib"]["path"] for m in views["timing_models"]},
        "halo": 2,
    }


def _floorplan(width: float, height: float) -> dict:
    return {
        "method": "explicit",
        "die_area_um": [0, 0, width, height],
        "core_area_um": [2, 2, width - 2, height - 2],
        "site": "unithd",
    }


@_LIVE_ONLY
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
@pytest.mark.slow
def test_child_timing_models_stamp_twice_into_a_multicorner_parent(
    tmp_path, monkeypatch
):
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    work = tmp_path / "work"
    work.mkdir()

    leaf = _harden(work, "ctr8")
    inner = _macro_size(leaf["macro_views"]["lef"]["path"])
    # The child: its own logic beside the leaf, hardened the same way.
    child = _harden(
        work,
        "wrap8",
        floorplan=_floorplan(inner + 40, inner + 14),
        macros=[{**_as_macro(leaf), "instance": "u_core", "x_um": 5, "y_um": 5}],
    )
    views = child["macro_views"]
    assert [model["corner"] for model in views["timing_models"]] == sorted(_CORNERS)
    assert {model["parasitics_source"] for model in views["timing_models"]} == {
        "post_route_spef"
    }
    for model in [views["lib"], *(m | m["lib"] for m in views["timing_models"])]:
        assert model["liberty_check"]["status"] == "pass"
        verdict = check_liberty([model["path"]], lef=views["lef"]["path"])
        assert verdict["status"] == "pass", verdict["findings"]
    # Characterised per corner: the delays differ, not only the library names.
    tables = {
        tuple(re.findall(r'"([^"]*)"', Path(m["lib"]["path"]).read_text()))
        for m in views["timing_models"]
    }
    assert len(tables) == len(_CORNERS)
    assert re.search(r"^\s*OBS\b", Path(views["lef"]["path"]).read_text(), re.M)

    # The parent: the child's three views, as a `macros[]` entry per instance.
    macro = _as_macro(child)
    width = _macro_size(views["lef"]["path"])
    height = _macro_size(views["lef"]["path"], "height_um")
    parent = run_place_and_route(
        _write_request(
            work / "parent_pnr.json",
            _base_request(
                netlist=_synthesize(work, "top2", macros=[_blackbox(macro)]),
                hdl_toplevel="top2",
                pdk=_pdk(),
                floorplan=_floorplan(2 * width + 14, height + 40),
                macros=[
                    {**macro, "instance": "u_lo", "x_um": 5, "y_um": 5},
                    {**macro, "instance": "u_hi", "x_um": width + 9, "y_um": 5},
                ],
            ),
        )
    )
    assert parent["status"] == "ok", parent["warnings"]
    assert parent["stage_reached"] == "route"
    assert [corner["name"] for corner in parent["corners"]] == sorted(_CORNERS)
    assert all(corner["setup_slack_ns"] is not None for corner in parent["corners"])

    # DEF-to-GDS merge: the child master once, placed twice, the leaf once
    # inside it, and each library cell carrying its geometry exactly once.
    merged = kdb.Layout()
    merged.read(parent["gds_path"])
    top = merged.cell("top2")
    placed = [inst for inst in top.each_inst() if inst.cell.name == "wrap8"]
    assert sorted(str(inst.trans) for inst in placed) == sorted(
        [str(kdb.Trans(5000, 5000)), str(kdb.Trans(round((width + 9) * 1000), 5000))]
    )
    assert [i.cell.name for i in merged.cell("wrap8").each_inst()].count("ctr8") == 1
    child_gds = kdb.Layout()
    child_gds.read(child["gds_path"])
    carried = [
        cell.name
        for cell in child_gds.each_cell()
        if cell.name == "ctr8" or cell.name.startswith(f"{_CELL}__")
    ]
    assert carried
    for name in carried:
        assert merged.cell(f"{name}$1") is None, name
        assert _shapes(merged, merged.cell(name)) == _shapes(
            child_gds, child_gds.cell(name)
        )


def _macro_size(lef_path: str, side: str = "width_um") -> float:
    """One side of the abstract LEF's ``SIZE``, in micrometres."""
    from klayout_tools.lef_header import read_lef_header

    macro = read_lef_header(lef_path)["macros"][0]
    assert macro[side] is not None
    return float(macro[side])
