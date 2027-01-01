"""Real-Yosys tests that ``reset_check.coverage`` counts the reset check's own
comparisons and not the assertions in the design's source (issue #12453)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_fsm_reset
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_fsm_coverage import imported_conditions
from test_equiv_fsm_encoding import _COUNTER_MAP, _COUNTER_RTL, _RING_RTL
from test_equiv_fsm_encoding_soundness_yosys import _COUNTER_COVERAGE

pytestmark = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)

_ASSERT = "always @(posedge clk) if (!rst) assert (done == done);"
_LABELLED = _ASSERT.replace("assert", "chk: assert")


@pytest.fixture
def proof_log(monkeypatch):
    """The final proof's log, which ``edit`` may rewrite before it is read."""
    run, seen = equiv_fsm_reset._run, {"edit": lambda text: text}

    def _run(ctx, directory, stem, *args, **kwargs):
        stdout, failure = run(ctx, directory, stem, *args, **kwargs)
        if stem == equiv_fsm_reset.PROOF:
            stdout = seen["log"] = seen["edit"](stdout)
        return stdout, failure

    monkeypatch.setattr(equiv_fsm_reset, "_run", _run)
    return seen


def _report(directory: Path, gold: str, gate: str) -> dict:
    """The counter against the ring, each with its source assertion."""
    request: dict = {"engine": "yosys-sequential", "fsm_encoding": "map.enc"}
    for side, rtl, line in (("gold", _COUNTER_RTL, gold), ("gate", _RING_RTL, gate)):
        text = rtl.replace("endmodule", f"  {line}\nendmodule")
        (directory / f"{side}.sv").write_text(text, encoding="utf-8")
        request[side] = {"sources": [f"{side}.sv"], "top": "top"}
    (directory / "map.enc").write_text(_COUNTER_MAP, encoding="utf-8")
    path = directory / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return run_equiv(str(path))


def _imported(log: str) -> int:
    """Everything the final pass imported, source assertions included."""
    conditions = imported_conditions(log.split("Executing SAT pass")[-1])
    assert conditions is not None
    return len(conditions)


@pytest.mark.parametrize(
    ("gold", "gate", "imported"),
    [(_ASSERT, "", 3), (_ASSERT, _ASSERT, 4), (_LABELLED, "", 3)],
)
def test_source_assertions_are_not_counted(tmp_path, proof_log, gold, gate, imported):
    report = _report(tmp_path, gold, gate)
    assert report["status"] == "equivalent", report["diagnostics"]
    assert _imported(proof_log["log"]) == imported
    assert report["reset_check"]["coverage"] == _COUNTER_COVERAGE


def test_a_label_on_both_sides_adds_only_the_pair_it_makes(tmp_path, proof_log):
    """Yosys merges the two ``chk`` cells and compares their inputs as well as
    the enable wire ``chk_EN``, which is a third pair."""
    report = _report(tmp_path, _LABELLED, _LABELLED)
    assert report["status"] == "equivalent", report["diagnostics"]
    assert _imported(proof_log["log"]) > 3
    assert report["reset_check"]["coverage"] == {
        "paired_signals": 5,
        "non_input_pairs": 3,
        "asserted": 3,
        "imported_asserts": 3,
    }


def test_a_source_assertion_does_not_hide_a_missing_import(tmp_path, proof_log):
    def drop_one_comparison(text: str) -> str:
        lines = text.splitlines()
        # Only the check's own comparisons are asserted unconditionally.
        dropped = next(
            line
            for line in lines
            if line.startswith("Import proof for assert:") and line.endswith("1'1.")
        )
        return "\n".join(line for line in lines if line != dropped)

    proof_log["edit"] = drop_one_comparison
    report = _report(tmp_path, _ASSERT, "")
    assert _imported(proof_log["log"]) == 2
    assert report["reset_check"]["coverage"] == dict(
        _COUNTER_COVERAGE, imported_asserts=1
    )
