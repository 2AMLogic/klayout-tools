"""Tests for the shared Verilog top-level parameter override helper
(issue #3466): script rendering, and the `klt equiv` side that consumes it."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from klayout_tools import equiv
from klayout_tools._verilog_params import (
    chparam_lines,
    read_verilog_line,
    synthesize_source_lines,
    validate_parameters,
)


def test_chparam_lines_empty_when_no_parameters():
    assert chparam_lines({}, "top") == []


def test_chparam_lines_renders_ints_and_quoted_strings():
    assert chparam_lines({"W": 8, "M": "fast", "N": -2}, "top") == [
        'chparam -set W 8 -set M "fast" -set N -2 top'
    ]


def test_validate_parameters_none_is_empty():
    assert validate_parameters(None, ValueError, "p") == {}


def test_equiv_side_validates_and_emits_parameters(tmp_path):
    rtl = tmp_path / "t.v"
    rtl.write_text("module t #(parameter W=4)(input [W-1:0] a); endmodule\n")
    side = equiv._resolve_side(
        {"sources": [str(rtl)], "top": "t", "parameters": {"W": 8}},
        str(tmp_path),
        "gold",
    )
    lines = equiv._side_prep_lines("gold", side, {})
    assert lines.index("chparam -set W 8 t") < lines.index("hierarchy -check -top t")

    with pytest.raises(equiv.EquivError, match="request.gold.parameters"):
        equiv._resolve_side(
            {"sources": [str(rtl)], "top": "t", "parameters": {"W": 1.5}},
            str(tmp_path),
            "gold",
        )


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_chparam_script_changes_elaboration_in_real_yosys(tmp_path):
    rtl = tmp_path / "t.v"
    rtl.write_text(
        'module t #(parameter W=4, parameter M="a")'
        "(input [W-1:0] a, output [W-1:0] y);\n"
        "  assign y = a;\nendmodule\n"
    )

    def wire_bits(parameters):
        script = tmp_path / "s.ys"
        out = tmp_path / "stat.txt"
        lines = [f"read_verilog {rtl}", *chparam_lines(parameters, "t")]
        lines += ["hierarchy -check -top t", "proc", f"tee -q -o {out} stat"]
        script.write_text("\n".join(lines) + "\n")
        subprocess.run(["yosys", "-q", "-s", str(script)], check=True)
        return next(
            int(ln.split()[0])
            for ln in out.read_text().splitlines()
            if "wire bits" in ln
        )

    assert wire_bits({}) < wire_bits({"W": 16, "M": "b"})


@pytest.mark.parametrize(
    "path, expected",
    [
        ("a.sv", "read_verilog -sv a.sv"),
        ("dir/A.SV", "read_verilog -sv dir/A.SV"),
        ("defs.svh", "read_verilog -sv defs.svh"),
        ("a.v", "read_verilog a.v"),
        ("noext", "read_verilog noext"),
    ],
)
def test_read_verilog_line_picks_front_end_by_extension(path, expected):
    assert read_verilog_line(path) == expected


def test_equiv_side_reads_sv_with_sv_front_end_and_v_plain(tmp_path):
    sv = tmp_path / "t.sv"
    v = tmp_path / "u.v"
    sv.write_text("module t(input logic a); endmodule\n")
    v.write_text("module u(input a); endmodule\n")
    side = equiv._resolve_side(
        {"sources": [str(sv), str(v)], "top": "t"}, str(tmp_path), "gold"
    )
    lines = equiv._side_prep_lines("gold", side, {})
    assert f"read_verilog -nowb -sv {sv}" in lines
    assert f"read_verilog -nowb {v}" in lines


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_sv_source_parses_in_real_yosys_with_sv_front_end(tmp_path):
    rtl = tmp_path / "c.sv"
    rtl.write_text(
        "module c(\n  input  logic clk,\n  input  logic d,\n"
        "  output logic q\n);\n  always_ff @(posedge clk) q <= d;\nendmodule\n"
    )
    script = tmp_path / "s.ys"
    script.write_text(f"{read_verilog_line(rtl)}\nhierarchy -check -top c\n")
    subprocess.run(["yosys", "-q", "-s", str(script)], check=True)


def test_chparam_lines_module_qualified_keys():
    assert chparam_lines({"W": 8, "sub.F": "i.hex", "sub.G": 2, "a.X": 1}, "top") == [
        "chparam -set W 8 top",
        "select -assert-any $abstract\\a",
        "chparam -set X 1 a",
        "select -assert-any $abstract\\sub",
        'chparam -set F "i.hex" -set G 2 sub',
    ]


def test_validate_parameters_accepts_qualified_and_rejects_deeper_keys():
    assert validate_parameters({"sub.F": 1}, ValueError, "p") == {"sub.F": 1}
    for bad in ("a.b.c", ".F", "sub.", "sub .F"):
        with pytest.raises(ValueError, match="module-qualified"):
            validate_parameters({bad: 1}, ValueError, "p")


def test_read_verilog_line_defers_only_for_qualified_parameters():
    assert read_verilog_line("t.sv", None, {"W": 1}) == "read_verilog -sv t.sv"
    assert (
        read_verilog_line("t.sv", None, {"sub.F": 1}) == "read_verilog -sv -defer t.sv"
    )


def test_read_verilog_line_strips_whitebox_only_when_asked():
    assert read_verilog_line("a.v") == "read_verilog a.v"
    assert read_verilog_line("a.v", no_whitebox=True) == "read_verilog -nowb a.v"
    assert (
        read_verilog_line("a.sv", {"A": None}, {"sub.W": 8}, no_whitebox=True)
        == "read_verilog -nowb -sv -defer -D A a.sv"
    )


def test_synthesize_source_lines_ends_with_the_whitebox_strip():
    assert synthesize_source_lines(["a.v"]) == [
        "read_verilog -nowb a.v",
        "setattr -mod -unset whitebox =A:whitebox",
    ]
    assert synthesize_source_lines(
        ["/a/x.v", "/a/y.sv"],
        {"A": None},
        {"sub.W": 8},
        {"/a/x.v": ("/inc",)},
        spell=lambda path: path.removeprefix("/a/"),
    ) == [
        "read_verilog -nowb -defer -D A -I/inc x.v",
        "read_verilog -nowb -sv -defer -D A y.sv",
        "setattr -mod -unset whitebox =A:whitebox",
    ]


@pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")
def test_deferred_whitebox_placeholder_needs_the_strip_to_be_selected(tmp_path):
    """Issue #10949: `-nowb` alone leaves `whitebox` on a `-defer` read's
    `$abstract` placeholder, which hides the module from the `select` that
    precedes a module-qualified `chparam`."""
    (tmp_path / "t.v").write_text(
        "(* whitebox *)\nmodule sub #(parameter W = 1)();\nendmodule\n"
        "module top();\n  sub u();\nendmodule\n"
    )
    read = read_verilog_line("t.v", None, {"sub.W": 2}, no_whitebox=True)
    check = ["select -assert-any $abstract\\sub"]

    def run(script):
        return subprocess.run(
            ["yosys", "-q", "-p", "; ".join(script)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )

    failed = run([read, *check])
    assert failed.returncode != 0
    assert "selection is empty" in failed.stderr
    assert (
        run([*synthesize_source_lines(["t.v"], None, {"sub.W": 2}), *check]).returncode
        == 0
    )


@pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")
def test_submodule_parameter_reaches_readmemh_in_real_yosys(tmp_path):
    (tmp_path / "t.sv").write_text(
        'module sub #(parameter F = "") (input logic [1:0] a, output logic [7:0] y);\n'
        "  logic [7:0] m [0:3];\n  initial $readmemh(F, m);\n  assign y = m[a];\n"
        "endmodule\n"
        "module top (input logic [1:0] a, output logic [7:0] y);\n"
        "  sub u(.a(a), .y(y));\nendmodule\n"
    )
    (tmp_path / "i.hex").write_text("01\n02\n03\n04\n")

    def run(parameters):
        script = [read_verilog_line("t.sv", None, parameters)]
        script += chparam_lines(parameters, "top") + ["hierarchy -check -top top"]
        return subprocess.run(
            ["yosys", "-q", "-p", "; ".join(script)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )

    assert run({"sub.F": "i.hex"}).returncode == 0
    missing = run({"nosuch.F": "i.hex"})
    assert missing.returncode != 0
    assert "selection is empty: $abstract\\nosuch" in missing.stdout + missing.stderr


# Issue #9770: a module-qualified override reads the RTL with `-defer`, so the
# modules stay abstract until `hierarchy` elaborates them. The combinational
# engine used to run `proc` before `hierarchy`, lower nothing, and let
# `miter -equiv` build a constant-`1` assertion -- a vacuous "equivalent".
_LEAF_RTL = """\
module leaf #(parameter INV=0)(input x, output y);
  assign y = x ^ INV;
endmodule
"""

_QUALIFIED = {"leaf.INV": 1}


def _comb_rtl(op: str) -> str:
    return (
        _LEAF_RTL
        + "module top(input a, input b, output reg z);\n"
        + "  wire bi;\n  leaf u(b, bi);\n"
        + f"  always @* z = a {op} bi;\n"
        + "endmodule\n"
    )


def _seq_rtl(expr: str) -> str:
    return (
        _LEAF_RTL
        + "module top(input clk, input di, output reg q);\n"
        + "  wire t;\n  leaf u(di, t);\n"
        + f"  always @(posedge clk) q <= {expr};\n"
        + "endmodule\n"
    )


def _run_equiv_request(tmp_path, gold_rtl, gate_rtl, gold_params, gate_params):
    (tmp_path / "gold.v").write_text(gold_rtl, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate_rtl, encoding="utf-8")
    request = {
        "engine": "yosys",
        "gold": {"sources": ["gold.v"], "top": "top", "parameters": gold_params},
        "gate": {"sources": ["gate.v"], "top": "top", "parameters": gate_params},
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return equiv.run_equiv(str(path))


def test_combinational_script_elaborates_each_side_before_proc(tmp_path):
    """Per side: read (deferred) -> chparam -> `hierarchy` -> `proc` ->
    `flatten`, so `proc` lowers the elaborated design and the sequential-scope
    guard sees real `$dff` cells."""
    for name in ("gold", "gate"):
        (tmp_path / f"{name}.v").write_text(_comb_rtl("&"), encoding="utf-8")
    side = lambda name: {  # noqa: E731
        "sources": [str(tmp_path / f"{name}.v")],
        "top": "top",
        "parameters": _QUALIFIED,
    }
    script = tmp_path / "comb.ys"
    equiv._write_script(
        script_path=str(script),
        gold=side("gold"),
        gate=side("gate"),
        port_map={},
        netlist_path=str(tmp_path / "comb.v"),
        sat_timeout_s=30,
    )
    lines = script.read_text(encoding="utf-8").splitlines()
    start = 0
    sides = 0
    for end, line in enumerate(lines):
        if not line.startswith("design -stash"):
            continue
        sides += 1
        section = lines[start:end]
        start = end + 1
        order = [
            next(i for i, ln in enumerate(section) if ln.startswith(prefix))
            for prefix in (
                "read_verilog -nowb -defer",
                "chparam -set INV 1 leaf",
                "hierarchy -check -top top",
                "proc",
                "flatten",
            )
        ]
        assert order == sorted(order), section
    assert sides == 2


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_qualified_override_inequivalent_pair_is_not_vacuously_equivalent(tmp_path):
    """Issue #9770 repro (a): z = a & bi vs z = a | bi, same `leaf.INV`."""
    report = _run_equiv_request(
        tmp_path, _comb_rtl("&"), _comb_rtl("|"), _QUALIFIED, _QUALIFIED
    )

    assert report["status"] == "counterexample"
    assert report["counterexample"]["diverging_outputs"] == ["z"]


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_qualified_override_is_applied_and_compared_not_ignored(tmp_path):
    """Positive/negative controls: with `leaf.INV=1` on gold only, gold's
    `leaf` inverts, so a gate that inverts inline is equivalent and one that
    passes the signal through is not."""
    gate_inverting = "module top(input a, input b, output reg z);\n"
    gate_inverting += "  always @* z = a & ~b;\nendmodule\n"
    gate_passthru = gate_inverting.replace("a & ~b", "a & b")

    same = _run_equiv_request(tmp_path, _comb_rtl("&"), gate_inverting, _QUALIFIED, {})
    assert same["status"] == "equivalent"

    differs = _run_equiv_request(
        tmp_path, _comb_rtl("&"), gate_passthru, _QUALIFIED, {}
    )
    assert differs["status"] == "counterexample"


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys not installed")
def test_qualified_override_clocked_pair_hits_sequential_scope_error(tmp_path):
    """Issue #9770 repro (b): the `select -assert-none` guard needs elaborated
    `$dff` cells to fire; it must, not report a vacuous proof."""
    with pytest.raises(equiv.EquivError, match="combinational-only MVP"):
        _run_equiv_request(
            tmp_path, _seq_rtl("t"), _seq_rtl("~t"), _QUALIFIED, _QUALIFIED
        )
