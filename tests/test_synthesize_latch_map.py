"""``request.latch_map`` (issue #4458): map inferred latches onto library cells,
and the latch verdict that stands without it (issue #10775)."""

from __future__ import annotations

import json
import os
import re

import pytest

from klayout_tools import synthesize, synthesize_latch_map
from klayout_tools.cli import main
from klayout_tools.equiv import run_equiv
from klayout_tools.synthesize import SynthesizeError, _write_script
from test_synthesize import _REAL_SKY130_VARIANT, _base_request, _write_request
from test_synthesize_arithmetic import _synth_script_path, requires_engine
from test_synthesize_structural import _ACCIDENTAL_LATCH_RTL, _AUTO_MAPPED_LATCH

_POS = {"cell": "DLAT", "enable": "GATE", "data": "D", "q": "Q"}
_NEG = {"cell": "DLATN", "enable": "GATE_N", "data": "D", "q": "Q"}

#: The common open-source clock gate: a transparent-low latch plus an AND.
_CLOCK_GATE_RTL = """
module clk_gate (input clk, input en, output gclk);
  reg en_l;
  always @* if (!clk) en_l = en;
  assign gclk = clk & en_l;
endmodule
"""

#: The same gate driving one register from the gated clock, which is itself
#: a port (issue #10870).
_CLOCK_GATE_REGISTER_RTL = """
module clk_gate (input clk, input en, input d, output gclk, output reg q);
  reg en_l;
  always @* if (!clk) en_l = en;
  assign gclk = clk & en_l;
  always @(posedge gclk) q <= d;
endmodule
"""

#: The same gate with an internal gated clock and two registers on it.
_CLOCK_GATE_INTERNAL_RTL = """
module clk_gate (input clk, input en, input d, output reg q);
  reg en_l, s0;
  always @* if (!clk) en_l = en;
  wire gclk = clk & en_l;
  always @(posedge gclk) s0 <= d;
  always @(posedge gclk) q <= s0 ^ d;
endmodule
"""


def _request(latch_map, **extra):
    request = {"sources": ["a.v"], "hdl_toplevel": "t", "pdk": {}}
    if latch_map is not None:
        request["latch_map"] = latch_map
    request.update(extra)
    return request


def test_absent_latch_map_resolves_to_none():
    assert synthesize._resolve_latch_map(_request(None)) is None


def test_latch_map_is_an_allowed_request_key():
    assert "latch_map" in synthesize._ALLOWED_REQUEST_KEYS


def test_resolve_accepts_one_or_both_polarities():
    one = synthesize._resolve_latch_map(_request({"negative": _NEG}))
    assert one == {"negative": _NEG}
    both = synthesize._resolve_latch_map(_request({"positive": _POS, "negative": _NEG}))
    assert set(both) == {"positive", "negative"}


@pytest.mark.parametrize(
    "latch_map, fragment",
    [
        ([], "non-empty object"),
        ({}, "non-empty object"),
        ({"sideways": _POS}, "sideways"),
        ({"positive": "DLAT"}, "must be an object"),
        ({"positive": {**_POS, "extra": "x"}}, "extra"),
        (
            {"positive": {k: v for k, v in _POS.items() if k != "q"}},
            "latch_map.positive.q",
        ),
        ({"positive": {**_POS, "cell": ""}}, "latch_map.positive.cell"),
        ({"positive": {**_POS, "data": "a b"}}, "latch_map.positive.data"),
        ({"positive": {**_POS, "q": "D"}}, "distinct"),
    ],
)
def test_resolve_rejects_malformed_latch_map(latch_map, fragment):
    with pytest.raises(SynthesizeError) as excinfo:
        synthesize._resolve_latch_map(_request(latch_map))
    assert fragment in str(excinfo.value)


def test_unknown_cell_is_rejected(tmp_path):
    liberty = tmp_path / "t.lib"
    liberty.write_text("library (t) { cell (DLAT) { area : 1; } }\n")
    block = synthesize._validate_latch_map_against_liberty(
        {"positive": _POS}, str(liberty)
    )
    assert block["validated"] is True
    with pytest.raises(SynthesizeError, match="DLATN"):
        synthesize._validate_latch_map_against_liberty({"negative": _NEG}, str(liberty))


def test_techmap_text_maps_only_requested_polarities():
    text = synthesize_latch_map.latch_map_techmap_text({"negative": _NEG})
    assert "module \\$_DLATCH_N_ (input E, input D, output Q);" in text
    assert "DLATN _TECHMAP_REPLACE_ (.GATE_N(E), .D(D), .Q(Q));" in text
    assert "$_DLATCH_P_" not in text


def _script_lines(tmp_path, **kwargs):
    script_path = tmp_path / "synth.ys"
    _write_script(
        script_path=str(script_path),
        sources=["/abs/design.v"],
        hdl_toplevel="top",
        liberty_path="/abs/lib.lib",
        stats_path="/abs/stats.json",
        netlist_path="/abs/out.v",
        **kwargs,
    )
    return script_path.read_text().splitlines()


def test_script_is_unchanged_without_latch_map(tmp_path):
    lines = _script_lines(tmp_path)
    assert not any("techmap" in line for line in lines)
    # Issue #10176: `synth` always records its FSM encoding map beside the
    # netlist, so it is there whenever a later `klt equiv` needs it.
    synth = "synth -top top -encfile /abs/top_fsm.enc"
    assert lines[6:8] == [synth, "dfflibmap -liberty /abs/lib.lib"]


def test_latch_techmap_runs_between_synth_and_dfflibmap(tmp_path):
    lines = _script_lines(tmp_path, latch_techmap_path="/abs/latch_map.v")
    assert lines.index("synth -top top -encfile /abs/top_fsm.enc") + 1 == lines.index(
        "techmap -map /abs/latch_map.v"
    )
    assert lines.index("techmap -map /abs/latch_map.v") + 1 == lines.index(
        "dfflibmap -liberty /abs/lib.lib"
    )


def test_pre_map_stat_sits_between_latch_techmap_and_dfflibmap(tmp_path):
    """Issue #10775: the stat `structural.latches` is read from must see
    every inferred latch as a `$_DLATCH_*_` primitive, so it runs after the
    `latch_map` techmap (a latch the request mapped is exempt) and before
    `dfflibmap` (which maps the rest on Yosys 0.69+)."""
    pre_map = "tee -q -o /abs/pre_map.json stat -json -top top"
    dfflibmap = "dfflibmap -liberty /abs/lib.lib"
    lines = _script_lines(tmp_path, pre_map_stats_path="/abs/pre_map.json")
    after_synth = lines.index("synth -top top -encfile /abs/top_fsm.enc") + 1
    assert lines[after_synth : after_synth + 2] == [pre_map, dfflibmap]
    lines = _script_lines(
        tmp_path,
        latch_techmap_path="/abs/latch_map.v",
        pre_map_stats_path="/abs/pre_map.json",
    )
    after_synth = lines.index("synth -top top -encfile /abs/top_fsm.enc") + 1
    assert lines[after_synth : after_synth + 3] == [
        "techmap -map /abs/latch_map.v",
        pre_map,
        dfflibmap,
    ]


_LATCH_CELLS = {
    "positive": {
        "cell": "sky130_fd_sc_hd__dlxtp_1",
        "enable": "GATE",
        "data": "D",
        "q": "Q",
    },
    "negative": {
        "cell": "sky130_fd_sc_hd__dlxtn_1",
        "enable": "GATE_N",
        "data": "D",
        "q": "Q",
    },
}

requires_latch_engine = pytest.mark.skipif(
    _REAL_SKY130_VARIANT is None,
    reason="needs yosys and an installed sky130_fd_sc_hd liberty",
)


def _run(
    tmp_path, monkeypatch, latch_map, rtl=_CLOCK_GATE_RTL, run_kwargs=None, **extra
):
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "clk_gate.v").write_text(rtl)
    request = {
        "sources": ["clk_gate.v"],
        "hdl_toplevel": "clk_gate",
        "pdk": {"cell_library": "sky130_fd_sc_hd"},
    }
    if latch_map is not None:
        request["latch_map"] = latch_map
    request.update(extra)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    return synthesize.run_synthesize(str(request_path), **(run_kwargs or {}))


@requires_engine
@requires_latch_engine
def test_integration_clock_gate_maps_to_library_latch(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, {"negative": _LATCH_CELLS["negative"]})
    counts = report["instance_counts_by_type"]
    assert not any("dlatch" in name.lower() for name in counts)
    assert counts["sky130_fd_sc_hd__dlxtn_1"] == 1
    assert report["structural"]["latches"] == 0
    assert report["structural"]["has_critical"] is False
    assert report["latch_map"]["validated"] is True
    script = _synth_script_path(tmp_path, report, "clk_gate")
    techmap = os.path.join(os.path.dirname(script), "clk_gate_latch_map.v")
    assert os.path.isfile(techmap)
    assert "techmap -map" in open(script).read()


def _yosys_at_least(engine_version: str | None, minimum: tuple[int, int]) -> bool:
    match = re.match(r"(\d+)\.(\d+)", engine_version or "")
    return match is not None and tuple(map(int, match.groups())) >= minimum


def _maps_latches(report) -> bool:
    """Yosys 0.69 is the first release whose `dfflibmap` maps latches itself
    (issue #10775); before it an unmapped latch stays `$_DLATCH_*_`."""
    return _yosys_at_least(report["engine_version"], (0, 69))


@requires_engine
@requires_latch_engine
def test_integration_without_latch_map_response_has_no_latch_map(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, None, structural={"expected_latches": 1})
    assert "latch_map" not in report
    assert report["structural"]["latches"] == 1
    assert report["structural"]["has_critical"] is False
    counts = report["instance_counts_by_type"]
    # The transparent-low latch ends on `dlxtn_1` once `dfflibmap` maps
    # latches, and on the bare `$_DLATCH_N_` primitive before that.
    assert ("sky130_fd_sc_hd__dlxtn_1" in counts) is _maps_latches(report)
    assert any("dlatch" in n.lower() for n in counts) is (not _maps_latches(report))
    script = open(_synth_script_path(tmp_path, report, "clk_gate")).read()
    assert "techmap" not in script


@requires_engine
@requires_latch_engine
def test_integration_unmapped_polarity_stays_a_latch(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        {"positive": _LATCH_CELLS["positive"]},
        structural={"expected_latches": 1},
    )
    assert report["structural"]["latches"] == 1
    assert report["structural"]["unexpected_latches"] == 0


def _accidental_latch_request(tmp_path, monkeypatch, **extra) -> str:
    """The issue #10775 request, written next to its Verilog in ``tmp_path``."""
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(_ACCIDENTAL_LATCH_RTL)
    return _write_request(
        tmp_path / "request.json",
        _base_request(hdl_toplevel="top", sources=["top.v"], **extra),
    )


@requires_engine
@requires_latch_engine
def test_cli_accidental_latch_exits_three_on_every_yosys(tmp_path, monkeypatch, capsys):
    """Issue #10775: the request from the issue exits `3` whether or not the
    Yosys in use maps the latch onto a library cell."""
    request_path = _accidental_latch_request(tmp_path, monkeypatch)

    exit_code = main(["synthesize", request_path, "--format", "json"])

    assert exit_code == 3
    report = json.loads(capsys.readouterr().out)
    assert report["structural"] == {
        "latches": 1,
        "expected_latches": 0,
        "unexpected_latches": 1,
        "comb_loops": 0,
        "multi_driven": 0,
        "open_input_pins": 0,
        "undriven_nets": 0,
        "unchecked_cells": [],
        "open_inputs": [],
        "has_critical": True,
    }
    counts = report["instance_counts_by_type"]
    if _yosys_at_least(report["engine_version"], (0, 72)):
        assert counts == {_AUTO_MAPPED_LATCH: 1}
    elif _maps_latches(report):
        assert not any(name.startswith("$") for name in counts)
    else:
        assert counts == {"$_DLATCH_P_": 1}
    script_dir = os.path.dirname(_synth_script_path(tmp_path, report, "top"))
    with open(
        os.path.join(script_dir, "top_pre_map_stats.json"), encoding="utf-8"
    ) as handle:
        pre_map = json.load(handle)["modules"]["\\top"]["num_cells_by_type"]
    assert pre_map == {"$_DLATCH_P_": 1}


@requires_engine
@requires_latch_engine
def test_cli_expected_latch_exits_zero_on_every_yosys(tmp_path, monkeypatch, capsys):
    request_path = _accidental_latch_request(
        tmp_path, monkeypatch, structural={"expected_latches": 1}
    )

    exit_code = main(["synthesize", request_path, "--format", "json"])

    assert exit_code == 0
    structural = json.loads(capsys.readouterr().out)["structural"]
    assert structural["latches"] == 1
    assert structural["unexpected_latches"] == 0
    assert structural["has_critical"] is False


@requires_engine
@requires_latch_engine
def test_integration_unknown_library_cell_is_rejected(tmp_path, monkeypatch):
    bad = {"negative": {**_LATCH_CELLS["negative"], "cell": "no_such_latch"}}
    with pytest.raises(SynthesizeError, match="no_such_latch"):
        _run(tmp_path, monkeypatch, bad)


# --- Proving the mapped clock gate with `klt equiv` (issue #10870) ------------


def _synthesize(tmp_path, monkeypatch, rtl):
    """The netlist `klt synthesize` writes for ``rtl`` with the clock gate's
    transparent-low latch mapped onto the sky130 latch."""
    report = _run(
        tmp_path, monkeypatch, {"negative": _LATCH_CELLS["negative"]}, rtl=rtl
    )
    script = _synth_script_path(tmp_path, report, "clk_gate")
    with open(os.path.join(os.path.dirname(script), "clk_gate_synth.v")) as handle:
        return handle.read()


def _prove(directory, monkeypatch, gate, rtl=_CLOCK_GATE_REGISTER_RTL, **extra):
    """One `klt equiv` request: the RTL gold, the ``gate`` netlist, the
    register-correspondence engine and the PDK's liberty for the netlist."""
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    directory.mkdir()
    (directory / "clk_gate.v").write_text(rtl)
    (directory / "gate.v").write_text(gate)
    request = {
        "gold": {"sources": ["clk_gate.v"], "top": "clk_gate"},
        "gate": {"sources": ["gate.v"], "top": "clk_gate"},
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "engine": "yosys-sequential",
        **extra,
    }
    (directory / "equiv.json").write_text(json.dumps(request))
    return run_equiv(str(directory / "equiv.json"))


def _rewired(netlist, pattern, replacement):
    """One gate-side edit of ``netlist``, which must hit exactly one pin."""
    edited, hits = re.subn(pattern, replacement, netlist)
    assert hits == 1, (pattern, hits)
    return edited


#: Gate-side edits of the synthesized clock gate, each one touching the gated
#: clock, as ``(pattern, replacement)`` pairs.
_GATED_CLOCK_EDITS = {
    "latch-transparent-high": [
        (r"dlxtn_1", "dlxtp_1"),
        (r"\.GATE_N\(\s*clk\s*\)", ".GATE(clk)"),
    ],
    "latch-bypassed": [(r"\.B\(\s*en_l\s*\)", ".B(en)")],
    "and-becomes-or": [(r"and2_1", "or2_1")],
    "latch-captures-d": [(r"\.D\(\s*en\s*\)", ".D(d)")],
}


@requires_engine
@requires_latch_engine
def test_integration_clock_gate_equiv_proves_mapped_latch(tmp_path, monkeypatch):
    netlist = _synthesize(tmp_path, monkeypatch, _CLOCK_GATE_REGISTER_RTL)
    report = _prove(tmp_path / "matched", monkeypatch, netlist)
    assert report["status"] == "equivalent"
    assert report["transition_check"] is None


@requires_engine
@requires_latch_engine
@pytest.mark.parametrize(
    "edits", list(_GATED_CLOCK_EDITS.values()), ids=list(_GATED_CLOCK_EDITS)
)
def test_integration_clock_gate_equiv_refuses_a_changed_gated_clock(
    tmp_path, monkeypatch, edits
):
    netlist = _synthesize(tmp_path, monkeypatch, _CLOCK_GATE_REGISTER_RTL)
    for pattern, replacement in edits:
        netlist = _rewired(netlist, pattern, replacement)
    report = _prove(tmp_path / "changed", monkeypatch, netlist)
    # "Not equivalent" is the contract: `inconclusive` also withholds the
    # verdict, so `counterexample` is not required here.
    assert report["status"] != "equivalent"


@requires_engine
@requires_latch_engine
def test_integration_clock_gate_equiv_refuses_a_changed_register_input(
    tmp_path, monkeypatch
):
    netlist = _synthesize(tmp_path, monkeypatch, _CLOCK_GATE_REGISTER_RTL)
    edited = _rewired(netlist, r"\.D\(\s*d\s*\)", ".D(en)")
    report = _prove(tmp_path / "changed", monkeypatch, edited)
    assert report["status"] != "equivalent"


@requires_engine
@requires_latch_engine
def test_integration_clock_gate_equiv_needs_register_names(tmp_path, monkeypatch):
    netlist = _synthesize(tmp_path, monkeypatch, _CLOCK_GATE_INTERNAL_RTL)
    matched = _prove(
        tmp_path / "matched", monkeypatch, netlist, rtl=_CLOCK_GATE_INTERNAL_RTL
    )
    assert matched["status"] == "equivalent"
    renamed = re.sub(r"\bs0\b", "s0_renamed", netlist)
    assert renamed != netlist
    report = _prove(
        tmp_path / "renamed", monkeypatch, renamed, rtl=_CLOCK_GATE_INTERNAL_RTL
    )
    # The latch is modelled (issue #12095); the renamed register is what no
    # name pairs.
    assert report["status"] != "equivalent"
    assert report["transition_check"]["status"] == "unsupported"
    assert "incomplete register map" in report["transition_check"]["reason"]


@requires_engine
@requires_latch_engine
def test_integration_clock_gate_equiv_engine_gate_accepts_mapped_latch(
    tmp_path, monkeypatch
):
    report = _run(
        tmp_path,
        monkeypatch,
        {"negative": _LATCH_CELLS["negative"]},
        rtl=_CLOCK_GATE_REGISTER_RTL,
        run_kwargs={"verify_equivalence": True, "equiv_engine": "yosys-sequential"},
    )
    assert report["equivalence"]["status"] == "equivalent"
