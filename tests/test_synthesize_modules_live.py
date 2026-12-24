"""The issue's reproduction on a real Yosys (issue #10755).

`klt synthesize` on the design the issue filed: `top` wraps `leaf`, whose
inferred memory was lowered to flip-flops and multiplexers. Optional: it
skips unless `yosys` and the gf180mcu 9t5v0 `tt_025C_3v30` liberty are
installed.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest

from klayout_tools import pdk as pdk_module
from klayout_tools.synthesize import run_synthesize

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
