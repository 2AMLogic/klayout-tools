"""Registers stored inverted in the ``"yosys-sequential"`` engine's
register-transition check (issue #12065): a library with only reset-to-0
flip-flops holds a bit that resets to 1 complemented, and no stable name is
left on its Q.

The end-to-end tests map onto a small inline liberty with one such flip-flop,
so they need Yosys but no PDK. The negative controls are hand-written netlists
of the same shape, one inverter short each. The rest pins the pieces without a
subprocess.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_rerun import tolerated_absent_paths
from klayout_tools.equiv_transition_budget import Budget
from klayout_tools.equiv_transition_inversion import (
    SimulatedPairing,
    inversion_hint,
    inverted_type,
    reset_value,
)
from klayout_tools.equiv_transition_map import plan
from klayout_tools.equiv_transition_miter import build_miter
from klayout_tools.equiv_yosys import _YosysRunResult
from test_equiv_transition_map import (
    _document,
    _dut,
    _flip_flop,
    _module,
    _two_registers,
)

HAVE_YOSYS = shutil.which("yosys") is not None
needs_yosys = pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed")


def _gate_cell(name: str, inputs: str, function: str) -> str:
    pins = "".join(f"pin({pin}) {{ direction: input; }} " for pin in inputs)
    return (
        f"  cell({name}) {{ area: 2; {pins}"
        f'pin(Y) {{ direction: output; function: "{function}"; }} }}\n'
    )


_LIBERTY = (
    "library(reset_to_zero_only) {\n"
    + _gate_cell("BUF", "A", "A")  # ABC crashes on a library without one
    + _gate_cell("INV", "A", "!A")
    + _gate_cell("NAND2", "AB", "!(A&B)")
    + _gate_cell("NOR2", "AB", "!(A|B)")
    + _gate_cell("AND2", "AB", "A&B")
    + _gate_cell("XOR2", "AB", "A^B")
    + """\
  cell(DFFR) { area: 8;
    ff(IQ, IQN) { clocked_on: "CK"; next_state: "D"; clear: "!RN"; }
    pin(CK) { direction: input; clock: true; }
    pin(D) { direction: input; }
    pin(RN) { direction: input; }
    pin(Q) { direction: output; function: "IQ"; }
  }
}
"""
)

_SHIFT = """\
module top(input clk, input rst_n, input d, output y);
  reg [1:0] q;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 2'b11; else q <= {q[0], d};
  assign y = &q;
endmodule
"""

# `_SHIFT` with both bits stored inverted, as `dfflibmap` leaves it: `_0_` and
# `_1_` are the complements of q[0] and q[1], and no net `q` survives.
_SHIFT_MAPPED = """\
module top(input clk, input rst_n, input d, output y);
  wire _0_, _1_, _2_;
  INV _3_ (.A(d), .Y(_2_));
  DFFR _4_ (.CK(clk), .RN(rst_n), .D(_2_), .Q(_0_));
  DFFR _5_ (.CK(clk), .RN(rst_n), .D(_0_), .Q(_1_));
  NOR2 _6_ (.A(_0_), .B(_1_), .Y(y));
endmodule
"""


def _edit(netlist: str, *replacements: tuple[str, str]) -> str:
    for old, new in replacements:
        assert netlist.count(old) == 1, old
        netlist = netlist.replace(old, new)
    return netlist


#: ``_SHIFT_MAPPED`` one inverter short, and one with no inversion anywhere.
_BROKEN = {
    "d-side": _edit(_SHIFT_MAPPED, (".D(_2_)", ".D(d)")),
    "q-side-to-next-bit": _edit(
        _SHIFT_MAPPED,
        (
            "wire _0_, _1_, _2_;",
            "wire _0_, _1_, _2_, _7_;\n  INV _8_(.A(_0_),.Y(_7_));",
        ),
        (".D(_0_)", ".D(_7_)"),
    ),
    "q-side-to-output": _edit(
        _SHIFT_MAPPED,
        (
            "NOR2 _6_ (.A(_0_), .B(_1_), .Y(y));",
            "wire _7_;\n  INV _8_ (.A(_1_), .Y(_7_));\n"
            "  AND2 _6_ (.A(_0_), .B(_7_), .Y(y));",
        ),
    ),
    "no-inversion": _edit(
        _SHIFT_MAPPED,
        (".D(_2_)", ".D(d)"),
        ("NOR2 _6_", "AND2 _6_"),
    ),
}

_PAIRED_BY_SIMULATION = {"d-side": False, "q-side-to-output": True}


def _run(tmp_path: Path, gold: str, gate: str | None = None, *, swap=False) -> dict:
    """``run_equiv`` of RTL ``gold`` against ``gate`` on the inline liberty,
    mapping ``gold`` with Yosys when no netlist is given."""

    (tmp_path / "cells.lib").write_text(_LIBERTY, encoding="utf-8")
    (tmp_path / "rtl.v").write_text(gold, encoding="utf-8")
    if gate is None:
        script = tmp_path / "map.ys"
        script.write_text(
            "read_verilog rtl.v\nsynth -top top -flatten\n"
            "dfflibmap -liberty cells.lib\nabc -liberty cells.lib\nclean\n"
            "write_verilog -noattr netlist.v\n",
            encoding="utf-8",
        )
        subprocess.run(["yosys", "-q", script.name], cwd=tmp_path, check=True)
    else:
        (tmp_path / "netlist.v").write_text(gate, encoding="utf-8")
    sides = [
        {"sources": ["rtl.v"], "top": "top"},
        {"sources": ["netlist.v"], "top": "top", "liberty": "cells.lib"},
    ]
    if swap:
        sides.reverse()
    # Transition check first: where a bit keeps its name, stage 1 alone can
    # decide the pair and the check under test would never run.
    request = {
        "engine": "yosys-sequential",
        "transition_first": True,
        "gold": sides[0],
        "gate": sides[1],
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return run_equiv(str(path))


@needs_yosys
@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize(
    ("reset", "complemented"),
    [("2'b11", ["q[0]", "q[1]"]), ("2'b10", ["q[1]"]), ("2'b01", ["q[0]"])],
)
def test_bits_stored_inverted_are_proven_equivalent(
    tmp_path, reset, complemented, swap
):
    report = _run(tmp_path, _SHIFT.replace("2'b11", reset), swap=swap)

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 2, "gate": 2, "mapped": 2}
    assert len(check["complemented_registers"]) == len(complemented)
    message = report["diagnostics"][-1]["message"]
    assert f"{len(complemented)} stored complemented" in message
    assert f"{len(complemented)} by simulation" in message
    if not swap:  # labels are gold's names; a netlist gold has none
        assert check["complemented_registers"] == complemented
        assert [entry["names"] for entry in check["mapping"]] == [["q[0]"], ["q[1]"]]


@needs_yosys
def test_a_counter_with_a_mixed_reset_value_is_proven_equivalent(tmp_path):
    counter = """\
module top(input clk, input rst_n, input en, input [7:0] d, output reg [7:0] y);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) y <= 8'h5a; else if (en) y <= y ^ {y[6:0], d[0]} ^ d;
endmodule
"""

    report = _run(tmp_path, counter)

    assert report["status"] == "equivalent"
    assert report["transition_check"]["complemented_registers"] == [
        "y[1]",
        "y[3]",
        "y[4]",
        "y[6]",
    ]


@needs_yosys
@pytest.mark.parametrize("name", sorted(_BROKEN))
def test_a_netlist_missing_an_inversion_is_never_equivalent(tmp_path, name):
    report = _run(tmp_path, _SHIFT, _BROKEN[name])

    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] in ("unsupported", "not_proven")
    assert check["complemented_registers"] is None
    if name in _PAIRED_BY_SIMULATION:
        assert (check["status"] == "not_proven") is _PAIRED_BY_SIMULATION[name]
    if check["status"] == "unsupported":
        assert "inverted storage" in check["reason"]


@needs_yosys
def test_the_hand_written_netlist_the_controls_are_cut_from_is_proven(tmp_path):
    report = _run(tmp_path, _SHIFT, _SHIFT_MAPPED)

    assert report["status"] == "equivalent"
    assert report["transition_check"]["complemented_registers"] == ["q[0]", "q[1]"]


@needs_yosys
def test_a_wrong_simulation_hint_only_fails_to_prove(tmp_path, monkeypatch):
    def crossed(self, named, gold, gate):
        return [
            (left, right, left.representative.label)
            for left, right in zip(gold, reversed(gate), strict=True)
        ]

    real = run_equiv(str(_request_for(tmp_path)))
    monkeypatch.setattr(SimulatedPairing, "__call__", crossed)
    wrong = run_equiv(str(_request_for(tmp_path)))

    statuses = [real["transition_check"]["status"], wrong["transition_check"]["status"]]
    assert statuses == ["proven", "not_proven"]
    assert wrong["status"] != "equivalent"


def _request_for(tmp_path: Path) -> Path:
    _run(tmp_path, _SHIFT, _SHIFT_MAPPED)
    return tmp_path / "request.json"


@needs_yosys
def test_registers_simulation_cannot_tell_apart_name_inversion(tmp_path):
    # Two reset-to-1 flags no random vector ever clears.
    flags = """\
module top(input clk, input rst_n, input [39:0] d, output [1:0] y);
  reg a, b;
  always @(posedge clk or negedge rst_n)
    if (!rst_n) {a, b} <= 2'b11;
    else {a, b} <= {d != 40'h123456789a, d != 40'hfedcba9876};
  assign y = {a, b};
endmodule
"""

    report = _run(tmp_path, flags)

    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert "incomplete register map" in check["reason"]
    assert "inverted storage" in check["reason"]


# --------------------------------------------------------------------------- #
# No subprocess
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("kind", "value", "other"),
    [
        ("$_DFF_PN0_", 0, "$_DFF_PN1_"),
        ("$_DFF_NP1_", 1, "$_DFF_NP0_"),
        ("$_DFFE_PN1P_", 1, "$_DFFE_PN0P_"),
        ("$_SDFF_PP0_", 0, "$_SDFF_PP1_"),
        ("$_SDFFCE_PP0N_", 0, "$_SDFFCE_PP1N_"),
        ("$_DFF_P_", None, None),
        ("$_DFFE_PP_", None, None),
        ("$_DFFSR_PPP_", None, None),
        ("$_ALDFF_PP_", None, None),
    ],
)
def test_the_reset_value_is_read_from_the_cell_type(kind, value, other):
    assert reset_value(kind) == value
    assert inverted_type(kind) == other


@pytest.mark.parametrize(
    ("gold", "gate", "named"),
    [
        ([1, 1], [0, 0], True),
        ([1, 0], [0, 0], True),
        ([0, 0], [1, 1], True),
        ([1], [], False),
        ([0, 0], [0, 0, 1], False),
        ([1, 0], [0, 1], False),
    ],
)
def test_the_inversion_hint_needs_a_reset_value_moved_to_the_other(gold, gate, named):
    def kinds(values):
        return [f"$_DFF_PN{value}_" for value in values]

    assert ("inverted storage" in inversion_hint(kinds(gold), kinds(gate))) is named


def _resetting(value: int, q: int, init: str | None = None) -> dict:
    module = _dut({"state": [q]}, q, q + 1, q - 1, f"$_DFF_PP{value}_", reset=q - 2)
    if init is not None:
        module["netnames"]["state"]["attributes"] = {"init": init}
    return module


def test_a_named_pair_differing_in_reset_value_is_compared_complemented():
    mapped = plan(_document(_resetting(1, 10), _resetting(0, 70)))
    assert not isinstance(mapped, str)

    miter, comparisons = build_miter(mapped.gold, mapped.gate, mapped.pairs)

    module = miter["equiv_transition"]
    inverters = [c for c in module["cells"].values() if c["type"] == "$_NOT_"]
    # One drives gate's Q from the shared state, one inverts gold's D.
    assert len(inverters) == 2
    (state,) = module["ports"]["state_0"]["bits"]
    assert [state] in [c["connections"]["A"] for c in inverters]
    data = next(c for c in comparisons if c.label == "reg.state[0].D")
    assert [data.left] in [c["connections"]["Y"] for c in inverters]
    clock = next(c for c in comparisons if c.label == "reg.state[0].C")
    assert [clock.left] not in [c["connections"]["Y"] for c in inverters]


@pytest.mark.parametrize(
    ("gold_init", "gate_init", "accepted"),
    [("1", "0", True), (None, None, True), ("1", "1", False), ("1", None, False)],
)
def test_an_inverted_pair_needs_complementary_initial_values(
    gold_init, gate_init, accepted
):
    mapped = plan(_document(_resetting(1, 10, gold_init), _resetting(0, 70, gate_init)))

    assert isinstance(mapped, str) is not accepted
    if not accepted:
        assert "initial value" in mapped


def test_same_side_registers_differing_in_reset_value_are_not_duplicates():
    gold = _two_registers({"state": [10, 10]}, 10)
    gold["cells"]["r0"]["type"] = "$_DFF_PP0_"

    assert isinstance(plan(_document(gold, _resetting(0, 70))), str)


def test_a_cell_name_shared_across_sides_hides_no_logic(tmp_path):
    def inverter(data: int, out: int) -> dict:
        directions = {"A": "input", "Y": "output"}
        connections = {"A": [data], "Y": [out]}
        return {
            "type": "$_NOT_",
            "port_directions": directions,
            "connections": connections,
        }

    def flop(q: int, data: int) -> dict:
        return _flip_flop("$_DFF_PP0_", q, data, 2, reset=5)

    gold = _module(
        {"r": flop(10, 3), "s": flop(12, 20), "shared": inverter(3, 20)},
        {"a": [10], "b": [12]},
        {"d": {"direction": "input", "bits": [3]}},
    )
    # Gate's flip-flop carries the name of gold's inverter.
    gate = _module(
        {"n": inverter(3, 80), "shared": flop(70, 80), "t": flop(72, 3)},
        {"c": [70], "e": [72]},
        {"d": {"direction": "input", "bits": [3]}},
    )
    document = _document(gold, gate)
    (tmp_path / "equiv_seq_transition_pairing_design.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    mapped = plan(document, pairer=_pairing(tmp_path, _result()))

    assert not isinstance(mapped, str), mapped
    assert sorted((left.q, right.q) for left, right, _ in mapped.pairs) == [
        (10, 72),
        (12, 70),
    ]


@pytest.mark.parametrize(
    ("block", "tolerated"),
    [
        ({"status": "proven"}, True),
        ({"status": "proven", "complemented_registers": None}, False),
        (None, False),
    ],
)
def test_rerun_tolerates_a_block_written_before_the_field(block, tolerated):
    path = ("transition_check", "complemented_registers")

    assert (path in tolerated_absent_paths({"transition_check": block})) is tolerated


def _result(returncode: int = 0, *, timed_out: bool = False, elapsed_s: float = 0.1):
    return _YosysRunResult(
        timed_out=timed_out,
        returncode=returncode,
        stdout="",
        stderr="",
        elapsed_s=elapsed_s,
    )


def _pairing(tmp_path: Path, run: _YosysRunResult, timeout_s: float = 60):
    return SimulatedPairing(
        str(tmp_path / "design.json"),
        output_dir=str(tmp_path),
        yosys_binary="yosys",
        run_yosys=lambda script, timeout, binary: run,
        budget=Budget(timeout_s),
    )


def _leftovers(document: dict) -> tuple[list, list]:
    seen: list = []
    plan(document, pairer=lambda named, gold, gate: seen.append((gold, gate)) or [])
    return seen[0]


@pytest.mark.parametrize(
    ("run", "lowered", "timeout_s", "paired"),
    [
        (_result(), "design", 60, 1),
        (_result(1), "design", 60, 0),
        (_result(timed_out=True), "design", 60, 0),
        (_result(), None, 60, 0),
        (_result(), {"gold": {}}, 60, 0),
        (_result(), "design", 0, 0),
        (_result(elapsed_s=90), "design", 60, 0),
    ],
    ids=["usable", "error", "timeout", "none", "not-a-design", "no-budget", "overrun"],
)
def test_pairing_without_a_usable_export_gives_no_hint(
    tmp_path, run, lowered, timeout_s, paired
):
    # Two registers that hold their value, so the usable export pairs them.
    document = _document(
        _dut({"a": [10]}, 10, 10, 2, "$_DFF_PP1_", reset=9),
        _dut({"b": [70]}, 70, 70, 2, "$_DFF_PP0_", reset=69),
    )
    gold, gate = _leftovers(document)
    if lowered is not None:
        export = document["modules"] if lowered == "design" else lowered
        (tmp_path / "equiv_seq_transition_pairing_design.json").write_text(
            json.dumps({"modules": export}), encoding="utf-8"
        )

    assert len(_pairing(tmp_path, run, timeout_s)([], gold, gate)) == paired


def test_pairing_is_not_tried_without_a_reset_value_or_an_equal_count(tmp_path):
    def unused(*args):
        raise AssertionError("no Yosys run is wanted")

    pairing = SimulatedPairing(
        "unused",
        output_dir=str(tmp_path),
        yosys_binary="yosys",
        run_yosys=unused,
        budget=Budget(60),
    )
    plain = _leftovers(
        _document(_dut({"a": [10]}, 10, 11, 2), _dut({"b": [70]}, 70, 71, 62))
    )
    gold, _ = _leftovers(
        _document(
            _dut({"a": [10]}, 10, 11, 2, "$_DFF_PP1_", reset=9),
            _dut({"b": [70]}, 70, 71, 62, "$_DFF_PP0_", reset=69),
        )
    )

    assert pairing([], *plain) == []
    assert pairing([], gold, []) == []
