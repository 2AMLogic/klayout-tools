"""Mapped proof input and reset-budget regressions with native Yosys."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_fsm_reset, equiv_sequential, equiv_transition_budget
from klayout_tools.equiv import check_equiv_report, run_equiv
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _RING_RTL,
    _ZERO_HOT_RING_RTL,
)
from test_equiv_fsm_encoding_soundness_yosys import (
    _assert_refused,
    _codes,
    _no_reset,
    _replace_file,
    _report,
)

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)


def _assert_matches(check: dict) -> None:
    # Only the failed entries: pytest truncates the whole list before them, and
    # CI cannot be rerun to ask which it was (issues #11935, #12009).
    assert check["status"] == "match", [c for c in check["checks"] if not c["match"]]


@pytest.mark.parametrize(
    "original,relocated,expected,legacy",
    [
        ("run dir", "retrieved", "drifted", False),
        ("run", "retrieved dir", "match", False),
        ("run", "retrieved dir", "match", True),
    ],
)
def test_mapless_check_requires_the_pin_used_by_the_original_run(
    tmp_path, original, relocated, expected, legacy
):
    original_dir = tmp_path / original
    original_dir.mkdir()
    report = _report(original_dir, _COUNTER_RTL, _COUNTER_RTL, encoding=None)
    assert report["status"] == "equivalent"
    pins = report["provenance"]["input"]
    assert ("elaboration_hash" in pins) == (expected == "drifted")
    pins.pop("elaboration_hash", None)
    if legacy:
        del report["artifacts"]["attempt_dir"]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")

    retrieved_dir = tmp_path / relocated
    retrieved_dir.mkdir()
    for name in ("request.json", "gold.v", "gate.v"):
        shutil.copyfile(original_dir / name, retrieved_dir / name)
    for directory in (original_dir, retrieved_dir):
        check = check_equiv_report(str(committed), str(directory / "request.json"))
        assert check["status"] == expected
        assert [c["field"] for c in check["checks"] if not c["match"]] == (
            ["provenance.input.elaboration_hash"] if expected == "drifted" else []
        )


def test_gate_replaced_after_induction_keeps_the_original_start(tmp_path, monkeypatch):
    launch = equiv_sequential._run_yosys_subprocess

    def replace_gate_after_induction(script, timeout, binary):
        result = launch(script, timeout, binary)
        if Path(script).name == "equiv_seq_stage1.ys":
            _replace_file(tmp_path / "gate.v", _no_reset(_ZERO_HOT_RING_RTL, "4'b0001"))
        return result

    monkeypatch.setattr(
        equiv_sequential, "_run_yosys_subprocess", replace_gate_after_induction
    )
    report = _report(
        tmp_path, _no_reset(_COUNTER_RTL, "2'b00"), _no_reset(_RING_RTL, "4'b1000")
    )
    _assert_refused(report, "fsm_reset_mismatch")
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    assert (
        check_equiv_report(str(committed), str(tmp_path / "request.json"))["status"]
        == "drifted"
    )


@pytest.mark.parametrize(
    ("before", "seed", "diagnostic"),
    [
        ("equiv_make ", 2_130_706_427, "fsm_reset_mismatch"),
        ("write_json ", 2_147_483_646, "fsm_reset_inconclusive"),
    ],
)
def test_reset_proof_checks_the_producers_counter(
    tmp_path, monkeypatch, before, seed, diagnostic
):
    analyze = equiv_fsm_reset._analysis_lines

    def seeded(*args):
        lines = analyze(*args)
        # Cross the old cutoff during pairing. For the exhausted case only
        # raise the counter immediately before export so the producer finishes.
        position = next(i for i, line in enumerate(lines) if line.startswith(before))
        lines[position:position] = ["read_rtlil <<EOT", f"autoidx {seed}", "EOT"]
        return lines

    monkeypatch.setattr(equiv_fsm_reset, "_analysis_lines", seeded)
    report = _report(
        tmp_path, _no_reset(_COUNTER_RTL, "2'b00"), _no_reset(_RING_RTL, "4'b1000")
    )
    _assert_refused(report, diagnostic)
    if diagnostic == "fsm_reset_inconclusive":
        assert (
            "insufficient Yosys auto-name counter space"
            in report["reset_check"]["reason"]
        )
        assert not list(tmp_path.rglob(equiv_fsm_reset.PROOF_SCRIPT))


def test_changed_include_invalidates_induction_and_report(tmp_path):
    include = tmp_path / "impl.vh"
    include.write_text(_no_reset(_RING_RTL, "4'b1000"), encoding="utf-8")
    first = _report(
        tmp_path, _no_reset(_COUNTER_RTL, "2'b00"), '`include "impl.vh"\n', resume=True
    )
    _assert_refused(first, "fsm_reset_mismatch")
    request = str(tmp_path / "request.json")
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(first), encoding="utf-8")
    assert check_equiv_report(str(committed), request)["status"] == "match"

    _replace_file(include, _no_reset(_ZERO_HOT_RING_RTL, "4'b0001"))
    check = check_equiv_report(str(committed), request)
    assert check["status"] == "drifted"
    assert [entry["field"] for entry in check["checks"] if not entry["match"]] == [
        "provenance.input.elaboration_hash"
    ]
    resumed = run_equiv(request, resume=True)
    assert resumed["status"] == "inconclusive"
    assert resumed["resume"]["resumed_stage"] == 0
    assert "resume_stage_record_discarded" in _codes(resumed)


def test_a_mapped_proof_resumes_across_an_unchanged_include(tmp_path):
    # The elaboration hash covers the included file, so the mapless refusal
    # for sources that read other files (issue #10903) does not apply.
    include = tmp_path / "impl.vh"
    include.write_text(_RING_RTL, encoding="utf-8")
    first = _report(tmp_path, _COUNTER_RTL, '`include "impl.vh"\n', resume=True)
    assert first["status"] == "equivalent"

    resumed = run_equiv(str(tmp_path / "request.json"), resume=True)
    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1


def test_check_compares_the_flatten_separator_for_a_mapped_proof(tmp_path):
    report = _report(tmp_path, _COUNTER_RTL, _RING_RTL)
    assert report["status"] == "equivalent"
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    request = tmp_path / "request.json"
    request_doc = json.loads(request.read_text(encoding="utf-8"))

    request_doc["gate"]["flatten_separator"] = "."
    request.write_text(json.dumps(request_doc), encoding="utf-8")
    check = check_equiv_report(str(committed), str(request))
    assert check["status"] == "match"
    assert check["checks"][-1]["field"] == "provenance.input.elaboration_hash"

    request_doc["gate"]["flatten_separator"] = "/"
    request.write_text(json.dumps(request_doc), encoding="utf-8")
    check = check_equiv_report(str(committed), str(request))
    assert check["status"] == "drifted"
    assert check["checks"][-1] == {
        "field": "gate.flatten_separator",
        "expected": ".",
        "actual": "/",
        "match": False,
    }


def test_check_elaborates_a_declaring_request_as_its_proof_did(tmp_path):
    # With a declaration the proof reads the opaque-instance check's designs
    # (issue #10887), so `--check` has to reach the same elaboration hash.
    include = tmp_path / "impl.vh"
    include.write_text(_RING_RTL, encoding="utf-8")
    _report(tmp_path, _COUNTER_RTL, '`include "impl.vh"\n')
    (tmp_path / "bb.v").write_text(
        "(* blackbox *) module mac(input a); endmodule\n", encoding="utf-8"
    )
    request = tmp_path / "request.json"
    doc = json.loads(request.read_text(encoding="utf-8"))
    for side in ("gold", "gate"):
        doc[side]["blackbox_verilog"] = ["bb.v"]
    request.write_text(json.dumps(doc), encoding="utf-8")

    report = run_equiv(str(request))

    assert report["status"] == "equivalent"
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    _assert_matches(check_equiv_report(str(committed), str(request)))
    _replace_file(include, _ZERO_HOT_RING_RTL)
    check = check_equiv_report(str(committed), str(request))
    assert [entry["field"] for entry in check["checks"] if not entry["match"]] == [
        "provenance.input.elaboration_hash"
    ]


@pytest.mark.parametrize("declaring", [("gold",), ("gold", "gate")], ids=len)
def test_a_stopped_mapped_report_verifies_until_the_design_changes(tmp_path, declaring):
    _report(tmp_path, _COUNTER_RTL, _RING_RTL)
    (tmp_path / "bb.v").write_text(
        "(* blackbox *) module mac(input a); endmodule\n", encoding="utf-8"
    )
    request = tmp_path / "request.json"
    doc = json.loads(request.read_text(encoding="utf-8"))
    for side in ("gold", "gate"):
        doc[side]["blackbox_verilog"] = ["bb.v"]
    request.write_text(json.dumps(doc), encoding="utf-8")
    for side in declaring:
        source = tmp_path / f"{side}.v"
        _replace_file(
            source,
            source.read_text(encoding="utf-8").replace(
                "endmodule", "  mac u(.a(clk));\nendmodule"
            ),
        )

    # Read through an include, which only the elaboration hash covers.
    include, gold = tmp_path / "impl.vh", tmp_path / "gold.v"
    include.write_text(gold.read_text(encoding="utf-8"), encoding="utf-8")
    _replace_file(gold, '`include "impl.vh"\n')

    report = run_equiv(str(request))

    assert report["status"] == "inconclusive"
    assert set(_codes(report)) == {"opaque_cell_unprovable"}
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")
    _assert_matches(check_equiv_report(str(committed), str(request)))
    _replace_file(include, include.read_text(encoding="utf-8").replace("2'd3", "2'd2"))
    check = check_equiv_report(str(committed), str(request))
    assert [entry["field"] for entry in check["checks"] if not entry["match"]] == [
        "provenance.input.elaboration_hash"
    ]


def test_fallback_cannot_prove_a_replacement_gate(tmp_path, monkeypatch):
    launch = equiv_sequential._run_yosys_subprocess

    def replace_before_transition(script, timeout, binary):
        if Path(script).name == "equiv_seq_transition_analysis.ys":
            _replace_file(tmp_path / "gate.v", _COUNTER_RTL)
        return launch(script, timeout, binary)

    monkeypatch.setattr(
        equiv_sequential, "_run_yosys_subprocess", replace_before_transition
    )
    report = _report(
        tmp_path,
        _COUNTER_RTL,
        _COUNTER_RTL.replace("state + 1", "state + 2"),
        _COUNTER_MAP.replace("state", "absent"),
    )
    assert report["status"] == "inconclusive"
    assert report["transition_check"]["status"] == "not_proven"


def test_reset_planning_spends_its_budget_before_sat(tmp_path, monkeypatch):
    now = 0.0
    plan = equiv_fsm_reset.plan_from_analysis
    launch = equiv_sequential._run_yosys_subprocess

    def expensive_plan(*args):
        nonlocal now
        now += 61.0
        return plan(*args)

    def reject_reset_sat(script, timeout, binary):
        assert Path(script).name != equiv_fsm_reset.PROOF_SCRIPT
        return launch(script, timeout, binary)

    monkeypatch.setattr(equiv_transition_budget, "_clock", lambda: now)
    monkeypatch.setattr(equiv_fsm_reset, "plan_from_analysis", expensive_plan)
    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", reject_reset_sat)
    report = _report(tmp_path, _COUNTER_RTL, _RING_RTL)

    _assert_refused(report, "fsm_reset_inconclusive")
    assert "planning the reset proof" in report["reset_check"]["reason"]
    assert report["reset_check"]["elapsed_s"] >= 61.0
    assert report["artifacts"]["reset_script_path"] is None


def _add_escaped_output(rtl: str, reset_value: int) -> str:
    return rtl.replace("output done);", r"output done, output reg \0sig );").replace(
        "endmodule",
        "  always @(posedge clk or posedge rst)\n"
        rf"    if (rst) \0sig <= 1'b{reset_value}; else \0sig <= ~\0sig ;"
        + "\nendmodule",
    )


@pytest.mark.parametrize("mapped", [False, True])
def test_escaped_output_remains_a_live_and_resumed_obligation(tmp_path, mapped):
    first = _report(
        tmp_path,
        _add_escaped_output(_COUNTER_RTL, 0),
        _add_escaped_output(_RING_RTL if mapped else _COUNTER_RTL, 1),
        _COUNTER_MAP if mapped else None,
        resume=True,
    )
    resumed = run_equiv(str(tmp_path / "request.json"), resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    for report in (first, resumed):
        assert report["status"] != "equivalent"
        assert report["artifacts"]["stage1_blacklist_path"] is None
