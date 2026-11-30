"""The register-transition correspondence proof of the ``"yosys-sequential"``
engine (issue #8185).

Stage 1 pairs wires by name, so a mapping that renumbers instances leaves the
registers unpaired and an equivalent pair stops at ``"inconclusive"``. The
transition stage maps registers through stable RTL aliases of their Q nets,
removes the flip-flops and proves every output bit and flip-flop input bit
equal for every shared state and input. These tests pin the soundness edges
the issue names with real Yosys -- a found model is never a mismatch verdict,
a register-input fault is reported even when present outputs agree, a
re-encoded state machine stays unestablished -- and the driver's fallbacks
with a fake one. The fake also kills stage 1 (issue #8204): a stage-1
process timeout still gets the transition proof on its own full budget, and
only a proof is a verdict.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv, equiv_sequential
from klayout_tools._report_verify import strip_keys
from klayout_tools.equiv import run_equiv
from klayout_tools.equiv_transition import (
    ANALYSIS_JSON,
    ANALYSIS_SCRIPT,
    PROOF_SCRIPT,
    TransitionOutcome,
    _classify,
    run_transition_check,
)

HAVE_YOSYS = shutil.which("yosys") is not None

# Stage 1 cannot decide this pair: `n1` is a same-named wire carrying opposite
# polarity on the two sides, so its cut point poisons `state`'s proof, the
# refinement loop blacklists `state` along with `n1`, and `y` (a port, never
# blacklisted) then depends on an unpaired register. The register itself is
# identifiable on both sides through the public alias `state`.
_RENAMED_POISON_GOLD = """\
module top(input clk, input rst, input a, input b, input c, output reg y);
  (* keep *) wire n1;
  assign n1 = a & b;
  (* keep *) wire state;
  reg state_r;
  assign state = state_r;
  always @(posedge clk or posedge rst) if (rst) state_r <= 1'b0;
    else state_r <= n1 ^ c;
  always @(posedge clk or posedge rst) if (rst) y <= 1'b0;
    else y <= state_r | c;
endmodule
"""

_RENAMED_POISON_GATE = _RENAMED_POISON_GOLD.replace(
    "assign n1 = a & b;", "assign n1 = ~(a & b);"
).replace("state_r <= n1 ^ c;", "state_r <= (~n1) ^ c;")

# Present outputs agree; one register's next value differs (`&` vs `|`).
_NEXT_STATE_GOLD = """\
module top(input clk, input rst, input a, input b, output y);
  (* keep *) wire state;
  reg state_r;
  assign state = state_r;
  always @(posedge clk or posedge rst) if (rst) state_r <= 1'b0;
    else state_r <= a & b;
  assign y = state_r;
endmodule
"""

_NEXT_STATE_GATE = _NEXT_STATE_GOLD.replace("a & b", "a | b")
_OUTPUT_FAULT_GATE = _NEXT_STATE_GOLD.replace(
    "assign y = state_r;", "assign y = ~state_r;"
)

# A legitimately re-encoded state machine: a binary vs a one-hot counter.
_REENCODED_GOLD = """\
module top(input clk, input rst, output done);
  reg [1:0] state;
  always @(posedge clk or posedge rst) if (rst) state <= 2'd0;
    else state <= state + 1;
  assign done = (state == 2'd3);
endmodule
"""

_REENCODED_GATE = """\
module top(input clk, input rst, output done);
  reg [3:0] state;
  always @(posedge clk or posedge rst) if (rst) state <= 4'b0001;
    else state <= {state[2:0], state[3]};
  assign done = state[3];
endmodule
"""

_DFF_GOLD = """\
module top(input clk, input rst, input d, output reg q);
  always @(posedge clk or posedge rst) if (rst) q <= 1'b0; else q <= d;
endmodule
"""

_SYNC_RESET_GATE = """\
module top(input clk, input rst, input d, output reg q);
  always @(posedge clk) if (rst) q <= 1'b0; else q <= d;
endmodule
"""

_DUP_REGISTER_GATE = """\
module top(input clk, input rst, input d, output reg q);
  reg q_pipe;
  always @(posedge clk or posedge rst) if (rst) q_pipe <= 1'b0; else q_pipe <= d;
  always @(posedge clk or posedge rst) if (rst) q <= 1'b0; else q <= q_pipe;
endmodule
"""


def _request(tmp_path: Path, gold: str, gate: str) -> str:
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request = {
        "engine": "yosys-sequential",
        "gold": {"sources": ["gold.v"], "top": "top"},
        "gate": {"sources": ["gate.v"], "top": "top"},
    }
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _codes(report: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in report["diagnostics"]]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_transition_proof_decides_a_pair_stage_one_cannot(tmp_path):
    request = _request(tmp_path, _RENAMED_POISON_GOLD, _RENAMED_POISON_GATE)

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["counterexample"] is None
    assert "equiv_cutpoint_refinement" in _codes(report)
    proven = report["diagnostics"][-1]
    assert proven["code"] == "equiv_transition_proven"
    assert proven["severity"] == "info"
    assert (
        "2 register pair(s) mapped one-to-one by stable RTL names" in proven["message"]
    )
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["registers"] == {"gold": 2, "gate": 2, "mapped": 2}
    assert check["register_types"] == {"$_DFF_PP0_": 2}
    assert check["compared"] == {"output_bits": 1, "register_input_bits": 6}
    assert check["violations"] == []
    assert check["reason"] is None
    assert [pair["names"] for pair in check["mapping"]] == [
        ["state[0]", "state_r[0]"],
        ["y[0]"],
    ]
    assert report["artifacts"]["stage2_script_path"] is None
    for key in (
        "transition_miter_path",
        "transition_script_path",
        "transition_log_path",
    ):
        assert os.path.isfile(report["artifacts"][key])
    miter = json.loads(Path(report["artifacts"]["transition_miter_path"]).read_text())
    module = miter["modules"]["equiv_transition"]
    assert not any(c["type"].startswith("$_DFF") for c in module["cells"].values())
    assert sorted(module["ports"]) == [
        "in_a",
        "in_b",
        "in_c",
        "in_clk",
        "in_rst",
        "state_0",
        "state_1",
    ]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_resume_reproves_the_same_public_verdict(tmp_path):
    request = _request(tmp_path, _RENAMED_POISON_GOLD, _RENAMED_POISON_GATE)

    control = run_equiv(request)
    record = json.loads(
        (tmp_path / ".klt" / "equiv" / "stage1.commit.json").read_text()
    )
    resumed = run_equiv(request, resume=True)

    assert record["classification"] == "unproven_cells"
    assert resumed["resume"]["resumed_stage"] == 1
    # Wall-clock bookkeeping is dropped by key name at every depth, the way
    # the `--rerun` diff drops it: the transition stage's own `elapsed_s`
    # (#8204) differs between the two re-proofs like the envelope's does.
    run_scoped = equiv.RERUN_BOOKKEEPING_KEYS
    assert strip_keys(resumed, run_scoped) == strip_keys(control, run_scoped)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_register_input_fault_is_named_while_present_outputs_agree(tmp_path):
    request = _request(tmp_path, _NEXT_STATE_GOLD, _NEXT_STATE_GATE)

    report = run_equiv(request)

    assert report["status"] != "equivalent"
    check = report["transition_check"]
    assert check["status"] == "not_proven"
    assert check["registers"] == {"gold": 1, "gate": 1, "mapped": 1}
    assert check["violations"] == ["reg.state[0].D"]
    assert "reg.state[0].D" in check["reason"]
    not_proven = report["diagnostics"][1]
    assert not_proven["code"] == "equiv_transition_not_proven"
    assert "not a mismatch verdict by itself" in not_proven["message"]
    # A found model is not a mismatch: the bounded search still ran.
    assert report["artifacts"]["stage2_script_path"] is not None
    assert report["artifacts"]["stage2_log_path"] is not None


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_output_fault_is_reported_and_stays_a_counterexample(tmp_path):
    request = _request(tmp_path, _NEXT_STATE_GOLD, _OUTPUT_FAULT_GATE)

    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert report["transition_check"]["violations"] == ["out.y[0]"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
def test_reencoded_state_machine_stays_unestablished(tmp_path):
    request = _request(tmp_path, _REENCODED_GOLD, _REENCODED_GATE)

    report = run_equiv(request)

    assert report["status"] == "inconclusive"
    check = report["transition_check"]
    assert check["status"] == "unsupported"
    assert check["reason"].startswith(
        "incomplete register map: 2 of 2 gold and 4 gate registers are paired"
    )
    assert check["mapping"] is None
    assert "equiv_transition_unsupported" in _codes(report)


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize(
    ("gate", "fragment"),
    [
        (_SYNC_RESET_GATE, "register q[0] is $_DFF_PP0_ in gold but $_DFF_P_ in gate"),
        (_DUP_REGISTER_GATE, "incomplete register map: 1 of 1 gold and 2 gate"),
    ],
)
def test_unmappable_registers_fall_back_to_a_counterexample(tmp_path, gate, fragment):
    request = _request(tmp_path, _DFF_GOLD, gate)

    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert fragment in report["transition_check"]["reason"]


# --------------------------------------------------------------------------- #
# The driver, with a fake Yosys: every failure is a fallback, never a raise
# --------------------------------------------------------------------------- #

_DESIGN = {
    "modules": {
        _side: {
            "ports": {
                "clk": {"direction": "input", "bits": [clock]},
                "d": {"direction": "input", "bits": [d]},
                "q": {"direction": "output", "bits": [q]},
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
                for name, bit in (("clk", clock), ("d", d), ("q", q), ("state", q))
            },
        }
        for _side, (q, d, clock) in (("gold", (10, 11, 2)), ("gate", (70, 71, 62)))
    }
}

#: The sequential engine's own stage scripts, by file name: the stage-1
#: script a ``kill_stage1`` fake answers with a timeout, and the stage-2
#: script that must never be requested once stage 1 timed out.
STAGE1_SCRIPT = "equiv_seq_stage1.ys"
STAGE2_SCRIPT = "equiv_seq_stage2.ys"

_FAIL_TABLE = """\
SAT proof finished - model found: FAIL!

  Signal Name                    Dec       Hex          Bin
  ----------------------------   --------- ------------ ----------
  \\klt_cmp.out.q[0]              1         1            1
  \\klt_cmp.reg.q[0].D        0         0            0

End of script.
"""


class _FakeYosys:
    """Answers the analysis script by writing the canned design export and
    the proof script with a canned stdout -- or kills either on request.
    ``kill_stage1`` (issue #8204) also answers the sequential engine's own
    stage-1 script, as a process timeout; any other stage script is a test
    failure, since stage 2 must never follow a stage-1 timeout."""

    def __init__(
        self,
        proof_stdout: str,
        *,
        kill: str | None = None,
        write_design: bool = True,
        fail_analysis: bool = False,
        kill_stage1: bool = False,
    ) -> None:
        self.proof_stdout = proof_stdout
        self.kill = kill
        self.write_design = write_design
        self.fail_analysis = fail_analysis
        self.kill_stage1 = kill_stage1
        self.scripts: list[str] = []
        self.budgets: dict[str, float] = {}

    def __call__(self, script_path: str, timeout_s: float, binary: str = "yosys"):
        name = Path(script_path).name
        self.scripts.append(name)
        self.budgets[name] = timeout_s
        if name == STAGE1_SCRIPT:
            assert self.kill_stage1, "this fake answers stage 1 only by killing it"
            return equiv._YosysRunResult(True, None, "", "", 0.5)
        if name == ANALYSIS_SCRIPT:
            if self.kill == "analysis":
                return equiv._YosysRunResult(True, None, "", "", 0.5)
            if self.fail_analysis:
                return equiv._YosysRunResult(False, 1, "", "ERROR: boom\n", 0.5)
            if self.write_design:
                self._write_design(script_path)
            return equiv._YosysRunResult(False, 0, "", "", 0.5)
        assert name == PROOF_SCRIPT, f"stage 2 must never run here: {name}"
        if self.kill == "proof":
            return equiv._YosysRunResult(True, None, "", "", 0.5)
        return equiv._YosysRunResult(False, 0, self.proof_stdout, "", 0.5)

    def _write_design(self, script_path: str) -> None:
        with open(script_path, encoding="utf-8") as handle:
            line = next(ln for ln in handle if ln.startswith("write_json "))
        Path(line.split(maxsplit=1)[1].strip()).write_text(
            json.dumps(_DESIGN), encoding="utf-8"
        )


def _side(source: str) -> dict:
    return {
        "top": "top",
        "sources": [source],
        "liberty": None,
        "parameters": {},
        "defines": {},
    }


def _run(tmp_path: Path, fake: _FakeYosys) -> TransitionOutcome:
    outcome = run_transition_check(
        gold=_side("gold.v"),
        gate=_side("gate.v"),
        port_map={},
        output_dir=str(tmp_path),
        timeout_s=60.0,
        yosys_binary="yosys",
        run_yosys=fake,
    )
    # The block carries the outcome's own elapsed time (issue #8204), so a
    # caller can split a run's total between its stages.
    assert outcome.block["elapsed_s"] == outcome.elapsed_s
    return outcome


def test_driver_reports_a_proven_outcome(tmp_path):
    outcome = _run(
        tmp_path, _FakeYosys("SAT proof finished - no model found: SUCCESS!\n")
    )
    block = outcome.block

    assert block["status"] == "proven"
    assert block["elapsed_s"] == 1.0
    assert block["registers"] == {"gold": 1, "gate": 1, "mapped": 1}
    assert block["compared"] == {"output_bits": 1, "register_input_bits": 2}
    assert block["mapping"] == [{"names": ["q[0]", "state[0]"], "type": "$_DFF_P_"}]
    assert (tmp_path / ANALYSIS_JSON).is_file()


def test_driver_turns_a_found_model_into_not_proven(tmp_path):
    outcome = _run(tmp_path, _FakeYosys(_FAIL_TABLE))
    block = outcome.block

    assert block["status"] == "not_proven"
    assert block["elapsed_s"] == 1.0
    assert block["violations"] == ["reg.q[0].D"]
    assert "reg.q[0].D" in block["reason"]
    assert block["mapping"] is not None


@pytest.mark.parametrize(
    ("fake", "status", "fragment", "elapsed_s"),
    [
        (
            _FakeYosys("", kill="analysis"),
            "inconclusive",
            "analysis did not complete within 60.0s",
            0.5,
        ),
        (_FakeYosys("", fail_analysis=True), "unsupported", "ERROR: boom", 0.5),
        (
            _FakeYosys("", write_design=False),
            "inconclusive",
            "no readable design JSON",
            0.5,
        ),
        (
            _FakeYosys("SAT proof finished - model found: FAIL!\n", kill="proof"),
            "inconclusive",
            "proof did not complete within",
            1.0,
        ),
        (
            _FakeYosys("Interrupted SAT solver: TIMEOUT!\n"),
            "inconclusive",
            "SAT solver hit its own --timeout",
            1.0,
        ),
        (
            _FakeYosys("gibberish\n"),
            "inconclusive",
            "could not determine a SAT proof verdict",
            1.0,
        ),
    ],
)
def test_driver_falls_back_from_every_failure(
    tmp_path, fake, status, fragment, elapsed_s
):
    block = _run(tmp_path, fake).block

    assert block["status"] == status
    assert block["elapsed_s"] == elapsed_s
    assert fragment in block["reason"]
    assert block["violations"] is None


def test_classify_reads_the_violated_bits_off_the_model_table():
    class _C:
        def __init__(self, label: str) -> None:
            self.label, self.wire = label, "klt_cmp." + label

    status, violations, reason = _classify(
        _FAIL_TABLE, [_C("out.q[0]"), _C("reg.q[0].D")]
    )

    assert status == "not_proven"
    assert violations == ["reg.q[0].D"]
    assert reason.endswith("reg.q[0].D")


# --------------------------------------------------------------------------- #
# Issue #8204: the transition proof after a stage-1 process timeout, end to
# end through `run_equiv` with the fake as both stages' `run_yosys` callable
# --------------------------------------------------------------------------- #

_STAGE1_TIMEOUT_MESSAGE = (
    "yosys (stage 1: equiv_make/equiv_induct) did not complete within 60.0s "
    "(process killed) -- stage 1 supplies no evidence of equivalence"
)


@pytest.fixture
def mocked_yosys(monkeypatch):
    """Resolve the bare ``yosys`` name without consulting ``PATH`` and answer
    its ``-V`` version probe from canned data, so a run whose ``run_yosys``
    callable is a :class:`_FakeYosys` spawns nothing at all."""

    real_which = shutil.which
    real_run = equiv.subprocess.run

    def fake_which(cmd, *args, **kwargs):
        return cmd if cmd == "yosys" else real_which(cmd, *args, **kwargs)

    def fake_run(cmd, *args, **kwargs):
        if cmd == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)
    monkeypatch.setattr(equiv.subprocess, "run", fake_run)


def _after_stage1_timeout(tmp_path: Path, monkeypatch, fake: _FakeYosys) -> dict:
    """``run_equiv`` with stage 1 killed and the transition stage answered by
    ``fake``: the stage's own ``timeout_s`` is the default 60 s."""

    monkeypatch.setattr(equiv_sequential, "_run_yosys_subprocess", fake)
    report = run_equiv(_request(tmp_path, _DFF_GOLD, _DFF_GOLD))

    # Every stage got the one-stage budget in full: the transition stage's
    # budget is independent of what stage 1 spent, and shares it between
    # its own two runs. Stage 2 was never asked for.
    assert fake.budgets[STAGE1_SCRIPT] == 60.0
    assert STAGE2_SCRIPT not in fake.scripts
    assert not (tmp_path / ".klt" / "equiv" / STAGE2_SCRIPT).exists()
    assert report["artifacts"]["stage2_script_path"] is None
    assert report["artifacts"]["stage2_log_path"] is None
    # The timed-out attempt is still only a partial marker, never a commit.
    record = json.loads(
        (tmp_path / ".klt" / "equiv" / "stage1.commit.json").read_text()
    )
    assert record["partial"] is True
    assert record["reason"] == "process_timeout"
    assert report["diagnostics"][0] == {
        "severity": "error",
        "code": "process_timeout",
        "message": _STAGE1_TIMEOUT_MESSAGE,
    }
    return report


def test_stage1_timeout_then_a_proven_transition_is_equivalent(
    tmp_path, monkeypatch, mocked_yosys
):
    fake = _FakeYosys(
        "SAT proof finished - no model found: SUCCESS!\n", kill_stage1=True
    )

    report = _after_stage1_timeout(tmp_path, monkeypatch, fake)

    assert report["status"] == "equivalent"
    assert report["counterexample"] is None
    assert _codes(report) == ["process_timeout", "equiv_transition_proven"]
    check = report["transition_check"]
    assert check["status"] == "proven"
    assert check["elapsed_s"] == 1.0
    # Stage 1's 0.5 s plus the proof's 1.0 s: the stage split is readable.
    assert report["elapsed_s"] == 1.5
    assert fake.scripts == [STAGE1_SCRIPT, ANALYSIS_SCRIPT, PROOF_SCRIPT]
    assert fake.budgets[ANALYSIS_SCRIPT] == 60.0
    assert fake.budgets[PROOF_SCRIPT] == 59.5
    for key in (
        "transition_miter_path",
        "transition_script_path",
        "transition_log_path",
    ):
        assert os.path.isfile(report["artifacts"][key])


@pytest.mark.parametrize(
    ("fake", "status", "severity", "violations", "elapsed_s", "total_s"),
    [
        (
            _FakeYosys(_FAIL_TABLE, kill_stage1=True),
            "not_proven",
            "info",
            ["reg.q[0].D"],
            1.0,
            1.5,
        ),
        (
            _FakeYosys("", kill_stage1=True, fail_analysis=True),
            "unsupported",
            "info",
            None,
            0.5,
            1.0,
        ),
        (
            _FakeYosys("", kill_stage1=True, kill="analysis"),
            "inconclusive",
            "warning",
            None,
            0.5,
            1.0,
        ),
        (
            _FakeYosys("", kill_stage1=True, kill="proof"),
            "inconclusive",
            "warning",
            None,
            1.0,
            1.5,
        ),
    ],
)
def test_stage1_timeout_without_a_proof_stays_inconclusive(
    tmp_path,
    monkeypatch,
    mocked_yosys,
    fake,
    status,
    severity,
    violations,
    elapsed_s,
    total_s,
):
    """A timed-out stage supplies no evidence, so only a proof is a verdict:
    every other transition outcome leaves the run ``"inconclusive"`` -- never
    ``"counterexample"`` either, since stage 2 did not run -- with the
    timeout kept first and the transition diagnostic appended after it."""

    report = _after_stage1_timeout(tmp_path, monkeypatch, fake)

    assert report["status"] == "inconclusive"
    assert report["counterexample"] is None
    assert _codes(report) == ["process_timeout", f"equiv_transition_{status}"]
    assert report["diagnostics"][1]["severity"] == severity
    check = report["transition_check"]
    assert check["status"] == status
    assert check["elapsed_s"] == elapsed_s
    assert check["violations"] == violations
    assert report["elapsed_s"] == total_s
