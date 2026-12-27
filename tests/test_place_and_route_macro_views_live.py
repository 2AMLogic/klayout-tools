"""Live (real OpenROAD + real sky130A) two-level composition (issue #11290).

One small block is hardened once -- routed, its SPEF extracted, and a
Liberty timing model written per swept corner -- and the result is stamped
twice into a parent through ``request.macros[]``: the one ``gds``, the one
abstract LEF, and the per-corner ``lib`` map the child's report hands over.
The parent sweeps the same two corners and merges its DEF with the child's
GDS twice. Checked on the real engine: every model passes ``klt liberty
check`` against the LEF, the parent times both corners, its GDS holds the
child master once with two instances, and the standard cells the child's
GDS carries are not laid over the library's own copies.

Gated like the other real-toolchain tests: ``_LIVE_ONLY`` skips without a
live ``openroad`` and a ``PDK_ROOT`` sky130A install, and registers the test
in the ``post-route-sta-live`` CI lane (``-m live_openroad``).
"""

from __future__ import annotations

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

_CHILD = """\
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

_PARENT = """\
module ctr2 (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       start,
    output wire [7:0] q0,
    output wire [7:0] q1,
    output wire       done
);
    wire zero0;
    ctr8 u_lo (.clk(clk), .rst_n(rst_n), .en(start), .q(q0), .zero(zero0));
    ctr8 u_hi (.clk(clk), .rst_n(rst_n), .en(zero0 & start), .q(q1), .zero(done));
endmodule
"""


def _synthesize(work: Path, name: str, **request: object) -> str:
    """``klt synthesize`` ``<name>.v`` in ``work``; the mapped netlist path."""
    rtl = work / f"{name}.v"
    rtl.write_text({"ctr8": _CHILD, "ctr2": _PARENT}[name], encoding="utf-8")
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
    work = tmp_path / "child"
    work.mkdir()

    # The child: one routed layout, one SPEF, one timing model per corner.
    child = run_place_and_route(
        _write_request(
            work / "pnr.json",
            _base_request(
                netlist=_synthesize(work, "ctr8"),
                hdl_toplevel="ctr8",
                pdk=_pdk(),
                macro_views=True,
                post_route_spef=True,
            ),
        )
    )
    assert child["status"] == "ok", child["warnings"]
    assert child["spef_sta"]["annotation_complete"]
    views = child["macro_views"]
    assert [model["corner"] for model in views["timing_models"]] == sorted(_CORNERS)
    assert {model["parasitics_source"] for model in views["timing_models"]} == {
        "post_route_spef"
    }
    assert not [w for w in child["warnings"] if w.startswith("macro_views:")]
    for model in views["timing_models"]:
        assert model["liberty_check"]["status"] == "pass"
        verdict = check_liberty([model["lib"]["path"]], lef=views["lef"]["path"])
        assert verdict["status"] == "pass", verdict["findings"]
    # The models differ by the Liberty each was built with, nothing else.
    hashes = {model["lib"]["content_hash"] for model in views["timing_models"]}
    assert len(hashes) == len(_CORNERS)

    # The parent: the child's three views, as a `macros[]` entry per instance.
    lib = {model["corner"]: model["lib"]["path"] for model in views["timing_models"]}
    macro = {
        "lef": views["lef"]["path"],
        "gds": child["gds_path"],
        "lib": lib,
        "halo": 2,
    }
    width = _macro_size(views["lef"]["path"])
    parent_netlist = _synthesize(
        work,
        "ctr2",
        macros=[{key: macro[key] for key in ("lef", "lib", "gds")}],
    )
    parent = run_place_and_route(
        _write_request(
            work / "parent_pnr.json",
            _base_request(
                netlist=parent_netlist,
                hdl_toplevel="ctr2",
                pdk=_pdk(),
                floorplan={
                    "method": "explicit",
                    "die_area_um": [0, 0, 2 * width + 14, width + 14],
                    "core_area_um": [2, 2, 2 * width + 12, width + 12],
                    "site": "unithd",
                },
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

    # DEF-to-GDS merge: the child master once, placed twice, its leaf
    # library cells carrying the library's geometry exactly once -- not the
    # library's and the copy the child's own GDS brought along.
    merged = kdb.Layout()
    merged.read(parent["gds_path"])
    top = merged.cell("ctr2")
    placed = [inst for inst in top.each_inst() if inst.cell.name == "ctr8"]
    assert sorted(str(inst.trans) for inst in placed) == sorted(
        [str(kdb.Trans(5000, 5000)), str(kdb.Trans(round((width + 9) * 1000), 5000))]
    )
    child_gds = kdb.Layout()
    child_gds.read(child["gds_path"])
    shared = [
        cell
        for cell in merged.each_cell()
        if cell.name.startswith(f"{_CELL}__") and child_gds.cell(cell.name) is not None
    ]
    assert shared
    for cell in shared:
        assert _shapes(merged, cell) == _shapes(child_gds, child_gds.cell(cell.name))


def _macro_size(lef_path: str) -> float:
    """The abstract LEF's ``SIZE``, square blocks only: width in micrometres."""
    from klayout_tools.lef_header import read_lef_header

    macro = read_lef_header(lef_path)["macros"][0]
    assert macro["width_um"] is not None
    return float(macro["width_um"])
