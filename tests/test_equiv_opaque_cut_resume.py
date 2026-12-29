"""How a validated ``opaque_cut`` carries through ``--check`` and ``--resume``.

Split from ``tests/test_equiv_opaque_cut_proof.py``; live Yosys runs on the
fixtures of ``tests/test_equiv_opaque_cut.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_sequential
from klayout_tools.equiv_transition import ANALYSIS_SCRIPT
from test_equiv_opaque_cut import _commit, _request, needs_yosys
from test_synthesize_equiv_gate import _write


@needs_yosys
def test_check_reports_a_changed_selection(tmp_path):
    request = _request(tmp_path, name="cut.json", opaque_cut="u_sram")
    committed = _commit(tmp_path, equiv.run_equiv(request))
    matched = equiv.check_equiv_report(committed, request)
    assert matched["status"] == "match"
    assert [c["field"] for c in matched["checks"]][-2:] == [
        "gold.opaque_cut",
        "gate.opaque_cut",
    ]

    uncut = _request(tmp_path, name="uncut.json")
    drifted = equiv.check_equiv_report(committed, uncut)
    assert drifted["status"] == "drifted"
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == [
        "gold.opaque_cut",
        "gate.opaque_cut",
    ]

    without_echo = json.loads(Path(committed).read_text(encoding="utf-8"))
    for label in ("gold", "gate"):
        del without_echo[label]["opaque_cut"]
    stale = _commit(tmp_path, without_echo)
    assert equiv.check_equiv_report(stale, request)["status"] == "drifted"
    plain = equiv.check_equiv_report(stale, uncut)
    assert plain["status"] == "match"
    assert not any(c["field"].endswith(".opaque_cut") for c in plain["checks"])


@needs_yosys
def test_resume_does_not_adopt_a_record_made_with_another_selection(tmp_path):
    """The record a cut run commits must not serve the same design without
    the cut: that request is a different proof."""
    cut = equiv.run_equiv(
        _request(tmp_path, name="cut.json", opaque_cut="u_sram"), resume=True
    )
    assert cut["status"] == "equivalent"
    record = json.loads(Path(cut["resume"]["record_path"]).read_text(encoding="utf-8"))
    assert record["classification"] == "all_proven"

    uncut = equiv.run_equiv(_request(tmp_path, name="uncut.json"), resume=True)

    assert uncut["resume"]["resumed_stage"] == 0
    assert uncut["status"] == "inconclusive"
    assert [d["code"] for d in uncut["diagnostics"]] == ["opaque_cell_unprovable"] * 2
    assert Path(uncut["resume"]["record_path"]).is_file()
    assert uncut["artifacts"]["netlist_path"] is None


@needs_yosys
def test_resume_rejects_an_old_unverified_cut_then_reuses_the_checked_one(tmp_path):
    request = _request(tmp_path, opaque_cut="u_sram")
    report = equiv.run_equiv(request, resume=True)
    path = Path(report["resume"]["record_path"])
    record = json.loads(path.read_text(encoding="utf-8"))
    # Generated for these exact sources/options by the pre-validation fingerprinter.
    record["fingerprint"] = (
        "8a29a7a4a21d43af0212c8f3eb79e2489c4d7cd248517a654097927dc6178004"
    )
    _write(path, json.dumps(record))

    rebuilt = equiv.run_equiv(request, resume=True)
    assert rebuilt["resume"]["resumed_stage"] == 0
    assert "resume_stage_record_discarded" in [
        d["code"] for d in rebuilt["diagnostics"]
    ]
    assert equiv.run_equiv(request, resume=True)["resume"]["resumed_stage"] == 1


@needs_yosys
@pytest.mark.parametrize("transition_first", [False, True])
@pytest.mark.parametrize("gate_input", ["constant", "different-init", "matching-init"])
def test_cut_checks_the_macro_input_from_the_first_edge_even_on_resume(
    tmp_path, gate_input, transition_first, monkeypatch
):
    gold = """\
module seq(input clk, output reg [3:0] y);
  reg armed = 0;
  wire [3:0] q;
  sram_256x32 u_sram(.clk(clk), .A({4{armed}}), .Q(q));
  always @(posedge clk) begin
    armed <= 1;
    y <= q;
  end
endmodule
"""
    gate = {
        "constant": gold.replace(".A({4{armed}})", ".A(4'hf)"),
        "different-init": gold.replace("armed = 0", "armed = 1"),
        "matching-init": gold,
    }[gate_input]
    request = _request(
        tmp_path,
        rtl=gold,
        gate_rtl=gate,
        opaque_cut="u_sram",
        transition_first=transition_first,
    )
    scripts = []
    real = equiv_sequential._run_yosys_subprocess

    def record(script, *args, **kwargs):
        scripts.append(Path(script).name)
        return real(script, *args, **kwargs)

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", record)
    for resume in (False, True):
        scripts.clear()
        report = equiv.run_equiv(request, resume=resume)
        assert scripts.count(ANALYSIS_SCRIPT) == 1
        if resume:
            skipped = transition_first and gate_input == "matching-init"
            assert report["resume"]["resumed_stage"] == (0 if skipped else 1)
        if gate_input == "matching-init":
            assert report["status"] == "equivalent"
            assert report["transition_check"]["status"] == "proven"
        else:
            assert report["status"] == "inconclusive"
            assert report["transition_check"]["status"] == "unsupported"
            assert (
                "corresponding initial states" in report["diagnostics"][-1]["message"]
            )
