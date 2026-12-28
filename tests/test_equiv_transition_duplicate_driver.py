"""The duplicate-register proof as the register-transition check's driver
runs it (issue #11227), with the fake Yosys of
``tests/test_equiv_transition.py``: which scripts run in which order, what
a round does with a found model, how the proof's budget follows the
duplicate proof's, and that every failure is a fallback, never a verdict.
The canned designs and the helpers come from
``tests/test_equiv_transition_duplicate.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import (
    equiv,
    equiv_transition,
    equiv_transition_budget,
    equiv_transition_duplicate,
)
from klayout_tools.equiv_transition import (
    ANALYSIS_SCRIPT,
    PROOF_SCRIPT,
    STORED_SCRIPT,
    run_transition_check,
)
from klayout_tools.equiv_transition_duplicate import DUPLICATE_STEM
from test_equiv_transition import _DESIGN, _run_outcome, _side
from test_equiv_transition import _FakeYosys as _ScriptedYosys
from test_equiv_transition_duplicate import (
    _ambiguous,
    _pipeline_design,
    _two_on_each_side,
)

pytestmark = pytest.mark.usefixtures("frozen_transition_clock")

_PROVEN = "SAT proof finished - no model found: SUCCESS!\n"
_DUP = {
    side: f"equiv_seq_transition_duplicate_{side}_1.ys" for side in ("gold", "gate")
}

#: The solver's model for two registers that are not duplicates: the
#: comparison of their D inputs reads 0.
_DUP_FAIL = """\
SAT proof finished - model found: FAIL!

  Signal Name                    Dec       Hex          Bin
  ----------------------------   --------- ------------ ----------
  \\klt_cmp.dup.a[0].1.C        1         1            1
  \\klt_cmp.dup.a[0].1.D        0         0            0

End of script.
"""

#: The pipeline's first round: the second stage differs while the first is
#: still two state bits, whose own comparison reads 1 in this model.
_PIPELINE_FAIL = """\
SAT proof finished - model found: FAIL!

  Signal Name                    Dec       Hex          Bin
  ----------------------------   --------- ------------ ----------
  \\klt_cmp.dup.a1[0].1.C       1         1            1
  \\klt_cmp.dup.a1[0].1.D       1         1            1
  \\klt_cmp.dup.a2[0].1.C       1         1            1
  \\klt_cmp.dup.a2[0].1.D       0         0            0

End of script.
"""


class _FakeYosys(_ScriptedYosys):
    """The transition fake, answering the stored-register analysis with the
    same design and a run's duplicate-proof scripts from ``duplicates`` in
    order -- failing or killing those when asked."""

    def __init__(
        self, proof_stdout: str, *, duplicates=(), fail_duplicate=False, **kwargs
    ) -> None:
        super().__init__(proof_stdout, **kwargs)
        self.answers = list(duplicates)
        self.fail_duplicate = fail_duplicate

    def __call__(self, script_path: str, timeout_s: float, binary: str = "yosys"):
        if Path(script_path).name == STORED_SCRIPT:
            self.scripts.append(STORED_SCRIPT)
            self.budgets[STORED_SCRIPT] = timeout_s
            self._write_design(script_path)
            return equiv._YosysRunResult(False, 0, "", "", 0.5)
        if Path(script_path).name.startswith(DUPLICATE_STEM.format(side="")):
            self.scripts.append(Path(script_path).name)
            self.budgets[Path(script_path).name] = timeout_s
            if self.kill == "duplicate":
                return equiv._YosysRunResult(True, None, "", "", 0.5)
            if self.fail_duplicate:
                return equiv._YosysRunResult(False, 1, "", "ERROR: boom\n", 0.5)
            stdout = self.answers.pop(0) if self.answers else ""
            return equiv._YosysRunResult(False, 0, stdout, "", 0.5)
        return super().__call__(script_path, timeout_s, binary)


def test_a_one_to_one_design_runs_no_duplicate_proof(tmp_path):
    fake = _FakeYosys(_PROVEN, design=_DESIGN)

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "proven"
    assert fake.scripts == [ANALYSIS_SCRIPT, PROOF_SCRIPT]
    assert outcome.block["elapsed_s"] == 1.0


def test_a_proven_duplicate_joins_the_group_and_the_pair_is_proven(tmp_path):
    fake = _FakeYosys(_PROVEN, design=_ambiguous(), duplicates=[_PROVEN])

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "proven", outcome.block["reason"]
    assert fake.scripts == [ANALYSIS_SCRIPT, STORED_SCRIPT, _DUP["gold"], PROOF_SCRIPT]
    assert outcome.block["registers"] == {"gold": 2, "gate": 1, "mapped": 1}
    assert outcome.block["mapping"][0]["gold"] == [["a[0]", "p[0]"], ["b[0]", "q[0]"]]
    assert outcome.block["elapsed_s"] == 2.0
    # Each run gets what is left after the ones before it.
    assert fake.budgets[STORED_SCRIPT] == 59.5
    assert fake.budgets[_DUP["gold"]] == 59.0
    assert fake.budgets[PROOF_SCRIPT] == 58.5
    miter = json.loads((tmp_path / "equiv_seq_transition_miter.json").read_text())
    assert miter["modules"]["equiv_transition"]["ports"]["state_0"]["bits"] == [10]
    script = (tmp_path / _DUP["gold"]).read_text()
    assert "sat -set-def-inputs -prove-asserts -show-public -timeout 59 " in script
    circuit = json.loads(
        (tmp_path / "equiv_seq_transition_duplicate_gold_1.json").read_text()
    )
    module = circuit["modules"]["equiv_transition_duplicates"]
    assert [c for c in module["cells"] if c.startswith("klt_eqx.")] == [
        "klt_eqx.dup.a[0].1.C",
        "klt_eqx.dup.a[0].1.D",
    ]


def test_a_found_model_leaves_the_map_ambiguous_and_names_the_members(tmp_path):
    fake = _FakeYosys("", design=_ambiguous(), duplicates=[_DUP_FAIL])

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "unsupported"
    assert outcome.block["reason"] == (
        "ambiguous register map: 2 gold and 1 gate registers share a stable name; "
        "gold registers a[0], b[0] are not proven duplicates (differs at D)"
    )
    assert PROOF_SCRIPT not in fake.scripts
    assert outcome.block["elapsed_s"] == 1.5


def test_a_model_naming_no_member_ends_the_round_after_one_run(tmp_path):
    fake = _FakeYosys(
        "",
        design=_ambiguous(),
        duplicates=["SAT proof finished - model found: FAIL!\n\nEnd of script.\n"],
    )

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "unsupported"
    assert fake.scripts.count(_DUP["gold"]) == 1
    assert outcome.block["reason"].endswith(
        "gold registers a[0], b[0] are not proven duplicates"
    )


def test_the_map_is_tried_again_after_a_join_so_a_later_stage_can_prove(tmp_path):
    """Round one finds the second stage differing while the first is still
    two state bits, and proves the first on its own; round two proves the
    second against the joined first."""

    fake = _FakeYosys(
        _PROVEN,
        design=_pipeline_design(),
        duplicates=[_PIPELINE_FAIL, _PROVEN, _PROVEN],
    )

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "proven", outcome.block["reason"]
    runs = [_DUP["gold"].replace("_1.", f"_{n}.") for n in (1, 2, 3)]
    assert fake.scripts == [ANALYSIS_SCRIPT, STORED_SCRIPT, *runs, PROOF_SCRIPT]
    assert outcome.block["registers"] == {"gold": 4, "gate": 2, "mapped": 2}
    assert outcome.block["elapsed_s"] == 3.0
    assert [entry["names"] for entry in outcome.block["mapping"]] == [
        ["a1[0]", "b1[0]"],
        ["a2[0]", "b2[0]"],
    ]


def test_both_sides_of_a_group_are_proven_on_their_own_circuit(tmp_path):
    fake = _FakeYosys(
        _PROVEN, design=_two_on_each_side(), duplicates=[_PROVEN, _PROVEN]
    )

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "proven", outcome.block["reason"]
    assert fake.scripts == [
        ANALYSIS_SCRIPT,
        STORED_SCRIPT,
        _DUP["gold"],
        _DUP["gate"],
        PROOF_SCRIPT,
    ]
    assert outcome.block["registers"] == {"gold": 2, "gate": 2, "mapped": 1}
    assert outcome.block["mapping"][0]["gate"] == [["a[0]", "b[0]"], ["p[0]"]]


def test_one_side_proving_does_not_rescue_the_other(tmp_path):
    """Gold's group proves, so the map is tried again; the gate's refuted
    group is asked once more with nothing changed on its side, and the
    map stays ambiguous."""

    fake = _FakeYosys(
        "", design=_two_on_each_side(), duplicates=[_PROVEN, _DUP_FAIL, _DUP_FAIL]
    )

    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "unsupported"
    assert fake.scripts == [
        ANALYSIS_SCRIPT,
        STORED_SCRIPT,
        _DUP["gold"],
        _DUP["gate"],
        _DUP["gate"].replace("_1.", "_2."),
    ]
    assert outcome.block["reason"] == (
        "ambiguous register map: 2 gold and 2 gate registers share a stable name; "
        "gate registers a[0], p[0] are not proven duplicates (differs at D)"
    )


@pytest.mark.parametrize(
    ("fake", "fragment"),
    [
        (
            _FakeYosys("", design=_ambiguous(), kill="duplicate"),
            "duplicate proof did not complete within 59.0s",
        ),
        (
            _FakeYosys(
                "",
                design=_ambiguous(),
                duplicates=["Interrupted SAT solver: TIMEOUT!\n"],
            ),
            "SAT solver hit its own --timeout",
        ),
        (
            _FakeYosys("", design=_ambiguous(), duplicates=["gibberish\n"]),
            "could not determine a SAT proof verdict",
        ),
        (
            _FakeYosys("", design=_ambiguous(), fail_duplicate=True),
            "ERROR: boom",
        ),
    ],
)
def test_a_duplicate_proof_failure_is_inconclusive_and_never_a_verdict(
    tmp_path, fake, fragment
):
    outcome = _run_outcome(tmp_path, fake)

    assert outcome.status == "inconclusive"
    assert fragment in outcome.block["reason"]
    assert PROOF_SCRIPT not in fake.scripts
    assert outcome.diagnostic["code"] == "equiv_transition_inconclusive"
    assert "not a mismatch verdict by itself" in outcome.diagnostic["message"]


@pytest.mark.parametrize(
    ("target", "phase"),
    [
        ("build_duplicate_proof", "building the duplicate-proof circuit"),
        ("_write_circuit", "writing the duplicate-proof artifacts"),
    ],
)
def test_a_duplicate_proof_phase_that_spends_the_budget_ends_the_check(
    tmp_path, monkeypatch, frozen_transition_clock, target, phase
):
    """The duplicate proof's post-processing is charged like the proof's
    own (#10996): a phase that spends the budget ends the check
    ``inconclusive`` before any solver runs."""

    real = getattr(equiv_transition_duplicate, target)

    def slow(*args, **kwargs):
        frozen_transition_clock.advance(60.0)
        return real(*args, **kwargs)

    monkeypatch.setattr(equiv_transition_duplicate, target, slow)
    fake = _FakeYosys(_PROVEN, design=_ambiguous(), duplicates=[_PROVEN])

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT, STORED_SCRIPT]
    assert outcome.status == "inconclusive"
    assert outcome.block["reason"] == (
        f"the check's 60.0s budget ran out while {phase} (61.0s spent); "
        "the proof did not start"
    )
    assert outcome.block["elapsed_s"] == 61.0


@pytest.mark.parametrize(
    ("slow_log", "delay", "phase", "elapsed"),
    [
        ("analysis", 60.0, "analysis", 60.5),
        ("stored", 60.0, "analysis", 61.0),
        ("duplicate_gold_1", 60.0, "duplicate-proof", 61.5),
        ("duplicate_gold_1", 5.0, None, 7.0),
    ],
)
def test_solver_log_writes_are_charged_before_the_next_run(
    tmp_path, monkeypatch, frozen_transition_clock, slow_log, delay, phase, elapsed
):
    real_write = equiv_transition_budget._write_yosys_log

    def slow_write(path, run):
        if Path(path).name == f"equiv_seq_transition_{slow_log}.log":
            frozen_transition_clock.advance(delay)
        real_write(path, run)

    monkeypatch.setattr(equiv_transition_budget, "_write_yosys_log", slow_write)
    fake = _FakeYosys(_PROVEN, design=_ambiguous(), duplicates=[_PROVEN])
    outcome = _run_outcome(tmp_path, fake)
    assert outcome.block["elapsed_s"] == elapsed
    if phase:
        assert PROOF_SCRIPT not in fake.scripts
        assert outcome.status == "inconclusive"
        assert f"writing the {phase} log" in outcome.block["reason"]
    else:
        assert fake.budgets[PROOF_SCRIPT] == 58.5 - delay
        assert outcome.status == "proven"


def test_writing_the_stored_script_is_charged_before_yosys_starts(
    tmp_path, monkeypatch, frozen_transition_clock
):
    real = equiv_transition._write_analysis_script

    def slow(path, **kwargs):
        if Path(path).name == STORED_SCRIPT:
            frozen_transition_clock.advance(60.0)
        real(path, **kwargs)

    monkeypatch.setattr(equiv_transition, "_write_analysis_script", slow)
    fake = _FakeYosys(_PROVEN, design=_ambiguous(), duplicates=[_PROVEN])

    outcome = _run_outcome(tmp_path, fake)

    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.status == "inconclusive"
    assert "writing the analysis script" in outcome.block["reason"]


def test_a_join_without_the_stored_registers_is_unsupported(tmp_path):
    """A common pre-elaborated design has been through ``opt -noff``, so what
    the two sides stored cannot be read back and nothing is joined."""

    fake = _FakeYosys(_PROVEN, design=_ambiguous(), duplicates=[_PROVEN])

    outcome = run_transition_check(
        gold=_side("gold.v"),
        gate=_side("gate.v"),
        port_map={},
        output_dir=str(tmp_path),
        timeout_s=60.0,
        yosys_binary="yosys",
        run_yosys=fake,
        elaborated_path=str(tmp_path / "elaborated.il"),
    )

    assert outcome.status == "unsupported"
    assert fake.scripts == [ANALYSIS_SCRIPT]
    assert outcome.block["reason"] == (
        "ambiguous register map: 2 gold and 1 gate registers share a stable name; "
        "the stored registers were not read: a pre-elaborated design no longer "
        "holds them"
    )
