"""Partial results of a stopped `klt drc --backend batch` run (issue #9786).

Runs the real runner-side `klt drc request.json` in-process through
`test_drc_batch._ExecutingRunner`, with the runner's `timeout` simulated by an
exception raised from inside the rule loop: nothing after it runs, so the job
ends exit 124 -- which the fleet harness reports as its own `timeout` state --
with no `report.json`. The live fleet-watchdog run is a separate step.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from klayout_tools import drc, drc_batch, drc_checkpoint, sim_batch
from klayout_tools.cli import main
from klayout_tools.decks import get_deck
from test_drc_batch import _argv, _run
from test_drc_batch import fake as fake
from test_drc_batch import repo as repo

DECK_ORDER = [rule.id for rule in get_deck("sky130")]
#: The nfet-unit pair's one finding, and how many rules finish before the kill.
FINDING_RULE = DECK_ORDER.index("met1.width.1")
#: The kill lands after the finding's rule (a finding in the partial) ...
AFTER_FINDING = FINDING_RULE + 1
#: ... or in it (the interrupted rule is the one that carries the finding).
IN_FINDING = FINDING_RULE
#: A batch image pinned below the first release whose runner checkpoints.
OLD_RUNNER = "0.10.0"
#: The first release with the checkpoint, pinned independently of the gate.
CURRENT_RUNNER = "0.10.2"


class Killed(BaseException):
    """The runner's `timeout` killing `klt drc`: nothing after it runs."""


def _kill_after(patch, finished: int) -> None:
    """Make the `finished + 1`-th rule the one the runner dies in."""
    real = drc._evaluate_rule
    evaluated: list[str] = []

    def evaluate(rule, setup, state) -> None:
        if len(evaluated) == finished:
            raise Killed
        evaluated.append(rule.id)
        real(rule, setup, state)

    patch.setattr(drc, "_evaluate_rule", evaluate)


def _batch(layout: Path, *extra: str) -> list[str]:
    return _argv(layout, "--backend", "batch", "--format", "json", *extra)


@pytest.fixture
def killed_runner(fake):
    fake.killed_by = (Killed,)
    return fake


@pytest.fixture
def neg(repo) -> Path:
    return repo / "layout" / "neg-drc.gds"


def test_timeout_after_a_rule_returns_a_readable_partial(
    repo, neg, killed_runner, capsys, monkeypatch
) -> None:
    _, control = _run(capsys, _argv(neg, "--format", "json"))
    out = repo / "report.json"
    with monkeypatch.context() as patch:
        _kill_after(patch, AFTER_FINDING)
        rc, error = _run(capsys, _batch(neg, "-o", str(out)))

    # The command verdict is the job failure it always was: the fleet harness
    # files the runner's exit 124 under its own `timeout` state.
    assert rc == 1
    assert error["error"]["code"] == "batch_job_timeout"
    assert error["error"]["remote_state"] == "timeout"
    assert error["error"]["remote_exit_code"] == 124
    assert error["error"]["message"].startswith("batch job klt-drc-")
    assert "no local fallback" in error["error"]["message"]
    assert not out.exists()  # no report: the run did not finish

    # ... and the findings of the rules that finished are exposed beside it.
    partial_path = repo / "report.partial.json"
    assert error["error"]["partial_report"] == str(partial_path)
    assert str(partial_path) in error["error"]["message"]
    partial = json.loads(partial_path.read_text())
    assert partial["schema"] == drc_checkpoint.PARTIAL_SCHEMA
    assert partial["status"] == "partial"
    assert partial["job_id"] == error["error"]["job_id"]
    assert partial["deck"] == "sky130"
    assert partial["deck_content_hash"] == control["provenance"]["deck"]["content_hash"]
    assert partial["request"]["file"] == str(neg)
    assert partial["request"]["deck"] == "sky130"
    assert "output" not in partial["request"]

    rules = partial["rules"]
    finished = DECK_ORDER[:AFTER_FINDING]
    assert set(finished) == set(rules["completed"]) | set(rules["skipped"])
    assert set(rules["completed"]).isdisjoint(rules["skipped"])
    assert rules["skipped"] == [
        r for r in finished if r in control["coverage"]["rules_skipped"]
    ]
    assert rules["pending"] == DECK_ORDER[AFTER_FINDING:]
    assert rules["interrupted"] == DECK_ORDER[AFTER_FINDING]  # the rule it died in
    assert partial["violations"] == control["violations"]
    assert partial["violation_count"] == 1
    assert error["error"]["partial_rules"] == {
        "completed": len(rules["completed"]),
        "skipped": len(rules["skipped"]),
        "pending": len(DECK_ORDER) - AFTER_FINDING,
        "interrupted": DECK_ORDER[AFTER_FINDING],
    }


@pytest.mark.parametrize("finished", [AFTER_FINDING, IN_FINDING])
def test_continuation_covers_the_pending_rules_and_nothing_else(
    repo, neg, killed_runner, capsys, monkeypatch, finished
) -> None:
    """Both halves together are the uninterrupted run: the partial holds the
    finding when the kill came after its rule, the continuation when the kill
    interrupted it (that rule is pending, so it runs again)."""
    _, control = _run(capsys, _argv(neg, "--format", "json"))
    with monkeypatch.context() as patch:
        _kill_after(patch, finished)
        _, error = _run(capsys, _batch(neg, "-o", str(repo / "r.json")))
    partial = json.loads(Path(error["error"]["partial_report"]).read_text())
    pending = partial["continuation"]["rules"]
    assert pending == DECK_ORDER[finished:]

    # The documented continuation: the same layout, top and deck, `--rules`.
    killed_runner.killed_by = ()
    evaluated: list[str] = []
    real = drc._evaluate_rule

    def counting(rule, setup, state) -> None:
        evaluated.append(rule.id)
        real(rule, setup, state)

    with monkeypatch.context() as patch:
        patch.setattr(drc, "_evaluate_rule", counting)
        rc, rest = _run(capsys, _batch(neg, "--rules", ",".join(pending)))
    assert evaluated == pending  # no completed rule ran again
    assert rest["rule_selection"]["selected"] == pending
    assert rc == (3 if rest["violation_count"] else 0)

    done, cov, rest_cov = partial["rules"], control["coverage"], rest["coverage"]
    assert sorted(done["completed"] + rest_cov["rules_checked"]) == sorted(
        cov["rules_checked"]
    )
    assert sorted(done["skipped"] + rest_cov["rules_skipped"]) == sorted(
        cov["rules_skipped"]
    )
    assert {**partial["rule_counts"], **rest["rule_counts"]} == control["rule_counts"]
    assert sorted(
        partial["violations"] + rest["violations"], key=lambda v: v["rule"]
    ) == sorted(control["violations"], key=lambda v: v["rule"])
    assert (partial["violation_count"] == 1) == (finished == AFTER_FINDING)


def test_timeout_before_any_rule_finishes_is_the_plain_timeout(
    repo, neg, killed_runner, capsys, monkeypatch
) -> None:
    killed_runner.runner_version = CURRENT_RUNNER
    with monkeypatch.context() as patch:
        _kill_after(patch, 0)
        rc, error = _run(capsys, _batch(neg, "-o", str(repo / "report.json")))

    assert rc == 1
    assert error["error"]["code"] == "batch_job_timeout"
    assert error["error"]["remote_state"] == "timeout"
    assert error["error"]["remote_exit_code"] == 124
    assert not (repo / "report.partial.json").exists()
    assert not {"partial_report", "partial_rules"} & set(error["error"])
    assert "partial_report_error" not in error["error"]
    assert "partial results" not in error["error"]["message"]


@pytest.mark.parametrize("finished", [0, AFTER_FINDING])
def test_a_runner_too_old_for_the_checkpoint_is_named(
    repo, neg, killed_runner, capsys, monkeypatch, finished
) -> None:
    """The fleet's image predates the checkpoint: whatever finished, nothing
    comes back, and the error says why instead of letting a current client
    look broken."""
    killed_runner.runner_version, killed_runner.checkpoint = OLD_RUNNER, False
    with monkeypatch.context() as patch:
        _kill_after(patch, finished)
        rc, error = _run(capsys, _batch(neg, "-o", str(repo / "report.json")))

    assert rc == 1 and error["error"]["code"] == "batch_job_timeout"
    assert error["error"]["remote_exit_code"] == 124
    assert not (repo / "report.partial.json").exists()
    assert not {"partial_report", "partial_rules"} & set(error["error"])
    why = error["error"]["partial_report_error"]
    assert why == drc_checkpoint.predates_note(OLD_RUNNER)
    assert f"klt {OLD_RUNNER}" in why and f"klt {CURRENT_RUNNER}" in why
    assert "update the runner image" in why
    assert error["error"]["message"].endswith(f"no partial results: {why}")


def test_an_old_runner_failure_is_reported_without_the_checkpoint_note(
    neg, fake, capsys, monkeypatch
) -> None:
    fake.runner_version, fake.checkpoint = OLD_RUNNER, False

    def fail(rule, setup, state) -> None:
        raise drc.DrcError("deck exploded")

    monkeypatch.setattr(drc, "_evaluate_rule", fail)
    rc, error = _run(capsys, _batch(neg))

    assert rc == 1 and error["error"]["code"] == "batch_job_failed"
    assert "deck exploded" in error["error"]["message"]
    assert "partial_report_error" not in error["error"]
    assert "update the runner image" not in error["error"]["message"]


def test_without_output_the_partial_lands_in_the_temp_dir(
    neg, killed_runner, capsys, monkeypatch, tmp_path
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(scratch))
    with monkeypatch.context() as patch:
        _kill_after(patch, AFTER_FINDING)
        _, error = _run(capsys, _batch(neg))

    job_id = error["error"]["job_id"]
    path = error["error"]["partial_report"]
    assert path == str(scratch / f"klt-{job_id}.partial.json")
    assert json.loads(Path(path).read_text())["job_id"] == job_id


def test_text_format_names_the_partial_in_the_error(
    repo, neg, killed_runner, capsys, monkeypatch
) -> None:
    with monkeypatch.context() as patch:
        _kill_after(patch, AFTER_FINDING)
        rc = main(_argv(neg, "--backend", "batch", "-o", str(repo / "t.json")))
    assert rc == 1
    err = capsys.readouterr().err
    assert str(repo / "t.partial.json") in err
    assert "rerun the pending rules with --rules" in err


def test_unwritable_partial_path_reports_it_and_keeps_the_timeout(
    repo, neg, killed_runner, capsys, monkeypatch
) -> None:
    out = repo / "no-such-dir" / "report.json"
    with monkeypatch.context() as patch:
        _kill_after(patch, AFTER_FINDING)
        rc, error = _run(capsys, _batch(neg, "-o", str(out)))
    assert rc == 1 and error["error"]["code"] == "batch_job_timeout"
    assert "partial_report" not in error["error"]
    assert "cannot write" in error["error"]["partial_report_error"]


@pytest.mark.parametrize("engine", ["klayout", "both"])
def test_only_the_curated_engine_is_recovered(tmp_path, engine) -> None:
    """The klayout engine writes no checkpoint, and `both` runs it after the
    curated one: a complete curated checkpoint is not a finished run."""
    collected = tmp_path / "outputs"
    collected.mkdir()
    header = {"checkpoint": drc_checkpoint.CHECKPOINT_SCHEMA, "order": ["a"]}
    done = {"done": "a", "checked": True, "skipped": False, "violations": []}
    (collected / drc_checkpoint.CHECKPOINT_FILENAME).write_text(
        f"{json.dumps(header)}\n{json.dumps(done)}\n"
    )
    exc = drc_batch.DrcBatchError("boom", code="batch_job_failed", job_id="j")
    recover = drc_batch._with_partial

    request = {"file": "x.gds", "engine": engine, "output": "o.json"}
    assert recover(exc, str(collected), request, str(tmp_path), "j") is exc
    request["engine"] = "curated"
    enriched = recover(exc, str(collected), request, str(tmp_path), "j")
    assert enriched is not exc and enriched.code == "batch_job_failed"
    assert os.path.exists(enriched.details["partial_report"])


@pytest.mark.parametrize("version", [OLD_RUNNER, "0.10.1", "0.9.2"])
def test_no_checkpoint_from_an_older_runner_is_explained(tmp_path, version) -> None:
    """The runner writes no checkpoint before klt 0.10.2: its collected
    identity is what tells that apart from a first rule still running."""
    collected = tmp_path / "outputs"
    collected.mkdir()
    (collected / sim_batch.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
        json.dumps({"runner_klt_version": version})
    )
    exc = drc_batch.DrcBatchError("boom", code="batch_job_timeout", job_id="j")
    enriched = drc_batch._with_partial(
        exc, str(collected), {"file": "x.gds"}, str(tmp_path), "j"
    )
    assert enriched is not exc and enriched.code == "batch_job_timeout"
    assert enriched.details["partial_report_error"] == drc_checkpoint.predates_note(
        version
    )
    assert str(enriched).startswith("boom\nno partial results: the batch runner")


@pytest.mark.parametrize(
    ("identity", "code"),
    [
        (None, "batch_job_timeout"),
        (CURRENT_RUNNER, "batch_job_timeout"),
        ("not-a-version", "batch_job_timeout"),
        (OLD_RUNNER, "batch_job_failed"),
        (OLD_RUNNER, "input_not_found"),
    ],
)
def test_no_checkpoint_when_the_version_does_not_explain_the_error(
    tmp_path, identity, code
) -> None:
    collected = tmp_path / "outputs"
    collected.mkdir()
    if identity is not None:
        (collected / sim_batch.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
            json.dumps({"runner_klt_version": identity})
        )
    exc = drc_batch.DrcBatchError("boom", code=code, job_id="j")
    assert (
        drc_batch._with_partial(
            exc, str(collected), {"file": "x.gds"}, str(tmp_path), "j"
        )
        is exc
    )


def test_job_command_exports_the_checkpoint_path(repo, fake, capsys) -> None:
    _run(capsys, _batch(repo / "layout" / "reference.gds"))
    export = (
        f"{drc_checkpoint.CHECKPOINT_ENV}="
        f'"$EDA_OUTPUT_DIR/{drc_checkpoint.CHECKPOINT_FILENAME}"'
    )
    assert (
        f"{export} {drc_batch.BACKEND_ENV}=local timeout --kill-after=30"
        in fake.job_json["cmd"]
    )
