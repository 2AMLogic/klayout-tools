"""Compare the proof to the original casez and unpacked-array RTL."""

from __future__ import annotations

import subprocess

import pytest

from klayout_tools.equiv import run_equiv
from test_equiv_three_valued import _request, needs_tools

pytestmark = needs_tools

_HEAD = "module m(input [1:0] i, output y);\n"
_CASE = """\
module m(input [1:0] i, output reg y);
  always @* casez (i)
    2'b?0:   y = 0;
    2'b0?:   y = 1;
    default: y = 0;
  endcase
endmodule
"""
_ARRAY = (
    _HEAD
    + """\
  wire r [0:1];
  assign r[0] = 1'b0;
  assign r[1] = 1'b1;
  assign y = r[i];
endmodule
"""
)


def _truth_table(tmp_path, source):
    """Simulate the original RTL at all four defined inputs, in numeric order."""
    (tmp_path / "dut.v").write_text(source)
    (tmp_path / "tb.v").write_text(
        "module tb; reg [1:0] i; wire y; m dut(i, y); integer k;\n"
        "  initial for (k=0; k<4; k=k+1) begin\n"
        '    i=k; #1; $display("%b", y); end\nendmodule\n'
    )
    subprocess.run(
        ["iverilog", "-s", "tb", "-o", "sim.vvp", "dut.v", "tb.v"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    run = subprocess.run(
        ["vvp", "sim.vvp"], cwd=tmp_path, check=True, capture_output=True, text=True
    )
    return "".join(run.stdout.splitlines())


@pytest.mark.parametrize("field", ["three_valued", "ignore_gold_x"])
@pytest.mark.parametrize(
    ("gate_expr", "gate_outputs"),
    [("~i[1]", "1100"), ("i == 1", "0100")],
    ids=["mismatch", "same-function"],
)
def test_overlapping_casez_never_uses_the_parallel_lowering(
    tmp_path, field, gate_expr, gate_outputs
):
    gate = f"{_HEAD}assign y = {gate_expr};\nendmodule\n"
    assert _truth_table(tmp_path, _CASE) == "0100"
    assert _truth_table(tmp_path, gate) == gate_outputs

    report = run_equiv(_request(tmp_path, _CASE, gate, **{field: True}))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["casez_priority_unsupported"]
    assert report["counterexample"] is None
    if field == "ignore_gold_x":
        assert report["gold_x_outputs"] is None


def test_disjoint_casez_arms_keep_a_verdict(tmp_path):
    # Overlap between labels in one arm is harmless. The two arms have
    # different masks but disagree on a fixed bit.
    gold = _CASE.replace("2'b?0:", "2'b1?, 2'b10:").replace("2'b0?:", "2'b01:")
    gate = f"{_HEAD}assign y = i == 1;\nendmodule\n"
    assert _truth_table(tmp_path, gold) == _truth_table(tmp_path, gate) == "0100"

    assert (
        run_equiv(_request(tmp_path, gold, gate, three_valued=True))["status"]
        == "equivalent"
    )


@pytest.mark.parametrize("array_side", ["gold", "gate"])
@pytest.mark.parametrize("field", ["three_valued", "ignore_gold_x"])
def test_wire_array_address_can_exceed_its_lowered_width(tmp_path, array_side, field):
    other = f"{_HEAD}assign y = i[0];\nendmodule\n"
    assert _truth_table(tmp_path, _ARRAY) == "01xx"
    assert _truth_table(tmp_path, other) == "0101"

    sides = (_ARRAY, other) if array_side == "gold" else (other, _ARRAY)
    report = run_equiv(_request(tmp_path, *sides, assume="i >= 2", **{field: True}))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]
    assert report["counterexample"] is None
    if field == "ignore_gold_x":
        assert report["gold_x_outputs"] is None


def test_wire_array_with_a_constant_index_keeps_a_verdict(tmp_path):
    gold = _ARRAY.replace("y = r[i]", "y = r[1]")
    gate = f"{_HEAD}assign y = 1'b1;\nendmodule\n"

    assert (
        run_equiv(_request(tmp_path, gold, gate, three_valued=True))["status"]
        == "equivalent"
    )


def test_dynamic_wire_array_read_in_a_child_is_also_checked(tmp_path):
    gold = (
        _ARRAY.replace("module m(", "module child(")
        + _HEAD
        + "child u(i, y); endmodule\n"
    )
    gate = f"{_HEAD}assign y = i[0];\nendmodule\n"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]


@pytest.mark.parametrize("index", ["1'bx", "UNKNOWN"])
def test_scalarized_array_with_a_folded_unknown_index(tmp_path, index):
    gold = _ARRAY.replace("wire r", "localparam UNKNOWN = 1'bx; wire r")
    gold = gold.replace("y = r[i]", f"y = r[{index}]")
    gate = f"{_HEAD}assign y = 0;\nendmodule\n"
    assert _truth_table(tmp_path, gold) == "xxxx"

    report = run_equiv(_request(tmp_path, gold, gate, three_valued=True))

    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["memory_read_unsupported"]
