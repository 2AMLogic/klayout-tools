"""Module hierarchy and unused sources on a real Yosys (issues #10755,
#10945, #11289).

`klt synthesize` on the designs the issues filed: `top` wraps `leaf`, whose
inferred memory was lowered to flip-flops and multiplexers (#10755); and a
top over two leaves with a third named source it never instantiates
(#10945). Optional: each skips unless `yosys` and the gf180mcu 9t5v0
`tt_025C_3v30` liberty are installed.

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
from klayout_tools._digest import ordered_content_hash
from klayout_tools.synthesize import (
    check_synthesize_report,
    rerun_synthesize_report,
    run_synthesize,
)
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

_HIERARCHICAL_SOURCES = ("top2.v", "leaf.v", "leaf_b.v", "unused.v")
_LEAF_RTL, _ = _REPRO_RTL.split("module top", 1)
_LEAF_B_RTL = _LEAF_RTL.replace("r2 <= r2 ^ a", "r2 <= r2 + a").replace(
    "module leaf ", "module leaf_b "
)
_UNUSED_RTL = _LEAF_RTL.replace("module leaf ", "module unused ")
_TOP2_RTL = (
    "module top (input clk, input [3:0] a, output [7:0] q);\n"
    "    wire [7:0] qa, qb;\n"
    "    leaf u_a (.clk(clk), .a(a), .q(qa));\n"
    "    leaf_b u_b (.clk(clk), .a(a), .q(qb));\n"
    "    assign q = qa + qb;\n"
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


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    _REAL_GF180_VARIANT is None,
    reason="no real gf180mcu_fd_sc_mcu9t5v0 liberty resolves via list_pdks() here",
)
def test_live_named_source_the_top_does_not_use_is_reported(tmp_path, monkeypatch):
    """The issue #10945 design on real Yosys. The request names `unused.v`,
    nothing instantiates it, and the report says so under its request-relative
    name. The same files in another order then move the ordered pin alone --
    the committed netlist is still the one on disk -- in cheap mode and in a
    rerun, and a request without the unused source has nothing to report."""
    root, variant = _REAL_GF180_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / ".git").mkdir()
    (tmp_path / "top2.v").write_text(_TOP2_RTL, encoding="utf-8")
    (tmp_path / "leaf.v").write_text(_LEAF_RTL, encoding="utf-8")
    (tmp_path / "leaf_b.v").write_text(_LEAF_B_RTL, encoding="utf-8")
    (tmp_path / "unused.v").write_text(_UNUSED_RTL, encoding="utf-8")
    request_path = tmp_path / "request.json"
    report_path = tmp_path / "top.synth.json"

    def request(sources) -> str:
        request_path.write_text(
            json.dumps(
                {
                    "schema": "klt.synthesize.request/1",
                    "engine": "yosys",
                    "sources": list(sources),
                    "hdl_toplevel": "top",
                    "pdk": {"cell_library": _CELL_LIBRARY, "corner": _CORNER},
                }
            ),
            encoding="utf-8",
        )
        return str(request_path)

    report = run_synthesize(request(_HIERARCHICAL_SOURCES))
    report_path.write_text(json.dumps(report), encoding="utf-8")

    assert report["status"] == "ok"
    assert report["sources_unused"] == [{"path": "unused.v", "scope": "request"}]
    assert [row["module"] for row in report["modules"]] == ["leaf", "leaf_b", "top"]
    assert report["provenance"]["input"]["ordered_content_hash"] == (
        ordered_content_hash([str(tmp_path / name) for name in _HIERARCHICAL_SOURCES])
    )

    checked = check_synthesize_report(str(report_path), request(_HIERARCHICAL_SOURCES))
    assert (checked["status"], checked.get("skipped")) == ("match", None)
    assert len(checked["checks"]) == 7

    reordered = request(reversed(_HIERARCHICAL_SOURCES))
    checked = check_synthesize_report(str(report_path), reordered)
    assert checked["status"] == "drifted"
    assert [c["field"] for c in checked["checks"] if not c["match"]] == [
        "provenance.input.ordered_content_hash"
    ]

    rerun = rerun_synthesize_report(str(report_path), reordered)
    assert rerun["status"] == "drifted"
    assert "provenance.input.ordered_content_hash" in {
        entry["field"] for entry in rerun["drift"]
    }

    assert run_synthesize(request(_HIERARCHICAL_SOURCES[:3]))["sources_unused"] == []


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
