"""Real-Yosys tests of ``klt equiv``'s FSM encoding map (issue #10176).

The request, script and record mechanics are in
``tests/test_equiv_fsm_encoding.py``; these run the engine on a binary
counter against a hand-written one-hot ring counter -- the recoding
``synth`` produces, without a PDK -- and pin that the mapped pair proves,
that a gate leaving the mapped codes and a wrong map never do, and that a
cached stage-1 proof never skips the reset base case or survives an edited
map. A pair with a synchronous reset proves the same way (issue #10270): the
search finds the input that drives the registers, and the proof holds it
through a window of ticking clocks before claiming anything.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from klayout_tools import equiv_fsm_reset, equiv_seq_stage1, equiv_yosys
from klayout_tools._digest import sha256_file
from klayout_tools.cli import main
from klayout_tools.equiv import EquivError, check_equiv_report, run_equiv
from klayout_tools.equiv_aux import ProofInputs
from klayout_tools.equiv_fsm_encoding import load_fsm_encoding
from klayout_tools.equiv_verdict import require_equivalence
from klayout_tools.equiv_yosys import _run_yosys_subprocess
from test_equiv_fsm_encoding import (
    _COUNTER_MAP,
    _COUNTER_RTL,
    _MULTI_HOT_RING_RTL,
    _RING_RTL,
    _SWAPPED_MAP,
    _ZERO_HOT_RING_RTL,
)
from test_equiv_fsm_encoding_soundness_yosys import _COUNTER_COVERAGE, _no_reset

#: The asynchronous reset of both counters, made synchronous: the clock
#: edge alone triggers them and the reset is a term of the next-state logic.
_ASYNC = "posedge clk or posedge rst"

HAVE_YOSYS = shutil.which("yosys") is not None

pytestmark = pytest.mark.skipif(
    not HAVE_YOSYS, reason="yosys is not installed on this machine"
)


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _write_request(path: Path, payload: dict) -> str:
    return _write(path, json.dumps(payload))


def _request(tmp_path: Path, gate: str, encoding: str | None = _COUNTER_MAP) -> str:
    sources = {
        "gold": [_write(tmp_path / "gold.v", _COUNTER_RTL)],
        "gate": [_write(tmp_path / "gate.v", gate)],
    }
    request: dict = {
        side: {"sources": paths, "top": "top"} for side, paths in sources.items()
    }
    request["engine"] = "yosys-sequential"
    if encoding is not None:
        request["fsm_encoding"] = _write(tmp_path / "map.enc", encoding)
    return _write(tmp_path / "request.json", json.dumps(request))


@pytest.fixture
def gate(tmp_path):
    def _make(rtl: str, encoding: str | None = _COUNTER_MAP) -> str:
        return _request(tmp_path, rtl, encoding)

    return _make


def test_map_proves_the_recoded_pair_and_its_reset_base_case(tmp_path, gate):
    report = run_equiv(gate(_RING_RTL))

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    assert report["fsm_encoding"] == str(tmp_path / "map.enc")
    assert report["reset_check"] == {
        "status": "proven",
        "signals": ["state"],
        "resets": {"rst": "1"},
        "coverage": _COUNTER_COVERAGE,
        "reason": None,
        "elapsed_s": report["reset_check"]["elapsed_s"],
    }
    assert report["provenance"]["input"]["aux_content_hash"].startswith("sha256:")
    for key in ("reset_design_path", "reset_script_path", "reset_log_path"):
        assert os.path.isfile(report["artifacts"][key])
    script = Path(report["artifacts"]["reset_script_path"]).read_text()
    assert "-prove-x klt_encoded_0 klt_gate_0" in script
    assert "-set klt_reset_0 1'b1" in script
    assert "-enable_undef" in script and "-prove-asserts" in script


def test_only_distinct_imports_of_the_final_reset_proof_count(gate, monkeypatch):
    """Move one of the two imports to an earlier query in the captured log.
    The design still has both assertions and the other import repeats."""
    run = equiv_fsm_reset._run

    def partial_imports(ctx, directory, stem, *args, **kwargs):
        stdout, failure = run(ctx, directory, stem, *args, **kwargs)
        if stem == equiv_fsm_reset.PROOF:
            first, second = sorted(
                {
                    line
                    for line in stdout.splitlines()
                    if line.startswith("Import proof for assert:")
                }
            )
            assert stdout.count(first) > 1
            stdout = stdout.replace(second, "").replace(
                "SAT solving finished", f"{second}\nSAT solving finished", 1
            )
            assert stdout.count(second) == 1
        return stdout, failure

    monkeypatch.setattr(equiv_fsm_reset, "_run", partial_imports)
    report = run_equiv(gate(_RING_RTL))
    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    assert report["reset_check"]["coverage"] == dict(
        _COUNTER_COVERAGE, imported_asserts=1
    )


@pytest.mark.parametrize("rtl", [_ZERO_HOT_RING_RTL, _MULTI_HOT_RING_RTL])
def test_a_gate_that_leaves_the_mapped_codes_is_never_equivalent(tmp_path, gate, rtl):
    report = run_equiv(gate(rtl))

    assert report["status"] != "equivalent"
    assert report["status"] == "inconclusive"
    assert report["reset_check"] is None
    assert "equiv_transition_unsupported" in {d["code"] for d in report["diagnostics"]}
    with pytest.raises(Exception, match="did not reach a verdict"):
        require_equivalence(
            report,
            error_cls=RuntimeError,
            counterexample_prefix="x",
            no_verdict_prefix="y",
        )


def test_the_zero_hot_gate_is_a_false_proof_without_undef_modelling(tmp_path, gate):
    """The reason the map-based proof carries `-undef`: Yosys's decoder
    turns a code the map does not list into an undefined value, and a
    solver that does not model it resolves that to a valid one and then
    evaluates the gate's logic on a state it is not in. The engine's own
    stage-1 recipe with only `-undef` removed proves this wrong netlist."""

    report = run_equiv(gate(_ZERO_HOT_RING_RTL))
    assert report["status"] == "inconclusive"
    engine_script = Path(report["artifacts"]["script_path"]).read_text()
    assert engine_script.count("-undef") == 2
    trap = tmp_path / "trap.ys"
    trap.write_text(engine_script.replace(" -undef", ""), encoding="utf-8")
    naive = _run_yosys_subprocess(str(trap), 60.0, "yosys")
    assert "Equivalence successfully proven!" in naive.stdout


def test_a_wrong_map_on_a_correct_gate_is_rejected(tmp_path, gate):
    report = run_equiv(gate(_RING_RTL, _SWAPPED_MAP))

    assert report["status"] == "inconclusive"
    assert report["reset_check"] is None


def test_a_request_without_the_map_is_unchanged(tmp_path, gate):
    report = run_equiv(gate(_RING_RTL, None))

    assert report["status"] == "inconclusive"
    assert "fsm_encoding" not in report and "reset_check" not in report
    assert "reset_script_path" not in report["artifacts"]
    script = Path(report["artifacts"]["script_path"]).read_text().splitlines()
    assert "equiv_make gold gate equiv" in script
    assert "equiv_simple" in script


def test_resume_reuses_stage_one_but_still_proves_the_base_case(tmp_path, gate):
    request = gate(_RING_RTL)
    first = run_equiv(request, resume=True)
    assert first["status"] == "equivalent"
    assert first["resume"]["resumed_stage"] == 0

    resumed = run_equiv(request, resume=True)
    assert resumed["status"] == "equivalent"
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["reset_check"]["status"] == "proven"
    # The elapsed time includes a fresh elaboration and the base case.
    assert resumed["elapsed_s"] >= resumed["reset_check"]["elapsed_s"]


def test_a_mapped_proof_reports_coverage_and_per_source_hashes(tmp_path, gate):
    """Issue #11252 beside #10176: a mapped proof captures its input hashes
    before elaborating, and its coverage is read off a stage-1 log made from
    ``read_rtlil`` and ``equiv_make -encfile`` -- resumed or not."""

    request = gate(_RING_RTL)
    first = run_equiv(request, resume=True)
    resumed = run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1

    block = first["provenance"]["input"]
    assert list(block) == [
        "content_hash",
        "role",
        "source_hashes",
        "aux_content_hash",
        "aux_hashes",
        "elaboration_hash",
    ]
    assert block["source_hashes"] == {
        side: [{"path": path, "sha256": sha256_file(path)}]
        for side, path in (
            ("gold", str(tmp_path / "gold.v")),
            ("gate", str(tmp_path / "gate.v")),
        )
    }
    assert first["coverage"] == {
        "output_bits": {"count": 1, "ports": [{"name": "done", "width": 1}]},
        "equiv_cells": {"total": 3, "proven": 3, "unproven": 0},
        "registers": {"gold": 1, "gate": 1, "compared": 1, "names": ["state"]},
    }
    assert resumed["coverage"] == first["coverage"]
    assert resumed["provenance"]["input"] == block
    keys = list(first)
    assert keys.index("transition_check") + 1 == keys.index("coverage")
    assert keys[-1] == "reset_check"


def test_mapped_stage_one_commits_its_private_evidence_before_reset_proof(
    gate, monkeypatch
):
    request = gate(_RING_RTL)
    run_reset_check = equiv_seq_stage1.run_reset_check

    def check_checkpoint(context, blacklist_path):
        checkpoint = Path(context.resume["record_path"])
        record = json.loads(checkpoint.read_text())
        attempt_dir = checkpoint.parent / record["evidence_dir"]
        assert Path(context.stage1_log_path).parent == attempt_dir
        assert (
            "Equivalence successfully proven!"
            in Path(context.stage1_log_path).read_text()
        )
        snapshot = Path(context.encfile)
        assert snapshot.parent == attempt_dir
        assert snapshot.read_text() == _COUNTER_MAP
        return run_reset_check(context, blacklist_path)

    monkeypatch.setattr(equiv_seq_stage1, "run_reset_check", check_checkpoint)
    first = run_equiv(request, resume=True)
    assert first["status"] == "equivalent"
    resumed = run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["reset_check"]["status"] == "proven"
    assert first["artifacts"]["attempt_dir"] != resumed["artifacts"]["attempt_dir"]


def test_an_edited_map_invalidates_the_cached_stage_one_proof(tmp_path, gate):
    request = gate(_RING_RTL)
    run_equiv(request, resume=True)

    (tmp_path / "map.enc").write_text(_COUNTER_MAP + "# edited\n", encoding="utf-8")
    resumed = run_equiv(request, resume=True)
    assert resumed["resume"]["resumed_stage"] == 0
    assert [d["code"] for d in resumed["diagnostics"]] == [
        "resume_stage_record_discarded"
    ]
    assert "fingerprint mismatch" in resumed["diagnostics"][0]["message"]


def test_cheap_check_compares_the_map_digest(tmp_path, gate):
    request = gate(_RING_RTL)
    report = run_equiv(request)
    report_path = _write_request(tmp_path / "report.json", report)
    matched = check_equiv_report(report_path, request)
    assert matched["status"] == "match"

    (tmp_path / "map.enc").write_text(_SWAPPED_MAP, encoding="utf-8")
    drifted = check_equiv_report(report_path, request)
    assert drifted["status"] == "drifted"
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == [
        "provenance.input.aux_content_hash"
    ]


def test_mapped_check_in_a_bracketed_scratch_directory(
    tmp_path, gate, monkeypatch, capsys
):
    request = gate(_RING_RTL)
    report = run_equiv(request)
    report_path = _write_request(tmp_path / "report.json", report)
    scratch = tmp_path / "worker[1]"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    assert main(["equiv", request, "--check", report_path, "--format", "json"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["status"] == "match"
    digest = report["provenance"]["input"]["elaboration_hash"]
    assert checked["checks"][-1] == {
        "field": "provenance.input.elaboration_hash",
        "expected": digest,
        "actual": digest,
        "match": True,
    }


def test_cheap_check_refuses_an_unsafe_path_before_elaboration(
    tmp_path, gate, monkeypatch
):
    request = gate(_RING_RTL)
    report = run_equiv(request)
    report_path = _write_request(tmp_path / "report.json", report)
    assert check_equiv_report(report_path, request)["status"] == "match"

    # The renamed file has the same content, so the earlier checks match.
    unsafe = (tmp_path / "gate.v").rename(tmp_path / 'gate".v')
    doc = json.loads(Path(request).read_text())
    doc["gate"]["sources"] = [str(unsafe)]
    _write_request(Path(request), doc)
    launched = []
    monkeypatch.setattr(
        equiv_yosys, "run_in_group", lambda *args, **kwargs: launched.append(args)
    )

    with pytest.raises(EquivError, match="request.gate.sources entry") as refused:
        check_equiv_report(report_path, request)

    assert str(unsafe) in str(refused.value)
    assert launched == []


def _check_alone(tmp_path: Path):
    """Run the reset base case by itself on the pair in ``tmp_path``, with
    the map it holds: the independent control behind a whole run's verdict."""

    def side(name: str) -> dict:
        return {"sources": [str(tmp_path / name)], "top": "top", "liberty": None}

    gold, gate_side = side("gold.v"), side("gate.v")
    encoding = load_fsm_encoding(str(tmp_path / "map.enc"))
    output_dir = str(tmp_path / ".klt" / "equiv")
    return equiv_fsm_reset.run_reset_check(
        equiv_seq_stage1._SequentialReportContext(
            engine="yosys-sequential",
            engine_version=None,
            yosys_binary="yosys",
            sim_backend="iverilog",
            gold=gold,
            gate=gate_side,
            inputs=ProofInputs.capture(gold, gate_side, encoding),
            port_map=None,
            timeout_s=60.0,
            induction_depth=4,
            stage1_script_path=str(tmp_path / "s1.ys"),
            stage1_log_path=str(tmp_path / "s1.log"),
            netlist_path=str(tmp_path / "n.v"),
            resume=None,
            pdk_liberty=None,
            fsm_encoding=encoding,
            encfile=encoding.stage(output_dir),
            output_dir=output_dir,
        )
    )


def test_reset_check_alone_catches_a_mismatched_reset_code(tmp_path, gate):
    """Stage 1 catches a gate that resets to another code already, since
    Yosys models an asynchronous reset combinationally; the base case is
    the independent control that names the defect as what it is."""

    request = gate(_RING_RTL.replace("4'b0001", "4'b0010"))
    report = run_equiv(request)
    assert report["status"] == "inconclusive"

    outcome = _check_alone(tmp_path)
    assert outcome.status == "failed"
    assert outcome.diagnostic["code"] == "fsm_reset_mismatch"


def _synchronous(rtl: str) -> str:
    """``rtl`` with its asynchronous reset made synchronous."""

    return rtl.replace(_ASYNC, "posedge clk")


@pytest.mark.parametrize("directory", ["plain", "run dir; #1"])
def test_a_synchronous_reset_establishes_the_start(tmp_path, directory):
    """A synchronous reset is folded into the next-state logic, where no
    analysis names it: the search finds the input that drives the registers
    from every initial state, and the proof holds it, with every clock
    ticking, through one edge before it claims anything (issue #10270)."""

    proof_dir = tmp_path / directory
    proof_dir.mkdir()
    request = _request(proof_dir, _synchronous(_RING_RTL))
    (proof_dir / "gold.v").write_text(_synchronous(_COUNTER_RTL), encoding="utf-8")
    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["diagnostics"] == []
    assert report["reset_check"] == {
        "status": "proven",
        "signals": ["state"],
        "resets": {"rst": "1"},
        "coverage": _COUNTER_COVERAGE,
        "reason": None,
        "elapsed_s": report["reset_check"]["elapsed_s"],
    }
    proof = Path(report["artifacts"]["reset_script_path"]).read_text()
    window = (
        "-set-at 1 klt_clock_0 1'b0 -set-at 1 klt_reset_0 1'b1"
        " -set-at 2 klt_clock_0 1'b1 -set-at 2 klt_reset_0 1'b1"
    )
    assert proof.count(window) == 3
    assert (
        "-set-def-at 2 klt_states" in proof
        and "-set-any-undef-at 2 klt_states" in proof
    )
    assert "-prove-skip 1 -prove-asserts" in proof
    # The search asked for a start left undefined, at one edge first.
    search = (
        Path(report["artifacts"]["reset_script_path"])
        .with_name("equiv_seq_reset_search.ys")
        .read_text()
    )
    assert (
        "-set klt_reset_0 1'b1 -set-at 1 klt_clock_0 1'b0 -set-at 2 klt_clock_0 1'b1"
        " -set-any-undef-at 2 klt_states" in search
    )


def test_a_synchronous_reset_to_an_unmapped_code_is_a_mismatch(tmp_path):
    """The gate resets to `4'b0000`, which the map does not list: the start
    compares a defined gold register with an undefined decode."""

    request = _request(tmp_path, _synchronous(_RING_RTL).replace("4'b0001", "4'b0000"))
    (tmp_path / "gold.v").write_text(_synchronous(_COUNTER_RTL), encoding="utf-8")
    report = run_equiv(request)
    assert report["status"] != "equivalent"

    outcome = _check_alone(tmp_path)
    assert outcome.status == "failed"
    assert outcome.diagnostic["code"] == "fsm_reset_mismatch"


def test_a_resumed_run_proves_a_synchronous_start_again(tmp_path):
    request = _request(tmp_path, _synchronous(_RING_RTL))
    (tmp_path / "gold.v").write_text(_synchronous(_COUNTER_RTL), encoding="utf-8")

    first = run_equiv(request, resume=True)
    resumed = run_equiv(request, resume=True)

    for report in (first, resumed):
        assert report["status"] == "equivalent"
        assert report["reset_check"]["status"] == "proven"
    assert first["resume"]["resumed_stage"] == 0
    assert resumed["resume"]["resumed_stage"] == 1


def test_text_output_names_the_map_and_the_base_case(tmp_path, capsys, gate):
    assert main(["equiv", gate(_RING_RTL)]) == 0

    out = capsys.readouterr().out
    assert f"fsm_encoding: {tmp_path / 'map.enc'}\n" in out
    assert "reset_check: proven  signals=['state']  resets={'rst': '1'}\n" in out
    assert (
        f"reset script: {tmp_path / '.klt' / 'equiv' / 'equiv_seq_reset.ys'}\n" in out
    )
    assert "reason:" not in out


def test_text_output_explains_an_unestablished_base_case(tmp_path, capsys):
    """No reset at all, asynchronous or synchronous, and no initial value:
    nothing drives the registers from the unknown power-up state."""

    request = _request(tmp_path, _no_reset(_RING_RTL))
    (tmp_path / "gold.v").write_text(_no_reset(_COUNTER_RTL), encoding="utf-8")

    assert main(["equiv", request]) == 4

    out = capsys.readouterr().out
    assert "reset_check: inconclusive  signals=[]\n" in out
    assert "  reason: no corresponding start can be established" in out
    assert "no primary input held active" in out
