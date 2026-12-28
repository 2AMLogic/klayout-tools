"""The duplicate-register proofs of the ``"yosys-sequential"`` engine's
register-transition check (issue #11227), against real Yosys.

Synthesis, and the check's own ``opt -noff``, merge flip-flops whose inputs
are visibly identical, so one stable name covers two RTL registers and one
netlist flip-flop. These tests pin the rule that decides such a group: a
SAT proof of that side alone with every state bit free, run before the group
counts as one state bit. A plain N-to-1 map is unsound, so the negative
cases (two independent toggles, members that differ) matter as much as the
positive ones. The fake-driven driver tests live in
``tests/test_equiv_transition_duplicate_driver.py``; both files are new
because ``tests/test_equiv_transition.py`` and ``..._map.py`` sit at the
500-line governed-source limit.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import run_transition_check
from klayout_tools.equiv_transition_miter import compared_output_ports
from test_equiv_transition import _side

requires_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed"
)

#: Issue #11227's pair: two registers with one function, written two ways.
_PAIR_RTL = """\
module top(input clk, input x, input y, output p, output q);
  reg a, b;
  always @(posedge clk) begin
    a <= x & y;
    b <= ~(~x | ~y);
  end
  assign p = a;
  assign q = b;
endmodule
"""

#: One flip-flop under both names: the shape ``synth -flatten`` writes.
_ONE_FLIP_FLOP = """\
module top(input clk, input x, input y, output p, output q);
  reg a;
  wire b;
  always @(posedge clk) a <= x & y;
  assign b = a;
  assign p = a;
  assign q = b;
endmodule
"""

#: Two independent toggles against one: not duplicates, so never a pair.
_TOGGLES = """\
module top(input clk, input en, output p, output q);
  reg a, b;
  always @(posedge clk) if (en) begin
    a <= ~a;
    b <= ~b;
  end
  assign p = a;
  assign q = b;
endmodule
"""
_ONE_TOGGLE = _ONE_FLIP_FLOP.replace("input x, input y", "input en").replace(
    "a <= x & y;", "if (en) a <= ~a;"
)

#: The pair feeding a second stage: provable only once the first is one bit.
_PIPELINE = """\
module top(
  input clk, input x, input y, input s,
  output p1, output q1, output p2, output q2
);
  reg a1 = 0, b1 = 0, a2 = 0, b2 = 0;
  always @(posedge clk) begin
    a1 <= x & y;
    b1 <= ~(~x | ~y);
    a2 <= a1 & s;
    b2 <= b1 & s;
  end
  assign p1 = a1;
  assign q1 = b1;
  assign p2 = a2;
  assign q2 = b2;
endmodule
"""

#: Three registers under async reset, two of them written the same way.
_THREE = """\
module top(input clk, input rst, input x, input y, output p, output q, output r);
  reg a = 0, b = 0, c = 0;
  always @(posedge clk or posedge rst) begin
    if (rst) begin
      a <= 1'b0;
      b <= 1'b0;
      c <= 1'b0;
    end else begin
      a <= x & y;
      b <= ~(~x | ~y);
      c <= x & y;
    end
  end
  assign p = a;
  assign q = b;
  assign r = c;
endmodule
"""


def _write(tmp_path: Path, name: str, source: str) -> str:
    (tmp_path / name).write_text(source, encoding="utf-8")
    return str(tmp_path / name)


def _synthesize(tmp_path: Path, source: str) -> str:
    """``source`` through Yosys ``synth -flatten``, as a netlist file."""

    rtl, netlist = _write(tmp_path, "rtl.v", source), str(tmp_path / "netlist.v")
    run = subprocess.run(
        [
            "yosys",
            "-q",
            "-p",
            f"read_verilog {rtl}; synth -flatten -top top; "
            f"write_verilog -noattr {netlist}",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stderr
    return netlist


def _check(tmp_path: Path, gold: str, gate: str, fake=None):
    return run_transition_check(
        gold=_side(gold),
        gate=_side(gate),
        port_map={},
        output_dir=str(tmp_path),
        timeout_s=60.0,
        yosys_binary="yosys",
        **({"run_yosys": fake} if fake else {}),
    )


def _flip_flop(kind, q, d, clock, reset=None) -> dict:
    directions = {"C": "input", "D": "input", "Q": "output"}
    connections = {"C": [clock], "D": [d], "Q": [q]}
    if reset is not None:
        directions["R"] = "input"
        connections["R"] = [reset]
    return {"type": kind, "port_directions": directions, "connections": connections}


def _module(cells: dict, names: dict, inits: dict | None = None) -> dict:
    netnames = {}
    for name, bits in names.items():
        info = {"hide_name": 0, "bits": bits}
        if inits and name in inits:
            info["attributes"] = {"init": inits[name]}
        netnames[name] = info
    return {
        "ports": {
            "clk": {"direction": "input", "bits": [2]},
            "d": {"direction": "input", "bits": [1]},
            "q": {"direction": "output", "bits": [3]},
        },
        "cells": cells,
        "netnames": netnames,
    }


def _ambiguous(inits: dict | None = None) -> dict:
    """Gold with ``a`` and ``b`` under one stable name, gate with one
    flip-flop under both: 2 gold registers against 1 gate register."""

    gold = _module(
        {
            "a": _flip_flop("$_DFF_P_", 10, 11, 2),
            "b": _flip_flop("$_DFF_P_", 12, 13, 2),
        },
        {"a": [10], "b": [12], "p": [10], "q": [12]},
        inits,
    )
    gate = _module({"s": _flip_flop("$_DFF_P_", 20, 21, 2)}, {"a": [20], "b": [20]})
    return {"modules": {"gold": gold, "gate": gate}}


def _two_on_each_side() -> dict:
    """``_ambiguous`` with the gate holding a second flip-flop the name
    ``p`` covers: 2 registers against 2 under one name."""

    document = _ambiguous()
    gate = document["modules"]["gate"]
    gate["cells"]["t"] = _flip_flop("$_DFF_P_", 22, 21, 2)
    gate["netnames"]["p"] = {"hide_name": 0, "bits": [22]}
    return document


def _pipeline_design() -> dict:
    gold = _module(
        {
            "a1": _flip_flop("$_DFF_P_", 10, 1, 2),
            "b1": _flip_flop("$_DFF_P_", 12, 1, 2),
            "a2": _flip_flop("$_DFF_P_", 14, 10, 2),
            "b2": _flip_flop("$_DFF_P_", 16, 12, 2),
        },
        {"a1": [10], "b1": [12], "a2": [14], "b2": [16]},
        dict.fromkeys(("a1", "b1", "a2", "b2"), "0"),
    )
    gate = _module(
        {
            "a1": _flip_flop("$_DFF_P_", 20, 1, 2),
            "a2": _flip_flop("$_DFF_P_", 22, 20, 2),
        },
        {"a1": [20], "b1": [20], "a2": [22], "b2": [22]},
        dict.fromkeys(("a1", "a2"), "0"),
    )
    return {"modules": {"gold": gold, "gate": gate}}


# --------------------------------------------------------------------------- #
# The acceptance cases, against real Yosys
# --------------------------------------------------------------------------- #


@requires_yosys
@pytest.mark.parametrize("rtl_side", ["gold", "gate"])
def test_a_pair_synthesis_merged_proves_against_the_rtl(tmp_path, rtl_side):
    source = _PAIR_RTL.replace("reg a, b;", "reg a = 0, b = 0;")
    rtl = _write(tmp_path, "pair.v", source)
    netlist = _synthesize(tmp_path, source)
    sides = {rtl_side: rtl}
    sides["gate" if rtl_side == "gold" else "gold"] = netlist

    outcome = _check(tmp_path, sides["gold"], sides["gate"])

    assert outcome.status == "proven", outcome.block["reason"]
    block = outcome.block
    netlist_side = "gate" if rtl_side == "gold" else "gold"
    assert block["registers"] == {rtl_side: 2, netlist_side: 1, "mapped": 1}
    assert block["register_types"] == {"$_DFF_P_": 1}
    assert block["compared"] == {"output_bits": 2, "register_input_bits": 2}
    assert block["mapping"] == [
        {
            "names": ["a[0]", "b[0]", "p[0]", "q[0]"],
            "type": "$_DFF_P_",
            rtl_side: [["a[0]", "p[0]"], ["b[0]", "q[0]"]],
            netlist_side: [["a[0]", "b[0]", "p[0]", "q[0]"]],
        }
    ]
    # Only the side with two flip-flops gets a duplicate-proof circuit.
    log = (tmp_path / f"equiv_seq_transition_duplicate_{rtl_side}_1.log").read_text()
    assert "SAT proof finished - no model found: SUCCESS!" in log
    assert not (
        tmp_path / f"equiv_seq_transition_duplicate_{netlist_side}_1.ys"
    ).exists()
    counts = f"{block['registers']['gold']} gold and {block['registers']['gate']} gate"
    assert (
        f"1 of them joining flip-flops proven duplicates ({counts} flip-flops)"
        in outcome.diagnostic["message"]
    )
    miter = json.loads((tmp_path / "equiv_seq_transition_miter.json").read_text())
    ports = miter["modules"]["equiv_transition"]["ports"]
    assert [name for name in ports if name.startswith("state_")] == ["state_0"]


@requires_yosys
def test_a_duplicated_pipeline_stage_proves_once_the_stage_before_it_is_one_bit(
    tmp_path,
):
    gold = _write(tmp_path, "pipe.v", _PIPELINE)
    gate = _synthesize(tmp_path, _PIPELINE)

    outcome = _check(tmp_path, gold, gate)

    assert outcome.status == "proven", outcome.block["reason"]
    block = outcome.block
    assert block["registers"] == {"gold": 4, "gate": 2, "mapped": 2}
    assert [entry["names"] for entry in block["mapping"]] == [
        ["a1[0]", "b1[0]", "p1[0]", "q1[0]"],
        ["a2[0]", "b2[0]", "p2[0]", "q2[0]"],
    ]
    assert [entry["gold"] for entry in block["mapping"]] == [
        [["a1[0]", "p1[0]"], ["b1[0]", "q1[0]"]],
        [["a2[0]", "p2[0]"], ["b2[0]", "q2[0]"]],
    ]
    # Round one finds the second stage differing while the first is still
    # two state bits; round two proves the second. The netlist side, already
    # merged by synthesis, has nothing to prove.
    assert not (tmp_path / "equiv_seq_transition_duplicate_gate_1.ys").exists()


@requires_yosys
def test_three_registers_with_a_reset_merge_into_one_state_bit(tmp_path):
    gold = _write(tmp_path, "three.v", _THREE)
    gate = _synthesize(tmp_path, _THREE)

    outcome = _check(tmp_path, gold, gate)

    assert outcome.status == "proven", outcome.block["reason"]
    assert outcome.block["registers"] == {"gold": 3, "gate": 1, "mapped": 1}
    assert outcome.block["register_types"] == {"$_DFF_PP0_": 1}
    (entry,) = outcome.block["mapping"]
    assert sorted(name for names in entry["gold"] for name in names) == [
        "a[0]",
        "b[0]",
        "c[0]",
        "p[0]",
        "q[0]",
        "r[0]",
    ]


@requires_yosys
@pytest.mark.parametrize("toggles_side", ["gold", "gate"])
def test_two_independent_toggles_against_one_flip_flop_are_not_proven(
    tmp_path, toggles_side
):
    toggles = _write(tmp_path, "toggles.v", _TOGGLES)
    one = _write(tmp_path, "one.v", _ONE_TOGGLE)
    sides = {toggles_side: toggles}
    sides["gate" if toggles_side == "gold" else "gold"] = one

    outcome = _check(tmp_path, sides["gold"], sides["gate"])

    assert outcome.status == "unsupported"
    counts = "2 gold and 1 gate" if toggles_side == "gold" else "1 gold and 2 gate"
    assert outcome.block["reason"] == (
        f"ambiguous register map: {counts} registers share a stable name; "
        f"{toggles_side} registers a[0], b[0] are not proven duplicates "
        "(differs at D)"
    )
    assert outcome.block["registers"] is None
    assert outcome.diagnostic["code"] == "equiv_transition_unsupported"


@requires_yosys
def test_a_group_whose_members_differ_is_not_proven(tmp_path):
    gold = _write(tmp_path, "differs.v", _PAIR_RTL.replace("~(~x | ~y)", "x | y"))
    gate = _write(tmp_path, "one.v", _ONE_FLIP_FLOP)

    outcome = _check(tmp_path, gold, gate)

    assert outcome.status == "unsupported"
    assert outcome.block["reason"].endswith(
        "gold registers a[0], b[0] are not proven duplicates (differs at D)"
    )


@requires_yosys
def test_members_with_different_init_values_are_never_asked_of_the_solver(tmp_path):
    gold = _write(
        tmp_path, "inits.v", _PAIR_RTL.replace("reg a, b;", "reg a = 1'b0, b = 1'b1;")
    )
    gate = _write(tmp_path, "one.v", _ONE_FLIP_FLOP.replace("reg a;", "reg a = 1'b0;"))

    outcome = _check(tmp_path, gold, gate)

    assert outcome.status == "unsupported"
    assert outcome.block["reason"] == (
        "ambiguous register map: 2 gold and 1 gate registers share a stable name"
    )
    assert not list(tmp_path.glob("equiv_seq_transition_duplicate_*"))


# --------------------------------------------------------------------------- #
# Through ``run_equiv``: the report of a pair stage 1 cannot decide
# --------------------------------------------------------------------------- #

#: The pair of issue #11227 beside a same-named wire carrying opposite
#: polarity on the two sides, which keeps stage 1 from closing (the device
#: of ``tests/test_equiv_transition.py``'s ``_RENAMED_POISON_GOLD``).
_POISON_RTL = """\
module top(
  input clk, input rst, input a, input b, input c, input d, input e,
  output reg y, output p, output q
);
  (* keep *) wire n1;
  assign n1 = a & b;
  (* keep *) wire state;
  reg state_r;
  assign state = state_r;
  always @(posedge clk or posedge rst) if (rst) state_r <= 1'b0;
    else state_r <= n1 ^ c;
  always @(posedge clk or posedge rst) if (rst) y <= 1'b0;
    else y <= state_r | c;
  reg ra, rb;
  always @(posedge clk) begin
    ra <= d & e;
    rb <= ~(~d | ~e);
  end
  assign p = ra;
  assign q = rb;
endmodule
"""
_POISON_GATE_RTL = _POISON_RTL.replace(
    "assign n1 = a & b;", "assign n1 = ~(a & b);"
).replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")


def _run_equiv(tmp_path: Path, gold: str, gate: str) -> dict:
    request = tmp_path / "r.json"
    request.write_text(
        json.dumps(
            {
                "engine": "yosys-sequential",
                "gold": {"sources": [gold], "top": "top"},
                "gate": {"sources": [gate], "top": "top"},
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request))


@requires_yosys
@pytest.mark.parametrize("netlist_side", ["gate", "gold"])
@pytest.mark.parametrize("synthesized", [True, False], ids=["synth", "hand-written"])
def test_report_proves_the_rtl_against_a_netlist_with_one_flip_flop(
    tmp_path, netlist_side, synthesized
):
    """Through ``run_equiv``, with either side as gold: against a real
    ``synth -flatten`` netlist, and against the issue's hand-written gate,
    whose visibly identical pair is still two stored registers and so is
    paired one-to-one."""

    rtl = _write(
        tmp_path, "gold.v", _POISON_RTL.replace("reg ra, rb;", "reg ra = 0, rb = 0;")
    )
    gate_rtl = _POISON_GATE_RTL.replace("reg ra, rb;", "reg ra = 0, rb = 0;").replace(
        "rb <= ~(~d | ~e);", "rb <= d & e;"
    )
    netlist = (
        _synthesize(tmp_path, gate_rtl)
        if synthesized
        else _write(tmp_path, "gate.v", gate_rtl)
    )
    rtl_side = "gate" if netlist_side == "gold" else "gold"
    sides = {rtl_side: rtl, netlist_side: netlist}

    report = _run_equiv(tmp_path, sides["gold"], sides["gate"])

    assert report["status"] == "equivalent"
    assert report["counterexample"] is None
    check = report["transition_check"]
    assert check["status"] == "proven"
    miter_path = report["artifacts"]["transition_miter_path"]
    assert compared_output_ports(miter_path) == {"p": 1, "q": 1, "y": 1}
    assert report["coverage"]["output_bits"] == {
        "count": 3,
        "ports": [{"name": name, "width": 1} for name in ("p", "q", "y")],
    }
    netlist_count = 3 if synthesized else 4
    assert check["registers"] == {
        rtl_side: 4,
        netlist_side: netlist_count,
        "mapped": netlist_count,
    }
    joined = [entry for entry in check["mapping"] if len(entry[rtl_side]) > 1]
    expected = {
        "names": ["p[0]", "q[0]", "ra[0]", "rb[0]"],
        "type": "$_DFF_P_",
        rtl_side: [["p[0]", "ra[0]"], ["q[0]", "rb[0]"]],
        netlist_side: [["p[0]", "q[0]", "ra[0]", "rb[0]"]],
    }
    assert joined == ([expected] if synthesized else [])
    proven = report["diagnostics"][-1]
    assert proven["code"] == "equiv_transition_proven"
    counts = check["registers"]["gold"], check["registers"]["gate"]
    how = (
        f"1 of them joining flip-flops proven duplicates ({counts[0]} gold and "
        f"{counts[1]} gate flip-flops)"
        if synthesized
        else "mapped one-to-one by stable RTL names"
    )
    assert how in proven["message"]
    if synthesized:
        duplicate = f"equiv_seq_transition_duplicate_{rtl_side}_1.log"
        assert "SUCCESS!" in (tmp_path / ".klt" / "equiv" / duplicate).read_text()
