"""Joined flip-flops that may start apart (issue #11227), against real Yosys.

Two registers with one next-state function agree once loaded, not before.
These tests pin when the register-transition check may still count them as
one state bit while preserving all startup observations.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv_transition_duplicate
from klayout_tools.equiv_transition_miter import Sharing, _state_aliases
from test_equiv_transition import _run_outcome
from test_equiv_transition_duplicate import (
    _PIPELINE,
    _POISON_RTL,
    _ambiguous,
    _check,
    _run_equiv,
    _synthesize,
    _write,
    requires_yosys,
)
from test_equiv_transition_duplicate_driver import _DUP_FAIL, _FakeYosys

#: ``_POISON_RTL`` (stage 1 cannot finish it) with the pair's outputs masked,
#: so a=0 hides a difference at both primary outputs.
_MASKED = _POISON_RTL.replace("assign p = ra;", "assign p = ra & a;").replace(
    "assign q = rb;", "assign q = rb & a;"
)


def _one_flip_flop(source: str) -> str:
    """The netlist side: one flip-flop for the pair, and ``_POISON_GATE_RTL``'s
    rewrite of the unrelated logic, which stage 1 cannot finish."""

    return (
        source.replace("reg ra, rb;", "reg ra; wire rb = ra;")
        .replace("    rb <= ~(~d | ~e);\n", "")
        .replace("assign n1 = a & b;", "assign n1 = ~(a & b);")
        .replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")
    )


#: A sticky bit that records any disagreement, for good.
_STICKY = _MASKED.replace("output p, output q", "output p, output q, output s").replace(
    "  assign p =",
    "  reg sticky = 1'b0;\n"
    "  always @(posedge clk) sticky <= sticky | c | (ra ^ rb);\n"
    "  assign s = sticky;\n"
    "  assign p =",
)

#: A clock that never runs while the pair disagrees.
_GATED_CLOCK = _MASKED.replace(
    "  always @(posedge clk) begin\n    ra <=",
    "  wire gated = clk & (ra ~^ rb);\n  always @(posedge gated) begin\n    ra <=",
)


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize(
    "source", [_STICKY, _GATED_CLOCK], ids=["sticky", "gated-clock"]
)
def test_a_difference_that_can_persist_is_not_proven(tmp_path, rtl_side, source):
    rtl = _write(tmp_path, "rtl.v", source)
    netlist = _write(tmp_path, "netlist.v", _one_flip_flop(source))
    netlist_side = "gate" if rtl_side == "gold" else "gold"
    sides = {rtl_side: rtl, netlist_side: netlist}

    report = _run_equiv(tmp_path, sides["gold"], sides["gate"])

    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] == "unsupported", check["reason"]
    assert "can start independently" in check["reason"]


#: A register fed by both members, with no way back into itself: the
#: difference is gone once it has been loaded again.
_FEED_FORWARD = """\
module top(input clk, input x, input z, output p, output q, output r);
  reg a, b, y;
  always @(posedge clk) begin
    a <= x & z;
    b <= ~(~x | ~z);
    y <= (a ^ b) | x;
  end
  assign p = y;
  assign q = a;
  assign r = b;
endmodule
"""


@requires_yosys
@pytest.mark.parametrize(
    ("declaration", "body", "status"),
    [
        # Feed-forward state can sample the difference on its first edge.
        ("reg a, b, y;", "y <= (a ^ b) | x;", "unsupported"),
        # Held in y's own loop.
        ("reg a, b, y;", "y <= y | (a ^ b) | x;", "unsupported"),
        # Members that start equal never differ, so the loop is harmless.
        ("reg a = 0, b = 0; reg y;", "y <= y | (a ^ b) | x;", "proven"),
        # A primary output can read a different member from the flip-flop.
        ("reg a, b, y;", "y <= y ^ b;", "unsupported"),
        # The clock waits on one member: from a 0 there, neither ever loads.
        ("reg a, b, y; wire g = clk & a;", "y <= x;", "unsupported"),
        # A one-shot load would keep what it sampled first.
        (
            "reg a, b, y; reg done = 0;",
            "done <= 1; if (!done) y <= (a ^ b) | x;",
            "unsupported",
        ),
    ],
    ids=["feed-forward", "loop", "init", "one-reader", "gated", "one-shot"],
)
def test_a_join_requires_representable_initial_states(
    tmp_path, declaration, body, status
):
    source = _FEED_FORWARD.replace("reg a, b, y;", declaration).replace(
        "y <= (a ^ b) | x;", body
    )
    if "wire g" in declaration:  # only the members run on the gated clock
        source = source.replace(
            "    y <= x;\n",
            "  end\n  always @(posedge clk) begin\n    y <= x;\n",
        ).replace(
            "always @(posedge clk) begin\n    a <=",
            "always @(posedge g) begin\n    a <=",
        )
    rtl = _write(tmp_path, "rtl.v", source)
    netlist = _write(
        tmp_path,
        "netlist.v",
        source.replace("reg a, b,", "reg a; wire b = a; reg")
        .replace("reg a = 0, b = 0;", "reg a = 0; wire b = a;")
        .replace("    b <= ~(~x | ~z);\n", ""),
    )

    outcome = _check(tmp_path, rtl, netlist)

    assert outcome.status == status, outcome.block["reason"]
    if status == "unsupported":
        assert "can start independently" in outcome.block["reason"]


def test_the_last_verdict_is_charged_before_the_check_reports_it(
    tmp_path, monkeypatch, frozen_transition_clock
):
    real = equiv_transition_duplicate._refuted

    def slow(*args):
        frozen_transition_clock.advance(60.0)
        return real(*args)

    monkeypatch.setattr(equiv_transition_duplicate, "_refuted", slow)
    fake = _FakeYosys("", design=_ambiguous(), duplicates=[_DUP_FAIL])

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "inconclusive"
    assert outcome.block["reason"].startswith(
        "the check's 60.0s budget ran out while reading the duplicate proof's verdict"
    )
    assert outcome.block["elapsed_s"] == 61.5


def test_state_aliases_lists_each_class_once_in_first_seen_order():
    module = _ambiguous()["modules"]["gold"]
    sharing = Sharing()

    assert _state_aliases(module, "gold", sharing) == ({}, [10, 12])
    sharing.merge("gold", [12, 10])
    assert _state_aliases(module, "gold", sharing) == ({12: 10}, [10])


#: Two stages; gate spells the first stage's aliases with ``/``.
_TWO_STAGE_GOLD = r"""
module top(input clk, input x, input y, output p1, output q1,
           output p2, output q2);
  reg \u.a = 0, \u.b = 0;
  reg a2 = 0, b2 = 0;
  always @(posedge clk) begin
    \u.a <= x & y;
    \u.b <= ~(~x | ~y);
    a2 <= \u.a ;
    b2 <= \u.b ;
  end
  assign p1 = \u.a ^ x;
  assign q1 = \u.b ^ y;
  assign p2 = a2;
  assign q2 = b2;
endmodule
"""
_TWO_STAGE_GATE = r"""
module top(input clk, input x, input y, output p1, output q1,
           output p2, output q2);
  reg \u/a = 0;
  wire \u/b ;
  reg a2 = 0;
  wire b2;
  assign \u/b = \u/a ;
  assign b2 = a2;
  always @(posedge clk) begin
    \u/a <= x & y;
    a2 <= \u/a ;
  end
  assign p1 = \u/a ^ x;
  assign q1 = \u/b ^ y;
  assign p2 = a2;
  assign q2 = b2;
endmodule
"""


@requires_yosys
def test_an_exact_candidate_that_joins_nothing_does_not_hide_the_other_reading(
    tmp_path: Path,
):
    """Only the second stage is a candidate under the exact names, and it
    cannot prove before the first, which only the ``/`` reading finds."""

    gold = _write(tmp_path, "gold.v", _TWO_STAGE_GOLD)
    gate = _write(tmp_path, "gate.v", _TWO_STAGE_GATE)

    outcome = _check(tmp_path, gold, gate)

    assert outcome.status == "proven", outcome.block["reason"]
    assert outcome.block["registers"] == {"gold": 4, "gate": 2, "mapped": 2}
    assert outcome.block["hierarchy_separator_normalised"] is True
    logs = sorted(
        p.name for p in tmp_path.glob("equiv_seq_transition_duplicate_gold_*.log")
    )
    assert logs == [f"equiv_seq_transition_duplicate_gold_{n}.log" for n in (1, 2, 3)]


_REMEMBERED = _POISON_RTL.replace(
    "output p, output q", "output p, output q, output observed"
).replace(
    "  assign p = ra;",
    """  reg remembered = 0;
  always @(posedge clk) remembered <= remembered | ra;
  assign observed = remembered & a;
  assign p = ra & a;""",
)

_SAMPLED = (
    _MASKED.replace("input clk,", "input clk, input sample_clk,")
    .replace("output p, output q", "output p, output q, output observed")
    .replace(
        "  assign p =",
        """  reg sampled = 0;
  always @(posedge sample_clk) sampled <= (ra ^ rb) | c;
  assign observed = sampled;
  assign p =""",
    )
)


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize(
    "source", [_REMEMBERED, _SAMPLED], ids=["remembered", "sample-clock"]
)
def test_a_join_that_discards_a_legal_startup_trace_falls_back(
    tmp_path, source, rtl_side
):
    """The RTL may start at ra=1, rb=0. Its initial q=0 forces the other
    side to start at 0, so only the RTL can remember ra on the first clk.
    Alternatively sample the XOR before clk runs, then stop sample_clk."""
    rtl = _write(tmp_path, "rtl.v", source)
    netlist = _write(tmp_path, "netlist.v", _one_flip_flop(source))
    gold, gate = (rtl, netlist) if rtl_side == "gold" else (netlist, rtl)
    report = _run_equiv(tmp_path, gold, gate)
    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] == "unsupported"
    assert "can start independently" in report["transition_check"]["reason"]


@requires_yosys
def test_nested_register_name_does_not_refute_its_prefix(tmp_path):
    source = _PIPELINE.replace("a1", "a").replace("a2", r"\a[0].stage ")
    rtl = _write(tmp_path, "pipe.v", source)
    gate = _synthesize(tmp_path, source)

    result = _check(tmp_path, rtl, gate)
    assert result.status == "proven", result.block["reason"]
    first_model = (tmp_path / "equiv_seq_transition_duplicate_gold_1.log").read_text()
    for group, value in (("a[0]", "1"), ("a[0].stage[0]", "0")):
        wire = f"\\klt_cmp.dup.{group}.1.D"
        assert any(
            row.split()[0:1] == [wire] and row.split()[-1] == value
            for row in first_model.splitlines()
        )


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
@pytest.mark.parametrize(
    "both_read", [True, False], ids=["both-outputs", "single-reader"]
)
def test_outputs_constrain_the_allowed_start_states(tmp_path, rtl_side, both_read):
    # keep preserves the unused member through opt_clean in the single-reader case.
    source = _POISON_RTL.replace("reg ra, rb;", "(* keep *) reg ra, rb;")
    if not both_read:
        source = source.replace("assign p = ra;", "assign p = rb;")
    rtl = _write(tmp_path, "rtl.v", source)
    netlist = _write(tmp_path, "netlist.v", _one_flip_flop(source))
    gold, gate = (rtl, netlist) if rtl_side == "gold" else (netlist, rtl)

    report = _run_equiv(tmp_path, gold, gate)
    check = report["transition_check"]
    if both_read:
        assert report["status"] != "equivalent"
        assert check["status"] == "unsupported"
        assert "can start independently" in check["reason"]
    else:
        assert report["status"] == "equivalent"
        assert check["status"] == "proven", check["reason"]
        assert check["registers"][rtl_side] > check["registers"]["mapped"]
