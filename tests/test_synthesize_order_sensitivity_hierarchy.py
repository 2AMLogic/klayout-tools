"""`klt synthesize --order-sensitivity` on a design whose registers sit
below the top module (issue #10756): the eligible declarations of every
module the design uses are permuted, each within its own module, and the
band is of the whole design's figures.

Split from `tests/test_synthesize_order_sensitivity.py` (the file-size
ratchet), whose helpers this imports. The engine is stubbed exactly as
there, with one addition: the as-written run's stats list the modules the
design uses, as Yosys's `stat -top` does, since that is where the
measurement reads them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize import run_synthesize
from klayout_tools.synthesize_declaration_order import same_line_multiset
from test_synthesize import (
    _REAL_SKY130_VARIANT,
    HAVE_YOSYS,
    _base_request,
    _script_output_paths,
)
from test_synthesize_order_sensitivity import _record_scripts, _request, _stub_variants

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LEAF_RTL = """\
module leaf (input clk, input rst_n, input [3:0] a, output [7:0] q);
    reg [7:0] mem [0:15];
    reg [7:0] r1;
    reg [3:0] r2;
    reg [5:0] r3;
    always @(posedge clk) begin
        r1 <= r1 + a; r2 <= r2 ^ a; r3 <= {r2, a[1:0]} + r1[5:0]; mem[a] <= r1 ^ r3;
    end
    assign q = mem[r2];
endmodule
"""
_MID_RTL = """\
module mid (input clk, input rst_n, input [3:0] a, output [7:0] q);
    reg [3:0] m1;
    reg [3:0] m2;
    reg [3:0] m3;
    always @(posedge clk) begin m1 <= m2 + a; m2 <= m1 ^ a; m3 <= m2 | a; end
    assign q = {m3, m1};
endmodule
"""
_COUNTER_RTL = """\
module counter #(parameter W = 8) (input clk, input rst_n, output [7:0] q);
    reg [W-1:0] cnt;
    reg [W-1:0] shadow;
    reg done;
    reg [3:0] extra;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin cnt <= 0; shadow <= 0; done <= 0; extra <= 0; end
        else begin
            cnt <= cnt + 1; shadow <= shadow ^ cnt;
            done <= &cnt; extra <= extra + cnt[3:0];
        end
    end
    assign q = cnt;
endmodule
"""
_IDLE_RTL = """\
module idle (input clk, input rst_n, input [3:0] a, output [7:0] q);
    reg [7:0] i1;
    reg [7:0] i2;
    always @(posedge clk) q <= i1 + i2;
endmodule
"""
_ONE_EACH_RTL = """\
module top (input clk, input rst_n, input [3:0] a, output [7:0] q);
    reg [7:0] t1;
    leaf u_leaf (.clk(clk), .rst_n(rst_n), .a(a), .q(q));
endmodule
module leaf (input clk, input rst_n, input [3:0] a, output [7:0] q);
    reg [7:0] l1;
    always @(posedge clk) q <= l1 + a;
endmodule
"""


def _wrapper(*cells: str) -> str:
    """A top module with no declarations of its own around `cells`: one
    instantiation per entry, each driving its own output."""
    ports = ", ".join(f"output [7:0] q{index}" for index in range(len(cells)))
    body = "".join(
        f"    {cell} u{index} (.clk(clk), .rst_n(rst_n), .a(a), .q(q{index}));\n"
        for index, cell in enumerate(cells)
    )
    header = f"module top (input clk, input rst_n, input [3:0] a, {ports});\n"
    return header + body + "endmodule\n"


def _design(tmp_path: Path, monkeypatch, files: dict[str, str]) -> str:
    """A request (see `_request`) reading `files`, `path -> text`, all
    written under `tmp_path`."""
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return _request(tmp_path, monkeypatch, sources=list(files), hdl_toplevel="top")


_BELOW = {"num_cells": 0, "area": 0.0}


def _stub_design(monkeypatch, modules: dict[str, dict], **variants) -> None:
    """`_stub_variants` for a top whose as-written stats list `modules`
    beside its own block: raw `stat -top` keys, so a module elaborated with
    overridden parameters appears under its derived `$paramod` name."""
    _stub_variants(monkeypatch, top="top", **variants)
    inner = synthesize.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd[:2] == ["yosys", "-s"] and re.search(r"synth_top(\.run)?\.ys$", cmd[2]):
            completed = inner(cmd, *args, **kwargs)
            stats_path, _ = _script_output_paths(cmd[2], cwd=kwargs.get("cwd"))
            stats = json.loads(Path(stats_path).read_text(encoding="utf-8"))
            stats["modules"].update(modules)
            Path(stats_path).write_text(json.dumps(stats), encoding="utf-8")
            return completed
        return inner(cmd, *args, **kwargs)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)


def _regs(lines: list[str]) -> list[int]:
    return [
        index for index, line in enumerate(lines) if line.strip().startswith("reg ")
    ]


def _staged(tmp_path: Path, index: int, name: str, run: str = "run") -> list[str]:
    path = tmp_path / run / "order_sensitivity" / f"variant_{index}" / name
    return path.read_text().split("\n")


def _assert_reordered(
    original: list[str], variant: list[str], moved: list[int]
) -> None:
    """`variant` is `original` with only the lines at `moved` reordered
    among themselves -- every other line, module boundaries included, is
    where it was."""

    def kept(lines: list[str]) -> list[str]:
        return [line for i, line in enumerate(lines) if i not in moved]

    assert same_line_multiset(original, variant)
    assert kept(variant) == kept(original)
    assert sorted(variant[i] for i in moved) == sorted(original[i] for i in moved)


def test_a_leaf_module_is_permuted_and_the_band_is_of_the_whole_design(
    tmp_path, monkeypatch
):
    request = _design(tmp_path, monkeypatch, {"top.v": _wrapper("leaf") + _LEAF_RTL})
    _stub_design(monkeypatch, {"\\leaf": _BELOW}, counts=[400, 300, 350])

    report = run_synthesize(request, order_sensitivity=3)
    block = report["sensitivity"]

    assert (report["status"], block["status"]) == ("ok", "ok")
    assert block["movable_declarations"] == 4
    assert [(v["index"], v["status"]) for v in block["variants"]] == [
        (0, "ok"),
        (1, "ok"),
        (2, "ok"),
    ]
    assert block["instance_count"] == {"min": 300, "median": 350, "max": 400}
    original = (tmp_path / "top.v").read_text().split("\n")
    moved = _regs(original)
    assert len(moved) == 4
    orders = set()
    for variant in block["variants"]:
        staged = _staged(tmp_path, variant["index"], "top.v")
        _assert_reordered(original, staged, moved)
        orders.add(tuple(staged[index] for index in moved))
    assert orders != {tuple(original[index] for index in moved)}


def test_an_unused_module_is_left_as_written_and_not_counted(tmp_path, monkeypatch):
    rtl = _wrapper("leaf") + _LEAF_RTL + _IDLE_RTL
    request = _design(tmp_path, monkeypatch, {"top.v": rtl})
    _stub_design(monkeypatch, {"\\leaf": _BELOW})

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert (block["status"], block["movable_declarations"]) == ("ok", 4)
    original = rtl.split("\n")
    for variant in block["variants"]:
        _assert_reordered(
            original, _staged(tmp_path, variant["index"], "top.v"), [4, 5, 6, 7]
        )


def test_rewritten_sources_are_staged_apart_each_read_with_its_own_include_dir(
    tmp_path, monkeypatch
):
    request = _design(
        tmp_path,
        monkeypatch,
        {
            "rtl/top.v": _wrapper("leaf", "mid"),
            "a/leaf.v": _LEAF_RTL,
            "b/leaf.v": _MID_RTL,
        },
    )
    _stub_design(monkeypatch, {"\\leaf": _BELOW, "\\mid": _BELOW})

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert (block["status"], block["movable_declarations"]) == ("ok", 7)
    leaf = (tmp_path / "a" / "leaf.v").read_text().split("\n")
    mid = (tmp_path / "b" / "leaf.v").read_text().split("\n")
    for variant in block["variants"]:
        index = variant["index"]
        trial = tmp_path / "run" / "order_sensitivity" / f"variant_{index}"
        _assert_reordered(leaf, (trial / "leaf.v").read_text().split("\n"), _regs(leaf))
        _assert_reordered(mid, (trial / "1_leaf.v").read_text().split("\n"), _regs(mid))
        assert variant["source_paths"] == [
            {"path": f"run/order_sensitivity/variant_{index}/{name}", "scope": "repo"}
            for name in ("leaf.v", "1_leaf.v")
        ]
        assert variant["source_path"] == variant["source_paths"][0]
        script = (trial / "synth_top.ys").read_text()
        assert f"read_verilog -nowb -I{tmp_path}/a {trial}/leaf.v\n" in script
        assert f"read_verilog -nowb -I{tmp_path}/b {trial}/1_leaf.v\n" in script
        assert f"read_verilog -nowb {tmp_path}/rtl/top.v\n" in script


def test_a_parameterized_module_is_permuted_once_however_it_is_instantiated(
    tmp_path, monkeypatch
):
    """The stats keys are what `stat -top` listed on Yosys 0.67 (captured
    live): the top and one derived module per distinct parameterisation."""
    request = _design(
        tmp_path,
        monkeypatch,
        {
            "counter.v": _COUNTER_RTL,
            "top.v": _wrapper(
                "counter #(.W(6))", "counter #(.W(6))", "counter #(.W(8))"
            ),
        },
    )
    six = "$paramod\\counter\\W=s32'00000000000000000000000000000110"
    eight = "$paramod\\counter\\W=s32'00000000000000000000000000001000"
    _stub_design(monkeypatch, {six: _BELOW, eight: _BELOW, "$genmodule\\x": _BELOW})

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert (block["status"], block["movable_declarations"]) == ("ok", 4)
    assert block["modules_not_permuted"] == ["$genmodule\\x"]
    original = (tmp_path / "counter.v").read_text().split("\n")
    for variant in block["variants"]:
        index = variant["index"]
        _assert_reordered(original, _staged(tmp_path, index, "counter.v"), [1, 2, 3, 4])
        assert [path["path"] for path in variant["source_paths"]] == [
            f"run/order_sensitivity/variant_{index}/counter.v"
        ]
        assert not (
            tmp_path / "run" / "order_sensitivity" / f"variant_{index}" / "top.v"
        ).exists()


def test_one_eligible_line_in_each_module_is_still_a_single_ordering(
    tmp_path, monkeypatch
):
    scripts = _record_scripts(monkeypatch)
    request = _design(tmp_path, monkeypatch, {"top.v": _ONE_EACH_RTL})
    _stub_design(monkeypatch, {"\\leaf": _BELOW})

    block = run_synthesize(request, order_sensitivity=3)["sensitivity"]

    assert (block["status"], block["movable_declarations"]) == (
        "no_movable_declarations",
        2,
    )
    assert block["instance_count"] is None and block["variants"] == []
    assert "top: 1, leaf: 1" in block["reason"]
    assert not [path for path in scripts() if "order_sensitivity" in path]

    mixed = _ONE_EACH_RTL.replace(
        "    reg [7:0] t1;\n", "    reg [7:0] t1;\n    reg [7:0] t2;\n"
    )
    request = _request(
        tmp_path, monkeypatch, run="mixed", rtl=mixed, hdl_toplevel="top"
    )
    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]
    assert (block["status"], block["movable_declarations"]) == ("ok", 3)
    for variant in block["variants"]:
        _assert_reordered(
            mixed.split("\n"),
            _staged(tmp_path, variant["index"], "gcd.v", run="mixed"),
            [1, 2],
        )


_TOP_REGS = "    reg [7:0] t1;\n    reg [7:0] t2;\n"
_GUARDED_LEAF = f"`ifdef ALT\n{_LEAF_RTL}`else\n{_LEAF_RTL}`endif\n"
_UNREADABLE_LEAVES = {
    "include": ("leaf", '`include "leaf.vh"\n', "\\leaf"),
    "macro": (
        "leaf",
        "`define LEAF(n) module n (input clk); endmodule\n`LEAF(leaf)\n",
        "\\leaf",
    ),
    "escaped": (
        "\\leaf.x ",
        _LEAF_RTL.replace("module leaf ", "module \\leaf.x "),
        "\\leaf.x",
    ),
    "declared_twice": ("leaf", _GUARDED_LEAF, "\\leaf"),
}


@pytest.mark.parametrize("case", list(_UNREADABLE_LEAVES))
def test_a_used_module_klt_cannot_permute_is_reported(tmp_path, monkeypatch, case):
    cell, leaf, key = _UNREADABLE_LEAVES[case]
    name = key[1:]
    top = _wrapper(cell).replace(");\n", ");\n" + _TOP_REGS, 1)
    request = _design(tmp_path, monkeypatch, {"top.v": top + leaf})
    _stub_design(monkeypatch, {key: _BELOW})

    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert (block["status"], block["reason"]) == ("ok", None)
    assert block["modules_not_permuted"] == [name]
    assert block["movable_declarations"] == 2
    original = (top + leaf).split("\n")
    for variant in block["variants"]:
        _assert_reordered(
            original, _staged(tmp_path, variant["index"], "top.v"), [1, 2]
        )

    request = _request(
        tmp_path, monkeypatch, run="bare", rtl=_wrapper(cell) + leaf, hdl_toplevel="top"
    )
    block = run_synthesize(request, order_sensitivity=2)["sensitivity"]

    assert (block["status"], block["movable_declarations"]) == (
        "no_movable_declarations",
        0,
    )
    assert block["modules_not_permuted"] == [name]
    assert block["reason"].startswith("no module klt could permute has 2 or more")
    assert block["reason"].endswith(f"exactly once: {name}")
    assert "()" not in block["reason"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None,
    reason="no real sky130_fd_sc_hd liberty resolves via list_pdks() on this machine",
)
def test_integration_real_yosys_permutes_the_modules_below_the_top(
    tmp_path, monkeypatch
):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(_wrapper("leaf", "mid") + _LEAF_RTL + _MID_RTL)
    request = tmp_path / "request.json"
    request.write_text(json.dumps(_base_request(sources=["top.v"], hdl_toplevel="top")))

    plain = run_synthesize(str(request))
    report = run_synthesize(str(request), order_sensitivity=3)
    block = report["sensitivity"]

    assert "sensitivity" not in plain
    assert (report["instance_count"], report["area_um2"]) == (
        plain["instance_count"],
        plain["area_um2"],
    )
    assert (block["status"], block["movable_declarations"], block["failed"]) == (
        "ok",
        7,
        0,
    )
    assert block["as_written"]["instance_count"] == plain["instance_count"]
    assert block["modules_not_permuted"] == []
    counts = [v["instance_count"] for v in block["variants"]]
    assert block["instance_count"] == {
        "min": min(counts),
        "median": sorted(counts)[1],
        "max": max(counts),
    }
