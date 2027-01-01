"""The FSM reset proof and named wires with bits nothing reads (#12421): constants
survive preparation, and the start compares a bit only where the induction does:
not where one side alone drives it, nor while the gold is ``x``."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from test_equiv_fsm_encoding import _COUNTER_RTL, _RING_RTL

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_TIES = """\
library(ties) {
  cell(TIE) {
    area : 1;
    pin(HI) { direction : output; function : "1"; }
    pin(LO) { direction : output; function : "0"; }
  }
  cell(BUF) {
    area : 1;
    pin(A) { direction : input; }
    pin(Y) { direction : output; function : "A"; }
  }
}
"""
_MAP = ".fsm top state\n.map 00 ---1\n.map 01 --1-\n.map 10 -1--\n.map 11 1---\n"

_GOLD = _COUNTER_RTL.replace(
    "endmodule",
    """\
  wire [3:0] padded;
  assign padded = {2'b00, done, done};
endmodule""",
)
_GOLD_CHILD = _COUNTER_RTL.replace(
    "endmodule",
    """\
  wire [3:0] padded;
  zero u(.o(padded[3:2]));
  assign padded[1:0] = {done, done};
endmodule
module zero(output [1:0] o);
  assign o = 2'b00;
endmodule""",
)
_GATE = _RING_RTL.replace(
    "endmodule",
    """\
  wire [3:0] padded;
  wire lo2, lo3;
  TIE t2(.LO(lo2));
  TIE t3(.LO(lo3));
  assign padded = {lo3, lo2, done, done};
endmodule""",
)


def _prove(tmp_path: Path, gold: str, gate: str) -> dict:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    (tmp_path / "ties.lib").write_text(_TIES, encoding="utf-8")
    (tmp_path / "fsm.enc").write_text(_MAP, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "fsm_encoding": "fsm.enc",
        "gold": {"top": "top", "sources": ["gold.v"]},
        "gate": {"top": "top", "sources": ["gate.v"], "liberty": "ties.lib"},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return run_equiv(str(path))


def _assert_every_pair_is_covered(report: dict, pairs: int) -> None:
    """A pair counts once, also where the check leaves out some of its bits."""

    coverage = dict(report["reset_check"]["coverage"])
    coverage.pop("paired_signals")
    assert coverage == dict.fromkeys(
        ("non_input_pairs", "asserted", "imported_asserts"), pairs
    )


@pytest.mark.parametrize("gold", [_GOLD, _GOLD_CHILD], ids=["literal", "submodule"])
def test_unread_tie_bits_prove_at_reset(tmp_path, gold):
    report = _prove(tmp_path, gold, _GATE)

    assert report["status"] == "equivalent", report["diagnostics"]
    # Two state bits, done, and all four bits of padded, including the ties.
    assert report["coverage"]["equiv_cells"] == {"total": 7, "proven": 7, "unproven": 0}
    assert report["reset_check"]["status"] == "proven"


# Synthesis removed the tie cells, so nothing drives padded[3:2] in the gate.
_GATE_NO_TIES = _RING_RTL.replace(
    "endmodule",
    "  wire [3:0] padded;\n  assign padded[1:0] = {done, done};\nendmodule",
)
# Cleanup removes the logic that nothing reads, here on the gold side.
_GOLD_UNREAD_LOGIC = _COUNTER_RTL.replace(
    "endmodule",
    """\
  wire [3:0] padded;
  assign padded = {^state, &state, done, done};
endmodule""",
)


@pytest.mark.parametrize(
    ("gold", "gate"),
    [
        (_GOLD, _GATE_NO_TIES),
        (_GOLD_CHILD, _GATE_NO_TIES),
        (_GOLD_UNREAD_LOGIC, _GATE),
    ],
    ids=["literal", "submodule", "undriven-gold"],
)
def test_bits_driven_on_one_side_only_are_not_compared_at_reset(tmp_path, gold, gate):
    report = _prove(tmp_path, gold, gate)

    assert report["status"] == "equivalent", report["diagnostics"]
    # Two state bits, done, and the two bits of padded driven on both sides.
    assert report["coverage"]["equiv_cells"] == {"total": 5, "proven": 5, "unproven": 0}
    assert report["reset_check"]["status"] == "proven"
    _assert_every_pair_is_covered(report, 3)  # state, done and padded


_GOLD_X = _GOLD.replace("2'b00", "2'bxx")


def test_a_gold_x_is_not_compared_with_a_tie_cell_at_reset(tmp_path):
    report = _prove(tmp_path, _GOLD_X, _GATE)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["coverage"]["equiv_cells"] == {"total": 7, "proven": 7, "unproven": 0}
    assert report["reset_check"]["status"] == "proven"


def test_a_gold_x_is_not_compared_with_an_unread_buffer_at_reset(tmp_path):
    gate = _GATE.replace("TIE t2(.LO(lo2));", "BUF t2(.A(done), .Y(lo2));")
    report = _prove(tmp_path, _GOLD_X, gate)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["status"] == "proven"


def _with_sel(rtl: str, body: str) -> str:
    return rtl.replace("output done", "output done, output o").replace(
        "endmodule", f"  wire [1:0] sel;\n  {body}\nendmodule"
    )


# A don't-care that is x only while the state machine is in its reset state.
_GOLD_SEL = _with_sel(
    _COUNTER_RTL,
    "assign sel = state == 2'd0 ? 2'bxx : 2'b00;"
    " assign o = done | (state == 2'd1 & sel[1]);",
)


@pytest.mark.parametrize(
    "sel",
    [
        "TIE t0(.LO(sel[0])); TIE t1(.LO(sel[1]));",
        "assign sel = 2'b00;",
        "BUF t0(.A(state[0]), .Y(sel[0])); TIE t1(.LO(sel[1]));",
    ],
    ids=["tie", "literal", "buffer"],
)
def test_a_gold_dont_care_in_the_reset_state_accepts_any_gate_value(tmp_path, sel):
    # The ring holds 4'b0001 in reset and sets state[0] in no other state.
    gate = _with_sel(_RING_RTL, f"{sel} assign o = done;")
    report = _prove(tmp_path, _GOLD_SEL, gate)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["status"] == "proven"
    _assert_every_pair_is_covered(report, 4)  # state, done, o and sel


def test_a_gold_bit_defined_in_the_reset_state_is_still_compared(tmp_path):
    """Each bit of sel is x in some state of the gold, sel[0] in the reset
    state. The flags hold their initial values, so every cell proves and only
    sel[1] in the reset state can refute the pair."""

    def with_flag(rtl: str, flag: str, value: int, sel: str) -> str:
        return _with_sel(
            rtl,
            f"""\
reg {flag} = 1'b{value};
  reg [3:0] count;
  always @(posedge clk) {flag} <= {flag};
  always @(posedge clk or posedge rst)
    if (rst) count <= 4'd0; else count <= count + 4'd1;
  assign sel = {sel};
  assign o = &sel & count[3];""",
        )

    gold = with_flag(
        _COUNTER_RTL,
        "flag_a",
        0,
        "{state == 2'd3 ? 1'bx : flag_a, state == 2'd0 ? 1'bx : flag_a}",
    )

    wrong = _prove(tmp_path, gold, with_flag(_RING_RTL, "flag_b", 1, "{2{flag_b}}"))
    assert wrong["coverage"]["equiv_cells"]["unproven"] == 0
    assert wrong["status"] == "inconclusive"
    assert [d["code"] for d in wrong["diagnostics"]] == ["fsm_reset_mismatch"]

    right = _prove(tmp_path, gold, with_flag(_RING_RTL, "flag_b", 0, "{2{flag_b}}"))
    assert right["status"] == "equivalent", right["diagnostics"]


@pytest.mark.parametrize(
    ("gold_assigns", "gate_assigns"),
    [
        (
            "assign w = 1'bx; assign ok = 1'b1;",
            "assign w = ^count; assign ok = &count ? w === 1'bx : 1'b1;",
        ),
        (
            # x in the reset state only. The gold reads w without effect, so
            # that cleanup keeps its driver.
            "assign w = state == 2'd0 ? 1'bx : 1'b0;"
            " assign ok = ~(w & count[0] & ~count[0]);",
            "assign w = state[0] & state[1];"
            " assign ok = state[0] & (&count[3:2]) ? w === 1'bx : 1'b1;",
        ),
    ],
    ids=["constant", "reset-state"],
)
def test_a_gate_that_reads_the_gold_x_is_never_equivalent(
    tmp_path, gold_assigns, gate_assigns
):
    """Stage 1 makes the gate's ``w === 1'bx`` read the gold's x and proves
    every cell, but w is never x and the gate drives a wrong output."""

    def with_output(rtl: str, assigns: str) -> str:
        return rtl.replace("output done", "output done, output ok").replace(
            "endmodule",
            f"""\
  reg [3:0] count;
  wire w;
  always @(posedge clk or posedge rst)
    if (rst) count <= 4'd0; else count <= count + 4'd1;
  {assigns}
endmodule""",
        )

    gold = with_output(_COUNTER_RTL, gold_assigns)
    gate = with_output(_RING_RTL, gate_assigns)
    report = _prove(tmp_path, gold, gate)

    assert report["coverage"]["equiv_cells"]["unproven"] == 0
    assert report["status"] == "inconclusive"
    assert [d["code"] for d in report["diagnostics"]] == ["fsm_reset_mismatch"]


@pytest.mark.parametrize(
    "gating",
    [
        "always @* if (!clk) lat = en; assign gclk = clk & lat;",
        "assign gclk = clk | ~en;",
    ],
    ids=["latch", "or"],
)
@pytest.mark.parametrize(
    ("enable", "correct"),
    [("state[1]", True), ("state[1] | state[0]", False)],
    ids=["right", "wrong"],
)
def test_a_gate_clock_gated_by_a_gold_dont_care(tmp_path, gating, enable, correct):
    """The gold's en is x in the reset state, where q holds. The wrong gate
    loads q there, leaving both bits unproven before the reset check."""

    def with_q(rtl: str, body: str) -> str:
        return rtl.replace(
            "output done", "output done, input [1:0] d, output reg [1:0] q"
        ).replace("endmodule", f"  wire en;\n  {body}\nendmodule")

    gold = with_q(
        _COUNTER_RTL,
        "assign en = state == 2'd0 ? 1'bx : state == 2'd1;"
        " always @(posedge clk or posedge rst)"
        " if (rst) q <= 2'd0; else if (state != 2'd0 && en) q <= d;",
    )
    gate = with_q(
        _RING_RTL,
        f"wire gclk; reg lat; assign en = {enable}; {gating}"
        " always @(posedge gclk or posedge rst) if (rst) q <= 2'd0; else q <= d;",
    )
    report = _prove(tmp_path, gold, gate)

    if correct:
        assert report["status"] == "equivalent", report["diagnostics"]
        assert report["reset_check"]["status"] == "proven"
    else:
        assert report["coverage"]["equiv_cells"] == {
            "total": 5,
            "proven": 3,
            "unproven": 2,
        }
        assert report["status"] == "inconclusive"
        assert report["reset_check"] is None


def test_reset_compares_a_paired_clock_enable_even_when_gold_is_x(tmp_path):
    """Both sides clock q from the same paired en, so the induction succeeds.
    The reset check must still compare en exactly because it drives a clock."""

    def with_clock(rtl: str, enable: str) -> str:
        return rtl.replace("output done", "output done, input d, output reg q").replace(
            "endmodule",
            f"  wire en = {enable};\n"
            "  always @(posedge (clk & en) or posedge rst)\n"
            "    if (rst) q <= 0; else q <= d;\nendmodule",
        )

    gold = with_clock(_COUNTER_RTL, "state == 2'd0 ? 1'bx : state == 2'd1")
    gate = with_clock(_RING_RTL, "state[1] | state[0]")
    report = _prove(tmp_path, gold, gate)

    assert report["coverage"]["equiv_cells"] == {"total": 5, "proven": 5, "unproven": 0}
    assert report["status"] == "inconclusive"
    assert report["reset_check"]["status"] == "failed"
    assert [d["code"] for d in report["diagnostics"]] == ["fsm_reset_mismatch"]


def test_a_driven_bit_beside_an_undriven_one_is_still_compared_at_reset(tmp_path):
    """The induction assumes padded[1] equal, and only the start can refute it:
    the flag holds its initial value, which differs between the sides."""

    def with_flag(rtl: str, flag: str, value: int, ties: str) -> str:
        return rtl.replace("output done", "output done, output late").replace(
            "endmodule",
            f"""\
  reg {flag} = 1'b{value};
  reg [3:0] count;
  wire [3:0] padded;
  always @(posedge clk) {flag} <= {flag};
  always @(posedge clk or posedge rst)
    if (rst) count <= 4'd0; else count <= count + 4'd1;
  assign padded[1:0] = {{{flag}, done}};
  {ties}
  assign late = padded[1] & (&count);
endmodule""",
        )

    ties = "assign padded[3:2] = 2'b00;"
    gold = with_flag(_COUNTER_RTL, "flag_a", 0, ties)

    wrong = _prove(tmp_path, gold, with_flag(_RING_RTL, "flag_b", 1, ""))
    assert wrong["coverage"]["equiv_cells"]["unproven"] == 0
    assert wrong["status"] == "inconclusive"
    assert [d["code"] for d in wrong["diagnostics"]] == ["fsm_reset_mismatch"]

    right = _prove(tmp_path, gold, with_flag(_RING_RTL, "flag_b", 0, ""))
    assert right["status"] == "equivalent", right["diagnostics"]


def test_wrong_tie_driving_an_output_is_never_equivalent(tmp_path):
    def expose_pad(rtl: str) -> str:
        return rtl.replace("output done", "output done, output pad").replace(
            "endmodule", "  assign pad = padded[3];\nendmodule"
        )

    gate = expose_pad(_GATE).replace(".LO(lo3)", ".HI(lo3)")
    report = _prove(tmp_path, expose_pad(_GOLD), gate)

    assert report["status"] != "equivalent"
    assert report["coverage"]["equiv_cells"]["unproven"] > 0
