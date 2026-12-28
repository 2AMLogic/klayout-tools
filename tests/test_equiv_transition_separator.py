"""Separator normalisation in the register map of the ``"yosys-sequential"``
engine's register-transition correspondence proof (issue #11218).

A flat gate netlist commonly spells hierarchy with ``/`` where the engine's
own flattening of the gold writes ``.`` (``u_c/q`` vs ``u_c.q``), so no
exact stable name paired the registers and an equivalent design ended
``"inconclusive"``. Split out of ``tests/test_equiv_transition_map.py`` and
``tests/test_equiv_transition.py`` to keep those modules under the 500-line
governed-source limit; the builders and the fake Yosys live there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import PROOF_SCRIPT, run_transition_check
from klayout_tools.equiv_transition_map import Sharing, duplicate_groups, plan
from test_equiv_transition import (
    _FAIL_TABLE,
    HAVE_YOSYS,
    _FakeYosys,
    _request,
    _run,
    _side,
)
from test_equiv_transition_map import _document, _dut, _two_registers

pytestmark = pytest.mark.usefixtures("frozen_transition_clock")


def test_plan_reads_a_slash_separator_as_the_flatten_separator_once_names_do_not_map():
    """A flattened netlist's ``u_c/q`` is this engine's own ``u_c.q``
    (issue #11218): once the exact names leave registers unpaired, the map is
    built with every ``/`` read as ``.`` and records that it was."""

    gold = _dut({"u_c.q": [10]}, 10, 11, 2)
    gate = _dut({"u_c/q": [70]}, 70, 71, 62)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    assert mapped.separator_normalised is True
    assert [(pair[0].q, pair[1].q, pair[2]) for pair in mapped.pairs] == [
        (10, 70, "u_c.q[0]")
    ]
    assert mapped.pairs[0][1].keys == {("u_c.q", 0)}


@pytest.mark.parametrize(
    ("gold_name", "gate_name"),
    [("u_c.q", "u_c.q"), ("u_c/q", "u_c/q"), ("state", "state")],
)
def test_plan_keeps_the_map_the_exact_names_give(gold_name, gate_name):
    """A pair the exact names already map is paired exactly as before, under
    the names the netlists spell, and no normalisation is recorded."""

    gold = _dut({gold_name: [10]}, 10, 11, 2)
    gate = _dut({gate_name: [70]}, 70, 71, 62)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    assert mapped.separator_normalised is False
    assert [(pair[0].q, pair[1].q, pair[2]) for pair in mapped.pairs] == [
        (10, 70, f"{gold_name}[0]")
    ]
    assert mapped.pairs[0][1].keys == {(gate_name, 0)}


def test_plan_pairs_both_spellings_by_exact_name_when_a_side_holds_them():
    """A side whose registers are named ``a/b`` and ``a.b`` maps by those
    exact names when the other side spells them the same way."""

    gold = _two_registers({"a/b": [10], "a.b": [12]}, 10)
    gate = _two_registers({"a/b": [70], "a.b": [72]}, 70)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    assert mapped.separator_normalised is False
    assert sorted((pair[0].q, pair[1].q, pair[2]) for pair in mapped.pairs) == [
        (10, 70, "a/b[0]"),
        (12, 72, "a.b[0]"),
    ]


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_plan_refuses_a_normalisation_that_would_merge_two_names(side):
    """A side holding ``a/b`` and ``a.b`` as two distinct registers is never
    paired through the normalised name (issue #11218): reading ``/`` as
    ``.`` there joins the two, the retried map is ambiguous, and the exact
    names' own reason stands."""

    both = _two_registers({"a/b": [10], "a.b": [12]}, 10)
    other = _two_registers({"a.b": [70], "c.d": [72]}, 70)
    gold, gate = (both, other) if side == "gold" else (other, both)

    assert plan(_document(gold, gate)) == (
        "incomplete register map: 1 of 2 gold and 2 gate registers are paired "
        "by a shared stable RTL name (0 carry no stable name at all)"
    )


def test_plan_judges_the_auto_generated_component_rule_on_the_normalised_name():
    """Read as ``.``-separated, ``ctrl/_34_/IQ`` is an auto-generated name
    and identifies nothing, exactly like gold's ``ctrl._34_.IQ``: the pair
    rests on the other stable name alone."""

    gold = _dut({"ctrl._34_.IQ": [10], "u_c.q": [10]}, 10, 11, 2)
    gate = _dut({"ctrl/_34_/IQ": [70], "u_c/q": [70]}, 70, 71, 62)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    assert mapped.separator_normalised is True
    assert mapped.pairs[0][1].keys == {("u_c.q", 0)}
    assert mapped.pairs[0][2] == "u_c.q[0]"


_SLASH_COUNTER_GOLD = """\
module cnt(input clk, input rst_n, output y);
  reg [7:0] q;
  always @(posedge clk or negedge rst_n) if (!rst_n) q <= 8'd0; else q <= q + 8'd1;
  assign y = (q == 8'd200);
endmodule
module top(input clk, input rst_n, output y);
  cnt u_c(.clk(clk), .rst_n(rst_n), .y(y));
endmodule
"""

_SLASH_COUNTER_GATE = r"""\
module top(input clk, input rst_n, output y);
  reg [7:0] \u_c/q ;
  wire [7:0] n = \u_c/q + 8'd1;
  always @(posedge clk or negedge rst_n) if (!rst_n) \u_c/q <= 8'd0; else \u_c/q <= n;
  assign y = (\u_c/q == 8'd200);
endmodule
"""


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_slash_spelled_gate_registers_prove_through_separator_normalisation(tmp_path):
    """The issue #11218 reproduction: gold's register is ``u_c.q`` once the
    submodule is flattened, while a flat gate netlist spells the same net
    ``u_c/q``, which neither stage 1 nor the register map's exact names can
    pair. The gate's ``u_c/q`` is read as gold's ``u_c.q`` for the register
    map alone, all 8 pairs map, and the record says the reading was applied."""

    request = _request(tmp_path, _SLASH_COUNTER_GOLD, _SLASH_COUNTER_GATE)

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["counterexample"] is None
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 8, "gate": 8, "mapped": 8}
    assert check["register_types"] == {"$_DFF_PN0_": 8}
    assert check["hierarchy_separator_normalised"] is True
    assert [pair["names"] for pair in check["mapping"]] == [
        [f"u_c.q[{bit}]"] for bit in range(8)
    ]
    proven = report["diagnostics"][-1]
    assert proven["code"] == "equiv_transition_proven"
    assert (
        "mapped one-to-one by stable RTL names with '/' read as '.'"
        in (proven["message"])
    )


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_a_differing_slash_spelled_gate_is_not_proven_equivalent(tmp_path):
    """The normalised map is only a hint: a real difference under it is a
    found model, never ``"equivalent"``."""

    gate = _SLASH_COUNTER_GATE.replace("8'd200", "8'd201")
    request = _request(tmp_path, _SLASH_COUNTER_GOLD, gate)

    report = run_equiv(request)

    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] == "not_proven"
    assert check["registers"] == {"gold": 8, "gate": 8, "mapped": 8}
    assert check["hierarchy_separator_normalised"] is True
    assert check["violations"] == ["out.y[0]"]


_SLASH_DESIGN = {
    "modules": {
        side: {
            "ports": {
                "clk": {"direction": "input", "bits": [clock]},
                "d": {"direction": "input", "bits": [d]},
                "y": {"direction": "output", "bits": [q]},
            },
            "cells": {
                "ff": {
                    "type": "$_DFF_P_",
                    "port_directions": {"C": "input", "D": "input", "Q": "output"},
                    "connections": {"C": [clock], "D": [d], "Q": [q]},
                }
            },
            "netnames": {
                name: {"hide_name": 0, "bits": [bit]}
                for name, bit in (("clk", clock), ("d", d), (state, q))
            },
        }
        for side, (q, d, clock, state) in (
            ("gold", (10, 11, 2, "u.q")),
            ("gate", (70, 71, 62, "u/q")),
        )
    }
}

_SLASH_FAIL_TABLE = _FAIL_TABLE.replace("out.q[0]", "out.y[0]").replace(
    "reg.q[0].D", "reg.u.q[0].D"
)


class _ProofErrorYosys(_FakeYosys):
    """The proof run ends in a Yosys error instead of a verdict."""

    def __call__(self, script_path: str, timeout_s: float, binary: str = "yosys"):
        result = super().__call__(script_path, timeout_s, binary)
        if Path(script_path).name == PROOF_SCRIPT:
            return equiv._YosysRunResult(False, 1, "", "ERROR: boom\n", 0.5)
        return result


def test_driver_records_separator_normalisation(tmp_path):
    """``_SLASH_DESIGN`` is ``test_equiv_transition._DESIGN`` with an internal
    register gold names ``u.q`` and the gate ``u/q``: only the normalisation
    maps it, and the proven record and message say so."""

    outcome = _run(
        tmp_path,
        _FakeYosys(
            "SAT proof finished - no model found: SUCCESS!\n", design=_SLASH_DESIGN
        ),
    )
    block = outcome.block

    assert block["status"] == "proven"
    assert block["hierarchy_separator_normalised"] is True
    names = [["u.q[0]"]]
    assert block["mapping"] == [
        {"names": names[0], "type": "$_DFF_P_", "gold": names, "gate": names}
    ]
    assert "with '/' read as '.'" in outcome.diagnostic["message"]


@pytest.mark.parametrize(
    ("make_fake", "status", "fragment"),
    [
        (
            lambda: _FakeYosys("", design=_SLASH_DESIGN, kill="proof"),
            "inconclusive",
            "did not complete within",
        ),
        (
            lambda: _ProofErrorYosys("", design=_SLASH_DESIGN),
            "inconclusive",
            "ERROR: boom",
        ),
        (
            lambda: _FakeYosys(_SLASH_FAIL_TABLE, design=_SLASH_DESIGN),
            "not_proven",
            "reg.u.q[0].D",
        ),
    ],
    ids=["killed", "yosys-error", "found-model"],
)
def test_driver_records_separator_normalisation_on_a_fallen_back_proof(
    tmp_path, make_fake, status, fragment
):
    """The record is the plan's, so it survives every path the proof takes
    once the map was built through the normalisation."""

    outcome = _run(tmp_path, make_fake())

    assert outcome.block["status"] == status
    assert outcome.block["hierarchy_separator_normalised"] is True
    assert fragment in outcome.block["reason"]


def test_duplicate_groups_reads_the_names_as_the_plan_does():
    """One flip-flop a netlist names ``u_c/a`` and ``u_c/b``, against gold's
    ``u_c.a`` and ``u_c.b`` (issues #11218 and #11227): no exact name pairs
    anything, so the candidate comes from the normalised reading, and the
    proven group then maps through it."""

    gold = _two_registers({"u_c.a": [10], "u_c.b": [12]}, 10)
    gate = _dut({"u_c/a": [70], "u_c/b": [70]}, 70, 71, 62)
    document, sharing = _document(gold, gate), Sharing()

    (groups,) = duplicate_groups(document, sharing)

    assert [group.label for group in groups["gold"]] == ["u_c.a[0]"]
    sharing.merge("gold", [10, 12])
    mapped = plan(document, sharing)
    assert not isinstance(mapped, str), mapped
    assert mapped.separator_normalised is True
    assert [len(pair[0].members) for pair in mapped.pairs] == [2]


_SLASH_PAIR_GOLD = """\
module pair(input clk, input x, input y, output p, output q);
  reg a = 0, b = 0;
  always @(posedge clk) begin
    a <= x & y;
    b <= ~(~x | ~y);
  end
  assign p = a ^ x;
  assign q = b ^ y;
endmodule
module top(input clk, input x, input y, output p, output q);
  pair u_c(.clk(clk), .x(x), .y(y), .p(p), .q(q));
endmodule
"""

_SLASH_PAIR_GATE = r"""\
module top(input clk, input x, input y, output p, output q);
  reg \u_c/a = 0;
  wire \u_c/b ;
  always @(posedge clk) \u_c/a <= x & y;
  assign \u_c/b = \u_c/a ;
  assign p = \u_c/a ^ x;
  assign q = \u_c/b ^ y;
endmodule
"""


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_a_slash_spelled_merged_register_proves_as_a_duplicate(tmp_path):
    """Both readings together against real Yosys: the netlist's one
    flip-flop carries two ``/`` names for gold's two ``.`` registers. The
    check is run directly, since stage 1 alone decides a pair this small."""

    (tmp_path / "gold.v").write_text(_SLASH_PAIR_GOLD, encoding="utf-8")
    (tmp_path / "gate.v").write_text(_SLASH_PAIR_GATE, encoding="utf-8")

    outcome = run_transition_check(
        gold=_side(str(tmp_path / "gold.v")),
        gate=_side(str(tmp_path / "gate.v")),
        port_map={},
        output_dir=str(tmp_path),
        timeout_s=60.0,
        yosys_binary="yosys",
    )

    check = outcome.block
    assert check["status"] == "proven", check["reason"]
    assert check["registers"] == {"gold": 2, "gate": 1, "mapped": 1}
    assert check["hierarchy_separator_normalised"] is True
    assert check["mapping"][0]["gold"] == [["u_c.a[0]"], ["u_c.b[0]"]]
