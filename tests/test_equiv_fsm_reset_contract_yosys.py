"""Where a map-based ``klt equiv`` proof may start from (issue #10176), with
real Yosys and no PDK.

- only the gold design's external reset inputs are held active: a reset of the
  gate's own, or one computed by logic, must be implied by them, or ordinary
  inputs would be constrained and traces the designs differ on dropped;
- a map that matches no register of the flattened pair proves no start;
- a synchronous reset (issue #10270) is found by what it does, through an
  inverter or a register on its way; one that depends on an ordinary input
  is no start, and a register it leaves undefined on one side is a mismatch.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from test_equiv_fsm_encoding import _COUNTER_RTL, _RING_RTL
from test_equiv_fsm_encoding_soundness_yosys import _assert_refused, _report
from test_equiv_fsm_encoding_yosys import _check_alone

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)


def _enabled(rtl: str) -> str:
    """``rtl`` with both its state updates clock-enabled by ``step``."""

    rtl = rtl.replace("input rst,", "input rst, input step,")
    return rtl.replace("else state <=", "else if (step) state <=")


def _sticky(reset: str, clear: str = "rst & step") -> str:
    """The enabled ring counter with ``done`` XORed with a bit that starts at 1
    and is cleared only by ``reset``, else by an enabled edge. ``clear`` is the
    logic a ``reset`` of that name computes."""

    return _enabled(_RING_RTL).replace(
        "  assign done = state[3];\n",
        f"""  wire clear = {clear};
  reg sticky = 1'b1;
  always @(posedge clk or posedge {reset}) if ({reset}) sticky <= 1'b0;
    else sticky <= sticky & ~step;
  assign done = state[3] ^ sticky;
""",
    )


@pytest.mark.parametrize(
    "gate",
    [_sticky("clear"), _sticky("step")],
    ids=["derived-from-an-input", "an-ordinary-input"],
)
def test_a_gate_only_reset_never_constrains_an_ordinary_input(tmp_path, gate):
    """With ``step`` low the gate's ``done`` is 1 and the gold's 0, under reset
    and after it; holding the gate's reset active would force ``step`` high."""

    gold = _enabled(_COUNTER_RTL)
    fresh = _report(tmp_path, gold, gate, resume=True)
    resumed = run_equiv(str(tmp_path / "request.json"), resume=True)

    for report in (fresh, resumed):
        _assert_refused(report, "fsm_reset_inconclusive")
        assert report["reset_check"]["resets"] == {"rst": "1"}
        assert "not held active" in report["reset_check"]["reason"]


def test_a_gate_reset_the_contract_implies_proves(tmp_path):
    """Logic that ``rst`` alone decides: proven active, never held itself."""

    gate = _enabled(_RING_RTL).replace(
        "  always",
        "  wire clear = rst | (rst & step);\n  always",
        1,
    )
    gate = gate.replace("posedge rst)", "posedge clear)")
    gate = gate.replace("if (rst)", "if (clear)")
    report = _report(tmp_path, _enabled(_COUNTER_RTL), gate)

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {"rst": "1"}
    script = Path(report["artifacts"]["reset_script_path"]).read_text()
    assert "-prove-skip 1 -prove klt_implied_0 1'b1" in script
    assert "-set klt_implied" not in script


def _inverted(rtl: str) -> str:
    rtl = rtl.replace("input rst,", "input rst_n,")
    return rtl.replace("  always", "  wire rst = ~rst_n;\n  always", 1)


def test_a_gold_reset_behind_an_inverter_names_its_input(tmp_path):
    report = _report(tmp_path, _inverted(_COUNTER_RTL), _inverted(_RING_RTL))

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {"rst_n": "0"}


def test_a_gold_reset_computed_by_logic_is_no_contract(tmp_path):
    def gated(rtl: str) -> str:
        rtl = rtl.replace("input rst,", "input rst, input arm,")
        rtl = rtl.replace("  always", "  wire clear = rst & arm;\n  always", 1)
        rtl = rtl.replace("posedge rst)", "posedge clear)")
        return rtl.replace("if (rst)", "if (clear)")

    report = _report(tmp_path, gated(_COUNTER_RTL), gated(_RING_RTL))

    _assert_refused(report, "fsm_reset_inconclusive")
    assert "no reset contract" in report["reset_check"]["reason"]


# --------------------------------------------------------------------------- #
# A synchronous reset (issue #10270)
# --------------------------------------------------------------------------- #

_ASYNC = "posedge clk or posedge rst"


def _synchronous(rtl: str) -> str:
    """``rtl`` with its reset a term of the next-state logic: the clock edge
    alone triggers it."""

    return rtl.replace(_ASYNC, "posedge clk")


def test_a_synchronous_reset_behind_an_inverter_names_its_input(tmp_path):
    report = _report(
        tmp_path,
        _synchronous(_inverted(_COUNTER_RTL)),
        _synchronous(_inverted(_RING_RTL)),
    )

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {"rst_n": "0"}


def test_a_synchronous_reset_through_a_register_takes_two_edges(tmp_path):
    """``rst_sync`` samples ``rst`` and resets the state machine: the search
    asks for one edge, finds the registers still undefined, and proves the
    start after two."""

    def delayed(rtl: str) -> str:
        rtl = _synchronous(rtl)
        rtl = rtl.replace(
            "  always",
            "  reg rst_sync;\n  always @(posedge clk) rst_sync <= rst;\n  always",
            1,
        )
        return rtl.replace("if (rst)", "if (rst_sync)")

    report = _report(tmp_path, delayed(_COUNTER_RTL), delayed(_RING_RTL))

    assert report["status"] == "equivalent", report["diagnostics"]
    assert report["reset_check"]["resets"] == {"rst": "1"}
    proof = Path(report["artifacts"]["reset_script_path"]).read_text()
    assert (
        "-set-at 4 klt_clock_0 1'b1 -set-at 4 klt_reset_0 1'b1 -set-def-at 4" in proof
    )
    assert "-prove-skip 3 -prove-asserts" in proof


def test_a_synchronous_reset_gated_by_an_input_is_no_start(tmp_path):
    """``rst & en`` resets: holding ``rst`` alone leaves the registers at
    ``en``'s mercy, and holding ``en`` alone at ``rst``'s, so no primary
    input drives them from every initial state."""

    def gated(rtl: str) -> str:
        rtl = _synchronous(rtl).replace("input rst,", "input rst, input en,")
        return rtl.replace("if (rst)", "if (rst & en)")

    report = _report(tmp_path, gated(_COUNTER_RTL), gated(_RING_RTL))

    _assert_refused(report, "fsm_reset_inconclusive")
    assert "no primary input held active" in report["reset_check"]["reason"]


def test_a_register_a_synchronous_reset_leaves_undefined_on_one_side_is_a_mismatch(
    tmp_path,
):
    """``seen`` is reset with the state machine on the gold side and never
    defined on the gate's: at the start one is 0 and the other ``x``. Stage 1
    refuses the pair before the base case runs; alone, the base case names
    the defect."""

    def seen(rtl: str, reset: bool) -> str:
        rtl = _synchronous(rtl).replace(
            "output done);", "output done, output reg seen);"
        )
        clear = "if (rst) seen <= 1'b0; else " if reset else ""
        return rtl.replace(
            "  assign done",
            f"  always @(posedge clk) {clear}seen <= seen ^ state[0];\n  assign done",
        )

    report = _report(tmp_path, seen(_COUNTER_RTL, True), seen(_RING_RTL, False))
    assert report["status"] == "inconclusive"
    assert report["reset_check"] is None

    outcome = _check_alone(tmp_path)
    assert outcome.status == "failed"
    assert outcome.diagnostic["code"] == "fsm_reset_mismatch"


# --------------------------------------------------------------------------- #
# A map that matches nothing
# --------------------------------------------------------------------------- #

_CHILD = """\
module child(input clk, output done);
  reg [1:0] state = 2'd{init};
  always @(posedge clk) state <= state + 1;
  assign done = (state == 2'd3);
endmodule
module top(input clk, output done);
  child u(.clk(clk), .done(done));
endmodule
"""
_IDENTITY_MAP = ".fsm child state\n.map 00 00\n.map 01 01\n.map 10 10\n.map 11 11\n"


@pytest.mark.parametrize("resume", [False, True])
def test_an_unmatched_hierarchical_map_never_accepts_a_start_mismatch(tmp_path, resume):
    gold, gate = _CHILD.format(init=0), _CHILD.format(init=3)
    report = _report(tmp_path, gold, gate, _IDENTITY_MAP, resume=resume)
    if resume:
        report = run_equiv(str(tmp_path / "request.json"), resume=True)
        assert report["resume"]["resumed_stage"] == 1

    _assert_refused(report, "fsm_reset_inconclusive")
    assert "re-encoded no state register" in report["reset_check"]["reason"]
