"""Module hierarchy on a real Yosys (issues #10755, #11289).

`klt synthesize` on the design #10755 filed: `top` wraps `leaf`, whose
inferred memory was lowered to flip-flops and multiplexers. Optional: it
skips unless `yosys` and the gf180mcu 9t5v0 `tt_025C_3v30` liberty are
installed.

`klt synthesize` on a design with two instances of one child module: the
mapped netlist keeps the child module and both instance names, which is what
lets `klt place-and-route` fence them as ``u_child_0/*`` (#11289). Skips
without `yosys` and a sky130_fd_sc_hd liberty.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from klayout_tools import pdk as pdk_module
from klayout_tools.synthesize import run_synthesize
from test_synthesize_latch_map_polarity import _find_real_library_variant

HAVE_YOSYS = shutil.which("yosys") is not None

_REPRO_RTL = (
    "module leaf (input clk, input [3:0] a, output [7:0] q);\n"
    "    reg [7:0] mem [0:15];\n"
    "    reg [7:0] r1;\n"
    "    reg [3:0] r2;\n"
    "    reg [5:0] r3;\n"
    "    always @(posedge clk) begin r1 <= r1 + a; r2 <= r2 ^ a; "
    "r3 <= {r2, a[1:0]} + r1[5:0]; mem[a] <= r1 ^ r3; end\n"
    "    assign q = mem[r2];\n"
    "endmodule\n"
    "module top (input clk, input [3:0] a, output [7:0] q);\n"
    "    leaf u_leaf (.clk(clk), .a(a), .q(q));\n"
    "endmodule\n"
)

_CELL_LIBRARY = "gf180mcu_fd_sc_mcu9t5v0"
_CORNER = "tt_025C_3v30"


def _find_real_gf180_variant() -> tuple[str, str] | None:
    """``(root, variant)`` of an install shipping the library's liberty
    view, or ``None`` -- the lookup `tests/test_synthesize.py`'s real GCD
    test makes, for the library the issue's reproduction names."""
    try:
        result = pdk_module.list_pdks()
    except Exception:
        return None
    for install in result["installs"]:
        for variant in install["variants"]:
            candidate = os.path.join(
                install["root"], variant["name"], "libs.ref", _CELL_LIBRARY, "lib"
            )
            if os.path.isdir(candidate):
                return install["root"], variant["name"]
    return None


_REAL_GF180_VARIANT = _find_real_gf180_variant()


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    _REAL_GF180_VARIANT is None,
    reason="no real gf180mcu_fd_sc_mcu9t5v0 liberty resolves via list_pdks() here",
)
def test_live_reproduction_leaf_row_is_the_whole_design(tmp_path, monkeypatch):
    """The issue's `klt synthesize` run, on whatever Yosys is installed:
    `memory_mapping` names `leaf` without a cost, and `modules` gives it.
    The `leaf` row has `instances: 1` and the design's area and cell count,
    which are also the top row's and the report's totals."""
    root, variant = _REAL_GF180_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(_REPRO_RTL, encoding="utf-8")
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "schema": "klt.synthesize.request/1",
                "engine": "yosys",
                "sources": ["top.v"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": _CELL_LIBRARY, "corner": _CORNER},
            }
        ),
        encoding="utf-8",
    )

    report = run_synthesize(str(request_path))

    assert report["status"] == "ok"
    assert report["memory_mapping"]["status"] == "lowered_to_logic"
    assert [row["module"] for row in report["memory_mapping"]["modules"]] == ["leaf"]
    assert [row["module"] for row in report["modules"]] == ["leaf", "top"]
    leaf, top = report["modules"]
    assert leaf["instances"] == 1
    assert leaf["instance_count"] == report["instance_count"] > 0
    assert leaf["area_um2"] == report["area_um2"] > 0
    assert leaf["sequential_area_um2"] == report["sequential_area_um2"]
    assert top["instances"] == 1
    assert (top["area_um2"], top["instance_count"]) == (
        report["area_um2"],
        report["instance_count"],
    )


#: Two instances of one child module (issue #11289): the shape a module-level
#: placement region is written against, as ``u_child_0/*``.
TWO_CHILD_RTL = """\
module child (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [7:0] a,
    input  wire [7:0] b,
    output reg  [7:0] q,
    output wire [7:0] y
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) q <= 8'b0;
        else q <= (a & b) ^ (a | b);
    end
    assign y = q ^ a;
endmodule

module top (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [7:0] a0,
    input  wire [7:0] b0,
    input  wire [7:0] a1,
    input  wire [7:0] b1,
    output wire [7:0] q0,
    output wire [7:0] q1,
    output wire [7:0] y0,
    output wire [7:0] y1
);
    child u_child_0 (.clk(clk), .rst_n(rst_n), .a(a0), .b(b0), .q(q0), .y(y0));
    child u_child_1 (.clk(clk), .rst_n(rst_n), .a(a1), .b(b1), .q(q1), .y(y1));
endmodule
"""

_REAL_SKY130_VARIANT = _find_real_library_variant("sky130_fd_sc_hd")

_MODULE_RE = re.compile(r"^module (\w+)\(.*?\);(.*?)^endmodule", re.S | re.M)
_CELL_RE = re.compile(r"^\s+(?P<module>\w+) (?P<instance>\S+) \(", re.M)


def two_child_synthesis(work: Path) -> dict:
    """`klt synthesize` on ``TWO_CHILD_RTL`` under sky130_fd_sc_hd; the caller
    sets ``PDK_ROOT``/``PDK`` first."""
    (work / "top.v").write_text(TWO_CHILD_RTL, encoding="utf-8")
    request_path = work / "synth_request.json"
    request_path.write_text(
        json.dumps(
            {
                "engine": "yosys",
                "sources": ["top.v"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            }
        ),
        encoding="utf-8",
    )
    return run_synthesize(str(request_path))


def synth_netlist(work: Path, report: dict) -> Path:
    """The mapped netlist `run_synthesize` wrote (its documented convention)."""
    return work / ".klt" / "synthesize" / report["run_id"] / "top_synth.v"


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None,
    reason="no real sky130_fd_sc_hd liberty resolves via list_pdks() here",
)
def test_live_mapped_netlist_keeps_child_instances(tmp_path, monkeypatch):
    """`synth -top` maps each module once and leaves the hierarchy: the child
    keeps its own cells under their own names, and the top holds nothing but
    the two child instances. After OpenROAD links this netlist each child
    cell is `<instance>/<cell>` -- the `u_child_0/*` prefix."""
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    report = two_child_synthesis(tmp_path)

    assert report["status"] == "ok"
    modules = dict(_MODULE_RE.findall(synth_netlist(tmp_path, report).read_text()))
    assert sorted(modules) == ["child", "top"]
    # The child holds every mapped cell, once under its own name; the report's
    # per-type census is exactly the child's.
    cells = _CELL_RE.findall(modules["child"])
    instances = [instance for _, instance in cells]
    assert cells and len(set(instances)) == len(instances)
    assert {module for module, _ in cells} == set(report["instance_counts_by_type"])
    # The top holds nothing but the two child instances, under their names.
    assert sorted(_CELL_RE.findall(modules["top"])) == [
        ("child", "u_child_0"),
        ("child", "u_child_1"),
    ]
    rows = {row["module"]: row["instances"] for row in report["modules"]}
    assert rows == {"child": 2, "top": 1}
