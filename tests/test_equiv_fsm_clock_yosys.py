"""A gate clock the gold leaves undefined must not hide a wrong netlist
(issue #12502), with real Yosys and no PDK.

The gold counts four states and loads ``q`` in state 1 only, and its enable
is a don't-care in state 3, which no reset reaches. Each wrong gate has a
one-hot state register and gates ``q``'s clock with an enable that is also 1
in state 3, so it loads ``q`` there. Every pair is given the map.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import equiv_seq_stage1, equiv_stage
from klayout_tools.equiv import run_equiv
from test_equiv_fsm_encoding import _COUNTER_RTL, _RING_RTL

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_MAP = ".fsm top state\n.map 00 ---1\n.map 01 --1-\n.map 10 -1--\n.map 11 1---\n"
_PORTS = "input clk, input rst, output done, input [1:0] d, output reg [1:0] q"
_TOG = (
    "  reg tog;\n"
    "  always @(posedge clk or posedge rst) if (rst) tog <= 1'b0; else tog <= ~tog;\n"
)
_LATCH = "  reg lat;\n  always @* if (!clk) lat = {net};\n  wire gclk = clk & lat;\n"
_OR = "  wire gclk = clk | ~{net};\n"
_CFG_PORTS = ", input cwe, input ci"
_CFG = "  reg cfg; always @* if (cwe) cfg = ci;\n"


def _gold(declare: str, condition: str = "en", ports: str = "") -> str:
    """``q`` loads while ``condition`` holds, and never in state 3."""

    return (
        f"module top({_PORTS}{ports});\n"
        "  reg [1:0] state;\n"
        "  always @(posedge clk or posedge rst) if (rst) state <= 2'd0;\n"
        "    else state <= state + 1;\n"
        "  assign done = (state == 2'd3);\n"
        f"{declare}"
        "  always @(posedge clk or posedge rst)\n"
        f"    if (rst) q <= 2'd0; else if (state != 2'd3 && {condition})"
        " q <= d;\n"
        "endmodule\n"
    )


def _gate(
    declare: str, *, clock: str = _LATCH, net: str = "en", ports: str = ""
) -> str:
    """``q`` loads on the clock that ``clock`` gates with ``net``."""

    return (
        f"module top({_PORTS}{ports});\n"
        "  reg [3:0] state;\n"
        "  always @(posedge clk or posedge rst) if (rst) state <= 4'b0001;\n"
        "    else state <= {state[2:0], state[3]};\n"
        "  assign done = state[3];\n"
        f"{declare}{clock.format(net=net)}"
        "  always @(posedge gclk or posedge rst) if (rst) q <= 2'd0; else q <= d;\n"
        "endmodule\n"
    )


_DONT_CARE = "state == 2'd3 ? 1'bx : "
_RIGHT, _WRONG = "state[1]", "state[1] | state[3]"
_GO = ", input go"
_EN = ", output en"


def _pair(name: str, enable: str, dont_care: bool = True) -> tuple[str, str, dict]:
    """The issue's pairs by letter, with the gate's ``enable``."""

    gold_enable = f"{_DONT_CARE if dont_care else ''}state == 2'd1"
    if name == "C":  # The undefined net is upstream of the latched one.
        gold = _gold(f"  wire sel = {gold_enable};\n", "sel && go", _GO)
        declare = f"  wire sel = {enable};\n  wire n1 = sel & go;\n"
        return gold, _gate(declare, net="n1", ports=_GO), {}
    if name == "D":  # The enable is an output port on both sides.
        gold = _gold(f"  assign en = {gold_enable};\n", ports=_EN)
        return gold, _gate(f"  assign en = {enable};\n", ports=_EN), {}
    gate = _gate(f"  wire en = {enable};\n", clock=_OR if name == "B" else _LATCH)
    extra = {"register_map": {"state": "state", "q": "q"}} if name == "E" else {}
    return _gold(f"  wire en = {gold_enable};\n"), gate, extra


def _toggled(enable: str, dont_care: bool, ports: str = "") -> tuple[str, str]:
    """The enable also depends on ``tog``, a register outside the map."""

    net = "assign en" if ports else "wire en"
    gold_enable = f"{_DONT_CARE if dont_care else ''}(state == 2'd1 && tog)"
    gold = _gold(f"{_TOG}  {net} = {gold_enable};\n", ports=ports)
    return gold, _gate(f"{_TOG}  {net} = ({enable}) & tog;\n", ports=ports)


def _report(
    tmp_path: Path, gold: str, gate: str, extra: dict | None = None, resume=False
) -> dict:
    for name, text in (("gold.v", gold), ("gate.v", gate), ("map.enc", _MAP)):
        (tmp_path / name).write_text(text, encoding="utf-8")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "gold": {"sources": ["gold.v"], "top": "top"},
                "gate": {"sources": ["gate.v"], "top": "top"},
                "engine": "yosys-sequential",
                "fsm_encoding": "map.enc",
                **(extra or {}),
            }
        ),
        encoding="utf-8",
    )
    return run_equiv(str(request), resume=resume)


def _codes(report: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in report["diagnostics"]]


def _unpaired(report: dict) -> list[str]:
    path = report["artifacts"]["stage1_blacklist_path"]
    return [] if path is None else Path(path).read_text(encoding="utf-8").split()


def _cells(report: dict) -> tuple[int, int]:
    cells = report["coverage"]["equiv_cells"]
    return cells["proven"], cells["total"]


# --------------------------------------------------------------------------- #
# The wrong gates
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["A", "B", "C", "D", "E"])
def test_a_gate_that_loads_in_the_dont_care_state_is_not_equivalent(tmp_path, name):
    gold, gate, extra = _pair(name, _WRONG)
    report = _report(tmp_path, gold, gate, extra)

    assert report["status"] == "inconclusive"
    assert report["coverage"]["equiv_cells"]["unproven"] == 2  # both bits of q
    assert report["reset_check"] is None


def test_a_wrong_enable_behind_another_register_is_not_equivalent(tmp_path):
    report = _report(tmp_path, *_toggled(_WRONG, dont_care=True))

    assert report["status"] == "inconclusive"
    assert _unpaired(report) == ["en"]


def test_a_stored_proof_from_before_the_fix_is_not_adopted(tmp_path, monkeypatch):
    gold, gate, _ = _pair("A", _WRONG)
    with monkeypatch.context() as before:
        before.setattr(
            equiv_seq_stage1, "clocked_model_lines", lambda encfile: ["clk2fflogic"]
        )
        before.setattr(equiv_stage, "_STAGE1_PROOF_VERSION", 5)
        assert _report(tmp_path, gold, gate, resume=True)["status"] == "equivalent"
        again = run_equiv(str(tmp_path / "request.json"), resume=True)
        assert again["resume"]["resumed_stage"] == 1

    report = run_equiv(str(tmp_path / "request.json"), resume=True)

    assert report["status"] == "inconclusive"
    assert report["resume"]["resumed_stage"] == 0


# --------------------------------------------------------------------------- #
# The right gates
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["A", "B", "C", "D", "E"])
def test_a_gate_that_holds_in_the_dont_care_state_is_equivalent(tmp_path, name):
    gold, gate, extra = _pair(name, _RIGHT)
    report = _report(tmp_path, gold, gate, extra)

    assert report["status"] == "equivalent"
    assert report["reset_check"]["status"] == "proven"


def test_clock_logic_of_a_right_gate_reads_its_own_nets(tmp_path):
    """Paired, the gate's enable is the gold's ``x`` in state 3, and the
    register it clocks cannot be proven. Its own enable is 0 there."""

    report = _report(tmp_path, *_toggled(_RIGHT, dont_care=True))

    assert report["status"] == "equivalent"
    assert _unpaired(report) == ["en"]
    assert "equiv_cutpoint_refinement" in _codes(report)
    assert report["reset_check"]["status"] == "proven"


@pytest.mark.parametrize(
    ("pair", "cells"),
    [
        (_pair("A", _RIGHT, dont_care=False)[:2], (6, 6)),
        (_pair("B", _RIGHT, dont_care=False)[:2], (6, 6)),
        (_pair("D", _RIGHT, dont_care=False)[:2], (6, 6)),
        (_toggled(_RIGHT, dont_care=False), (7, 7)),
        (_toggled(_RIGHT, dont_care=False, ports=_EN), (7, 7)),
    ],
    ids=["latch", "or-gate", "port", "other-register", "port-other-register"],
)
def test_a_clock_gate_without_a_dont_care_keeps_every_pair(tmp_path, pair, cells):
    report = _report(tmp_path, *pair)

    assert report["status"] == "equivalent"
    assert _cells(report) == cells
    assert _unpaired(report) == []
    assert _codes(report) == []


@pytest.mark.parametrize("name", ["A", "B"])
def test_a_wrong_enable_without_a_dont_care_is_still_inconclusive(tmp_path, name):
    gold, gate, _ = _pair(name, _WRONG, dont_care=False)
    report = _report(tmp_path, gold, gate)

    assert report["status"] == "inconclusive"


@pytest.mark.parametrize("packed", [False, True], ids=["scalar", "mixed-bus"])
def test_unrelated_refinement_keeps_both_clock_latches_paired(tmp_path, packed):
    """Both sides gate q identically. Only the unrelated wire n differs."""

    def with_clock(rtl: str, enable: str, logic: str) -> str:
        config = f"{_CFG}  wire en = {enable};\n"
        if packed:
            # One wire holds the latch in bit 0 and logic in bit 1.
            config = (
                "  reg [1:0] cfg;\n"
                "  always @* begin\n"
                "    if (cwe) cfg[0] = ci;\n"
                f"    cfg[1] = ({enable}) & r;\n"
                "  end\n"
            )
        clock = _LATCH.format(net="cfg[0] & cfg[1]" if packed else "en & cfg")
        return rtl.replace(
            "output done",
            f"output done{_CFG_PORTS}, output z, input [1:0] d, output reg [1:0] q",
        ).replace(
            "endmodule",
            "  reg r; always @(posedge clk or posedge rst)\n"
            "    if (rst) r <= 0; else r <= d[0];\n"
            f"{config}{clock}"
            "  always @(posedge gclk or posedge rst) if (rst) q <= 0; else q <= d;\n"
            f"  {logic}\nendmodule",
        )

    gold = with_clock(_COUNTER_RTL, "state == 2'd1", "wire n = r & d[1]; assign z = n;")
    gate = with_clock(_RING_RTL, _RIGHT, "wire n = r | d[1]; assign z = n & r & d[1];")
    report = _report(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    assert _unpaired(report) == ["n"]
    assert _cells(report) == (11, 11)
    assert report["reset_check"]["status"] == "proven"


def test_a_mixed_clock_bus_can_be_unpaired_when_its_register_has_a_pair(tmp_path):
    """The separate tog pair preserves state when refinement drops the bus."""

    gold = _gold(
        f"{_TOG}  wire [1:0] bus = {{tog, {_DONT_CARE}(state == 2'd1 && tog)}};\n",
        "bus[0] && bus[1]",
    )
    gate = _gate(
        f"{_TOG}  wire [1:0] bus = {{tog, state[1] & tog}};\n", net="bus[0] & bus[1]"
    )
    report = _report(tmp_path, gold, gate)

    assert report["status"] == "equivalent"
    assert _unpaired(report) == ["bus"]
    assert _cells(report) == (6, 6)


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
def test_dont_care_refinement_keeps_the_configuration_latch_paired(tmp_path, enable):
    """Induction needs cfg to agree even while cwe stays low indefinitely."""

    gold = _gold(
        f"{_CFG}{_TOG}  wire en = {_DONT_CARE}(state == 2'd1 && tog);\n",
        "en && cfg",
        _CFG_PORTS,
    )
    gate = _gate(
        f"{_CFG}{_TOG}  wire en = ({enable}) & tog;\n",
        net="en & cfg",
        ports=_CFG_PORTS,
    )
    report = _report(tmp_path, gold, gate)

    assert _unpaired(report) == ["en"]
    if enable == _RIGHT:
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
    else:
        assert report["status"] == "inconclusive"
        assert report["coverage"]["equiv_cells"]["unproven"] == 2


# --------------------------------------------------------------------------- #
# Stored values the gate names differently, or holds inverted
# --------------------------------------------------------------------------- #

_ARMED = (
    "  reg armed;\n"
    "  always @(posedge clk or posedge rst) if (rst) armed <= 1'b1;\n"
    "    else if (go) armed <= ~armed;\n"
    "  always @(posedge clk or posedge rst) if (rst) seen <= 1'b0;\n"
    "    else seen <= armed;\n"
)
_ARMED_PORTS = ", input go, output reg seen"


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
def test_a_register_synthesis_stores_inverted_stays_paired(tmp_path, enable):
    """`armed` resets to 1, and the library only has a flip-flop that resets
    to 0. So the netlist stores ~armed, and names an inverter `armed`."""

    gold = _gold(
        f"{_ARMED}  wire en = {_DONT_CARE}(state == 2'd1 && armed);\n",
        ports=_ARMED_PORTS,
    )
    rtl = tmp_path / "rtl.v"
    rtl.write_text(
        _gate(f"{_ARMED}  wire en = ({enable}) & armed;\n", ports=_ARMED_PORTS),
        encoding="utf-8",
    )
    subprocess.run(
        [
            "yosys",
            "-q",
            "-p",
            "read_verilog rtl.v; synth -top top -flatten; dfflegalize "
            "-cell $_DFF_PP0_ x -cell $_DLATCH_P_ x -cell $_DLATCH_N_ x; "
            "abc -g AND,OR,XOR; opt_clean; write_verilog -noattr netlist.v",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    gate = (tmp_path / "netlist.v").read_text(encoding="utf-8")
    assert re.search(r"assign armed = ~", gate)
    report = _report(tmp_path, gold, gate)

    assert _unpaired(report) == ["en"]
    if enable == _RIGHT:
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
    else:
        assert report["status"] == "inconclusive"
        assert report["coverage"]["equiv_cells"]["unproven"] == 2


_INVERTED_TOG = _TOG.replace("tog", "{reg}").replace("1'b0", "1'b1")
_STORED = {
    # What the gold and the gate declare for the net the enable reads.
    "register": ("tog", _TOG, _INVERTED_TOG.format(reg="tog_n")),
    "latch": ("cfg", _CFG, "  reg cfg_n; always @* if (cwe) cfg_n = ~ci;\n"),
    "both-sides": (
        "tog",
        _INVERTED_TOG.format(reg="tog_n") + "  wire tog = ~tog_n;\n",
        _INVERTED_TOG.format(reg="tog_m"),
    ),
}


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
@pytest.mark.parametrize("dont_care", [False, True], ids=["defined", "dont-care"])
@pytest.mark.parametrize("stored", _STORED)
def test_inverted_storage_in_the_clock_logic_stays_paired(
    tmp_path, stored, dont_care, enable
):
    """The unrelated wire `n` needs a refinement with or without an `x`."""

    net, gold_store, gate_store = _STORED[stored]
    reg = re.search(r"reg (\w+);", gate_store)[1]
    ports = f"{_CFG_PORTS}, output z"
    plain = (
        "  reg r; always @(posedge clk or posedge rst)"
        " if (rst) r <= 1'b0; else r <= d[0];\n"
    )
    x = _DONT_CARE if dont_care else ""
    gold = _gold(
        f"{gold_store}{plain}  wire n = r & d[1];\n  assign z = n;\n"
        f"  wire en = {x}(state == 2'd1 && {net});\n",
        ports=ports,
    )
    gate = _gate(
        f"{gate_store}  wire {net} = ~{reg};\n{plain}"
        f"  wire n = r | d[1];\n  assign z = n & r & d[1];\n"
        f"  wire en = ({enable}) & {net};\n",
        ports=ports,
    )
    report = _report(tmp_path, gold, gate)

    if enable == _RIGHT:
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
        assert _unpaired(report) == (["en", "n"] if dont_care else ["n"])
    else:
        assert report["status"] == "inconclusive"
        assert report["coverage"]["equiv_cells"]["unproven"] == 2
        assert net not in _unpaired(report)


@pytest.mark.parametrize("enable", [_RIGHT, _WRONG], ids=["right", "wrong"])
def test_a_register_unproven_only_because_of_its_clock_stays_paired(tmp_path, enable):
    """`o` shows one function of `q`, so the proof needs the pair for `q`. The
    first pass cannot prove `q`, as its clock still reads the gold's `x`."""

    def hide(rtl: str) -> str:
        return rtl.replace("output reg [1:0] q", "output o").replace(
            "endmodule", "  assign o = &q & tog;\nendmodule"
        )

    storage = f"  reg [1:0] q;\n{_TOG}"
    gold = _gold(f"{storage}  wire en = {_DONT_CARE}(state == 2'd1 && tog);\n")
    gate = _gate(f"{storage}  wire en = ({enable}) & tog;\n")
    report = _report(tmp_path, hide(gold), hide(gate))

    if enable == _RIGHT:
        assert report["status"] == "equivalent"
        assert _unpaired(report) == ["en"]
    else:
        assert report["status"] == "inconclusive"


# --------------------------------------------------------------------------- #
# An output port that feeds a gate clock
# --------------------------------------------------------------------------- #


def test_a_wrong_output_port_that_feeds_a_clock_is_still_compared(tmp_path):
    gold, gate, _ = _pair("D", _WRONG, dont_care=False)
    report = _report(tmp_path, gold, gate)

    assert report["status"] == "inconclusive"
    assert {"name": "en", "width": 1} in report["coverage"]["output_bits"]["ports"]
    assert _cells(report) == (5, 6)  # The port's own pair is the unproven one.
    assert _unpaired(report) == []


@pytest.mark.parametrize("resume", [False, True])
def test_a_port_the_gold_leaves_undefined_names_the_limit(tmp_path, resume):
    """The port is driven by logic of the gate's own, and stays paired."""

    pair = _toggled(_RIGHT, dont_care=True, ports=_EN)
    report = _report(tmp_path, *pair, resume=resume)
    if resume:
        report = run_equiv(str(tmp_path / "request.json"), resume=True)
        assert report["resume"]["resumed_stage"] == 1

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    assert _unpaired(report) == []
    [limit] = [d for d in report["diagnostics"] if d["severity"] == "warning"][:1]
    assert limit["code"] == "fsm_clock_reads_output_port"
    assert "output port(s) en reach the clock" in limit["message"]
