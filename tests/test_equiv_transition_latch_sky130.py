"""The register-transition check (issue #12095) on ``klt synthesize``'s
``latch_map`` netlists: a sky130 library latch gating the clock of two
registers, both enable polarities, and gate-side faults. The check's own
rules are pinned in ``tests/test_equiv_transition_latch.py``.
"""

from __future__ import annotations

import os

import pytest

from test_synthesize_arithmetic import _synth_script_path, requires_engine
from test_synthesize_latch_map import (
    _CLOCK_GATE_INTERNAL_RTL,
    _LATCH_CELLS,
    _prove,
    _rewired,
    _run,
    requires_latch_engine,
)

pytestmark = [requires_engine, requires_latch_engine]

_RTL = {
    "negative": _CLOCK_GATE_INTERNAL_RTL,
    "positive": _CLOCK_GATE_INTERNAL_RTL.replace("if (!clk)", "if (clk)"),
}


def _netlist(directory, monkeypatch, polarity, rtl):
    directory.mkdir()
    latch_map = {polarity: _LATCH_CELLS[polarity]}
    report = _run(directory, monkeypatch, latch_map, rtl=rtl)
    script = _synth_script_path(directory, report, "clk_gate")
    with open(os.path.join(os.path.dirname(script), "clk_gate_synth.v")) as handle:
        return handle.read()


def _buffered(netlist):
    """``netlist`` with one buffer on the latch output."""

    netlist = _rewired(netlist, r"\.B\(en_l\)", ".B(en_b)")
    buffer = "wire en_b;\n  sky130_fd_sc_hd__buf_1 buffer_ (.A(en_l), .X(en_b));\n"
    return _rewired(netlist, r"\nendmodule", f"\n  {buffer}endmodule")


@pytest.mark.parametrize("buffered", [False, True], ids=["direct", "buffered"])
@pytest.mark.parametrize("polarity", ["negative", "positive"])
def test_transition_first_proves_a_mapped_latch(
    tmp_path, monkeypatch, polarity, buffered
):
    rtl = _RTL[polarity]
    netlist = _netlist(tmp_path / "synth", monkeypatch, polarity, rtl)
    gate = _buffered(netlist) if buffered else netlist

    report = _prove(
        tmp_path / "proof", monkeypatch, gate, rtl=rtl, transition_first=True
    )

    assert report["status"] == "equivalent"
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["register_types"] == {"$_DFF_P_": 2, "$_DLATCH_": 1}


def test_a_pair_stage_one_cannot_decide_is_proven(tmp_path, monkeypatch):
    """The registers' and latch's names stay stable, spelled with ``/`` in the
    netlist as a P&R tool writes them, which stage 1 does not pair."""

    rtl = _RTL["negative"]
    netlist = _netlist(tmp_path / "synth", monkeypatch, "negative", rtl)
    for name in ("en_l", "s0"):
        rtl = rtl.replace(name, rf"\u.{name} ")
        netlist = netlist.replace(name, rf"\u/{name} ")

    report = _prove(tmp_path / "proof", monkeypatch, netlist, rtl=rtl)

    assert report["status"] == "equivalent"
    assert report["coverage"]["equiv_cells"]["unproven"] > 0
    assert report["transition_check"]["status"] == "proven"


#: The latch also at a port, so no fault on it goes unobserved.
_OBSERVED_RTL = _RTL["negative"].replace("output reg q);", "output reg q, output lo);")
_OBSERVED_RTL = _OBSERVED_RTL.replace(
    "wire gclk = clk & en_l;", "wire gclk = clk & en_l;\n  assign lo = en_l;"
)


def _on_the_enable(cell):
    """Put ``cell`` between ``clk`` and the latch's ``GATE_N``."""

    return [
        (r"\.GATE_N\(clk\)", ".GATE_N(g)"),
        (r"\nendmodule", f"\n  wire g;\n  sky130_fd_sc_hd__{cell}\nendmodule"),
    ]


_FAULTS = {
    "latch-polarity": [(r"dlxtn_1", "dlxtp_1"), (r"\.GATE_N\(clk\)", ".GATE(clk)")],
    "latch-data": [(r"\.D\(en\)", ".D(d)")],
    "enable-logic": _on_the_enable("or2_1 fault_ (.A(clk), .B(d), .X(g));"),
    "latch-bypassed": [(r"\.B\(en_l\)", ".B(en)")],
    "latch-to-flip-flop": [(r"dlxtn_1", "dfxtp_1"), (r"\.GATE_N\(clk\)", ".CLK(clk)")],
    "flip-flop-to-latch": [
        (
            r"dfxtp_1 (\S+) \(\s*\.CLK\(gclk\),(\s*)\.D\(d\),",
            r"dlxtp_1 \1 (.GATE(gclk),\2.D(d),",
        )
    ],
}


@pytest.mark.parametrize("edits", list(_FAULTS.values()), ids=list(_FAULTS))
def test_a_gate_side_fault_is_never_proven(tmp_path, monkeypatch, edits):
    netlist = _netlist(tmp_path / "synth", monkeypatch, "negative", _OBSERVED_RTL)
    for pattern, replacement in edits:
        netlist = _rewired(netlist, pattern, replacement)

    report = _prove(
        tmp_path / "proof",
        monkeypatch,
        netlist,
        rtl=_OBSERVED_RTL,
        transition_first=True,
    )

    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] != "proven"


def test_the_observed_netlist_is_proven_unedited(tmp_path, monkeypatch):
    """The control for the faults above."""

    netlist = _netlist(tmp_path / "synth", monkeypatch, "negative", _OBSERVED_RTL)

    report = _prove(
        tmp_path / "proof",
        monkeypatch,
        netlist,
        rtl=_OBSERVED_RTL,
        transition_first=True,
    )

    assert report["transition_check"]["status"] == "proven"


def test_the_check_refuses_a_flip_flop_for_a_latch_behind_the_gated_clock(
    tmp_path, monkeypatch
):
    """With the latch visible only through the gated clock, a flip-flop on the
    closing edge settles to the same values, which stage 1's untimed model
    accepts by itself. The transition check does not."""

    rtl = _RTL["negative"]
    netlist = _netlist(tmp_path / "synth", monkeypatch, "negative", rtl)
    for pattern, replacement in _FAULTS["latch-to-flip-flop"]:
        netlist = _rewired(netlist, pattern, replacement)

    report = _prove(
        tmp_path / "proof", monkeypatch, netlist, rtl=rtl, transition_first=True
    )

    assert report["transition_check"]["status"] == "unsupported"
    assert "$_DLATCH_ " in report["transition_check"]["reason"]
