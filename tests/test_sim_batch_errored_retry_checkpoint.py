"""Unsharded recovery and retry selection across interrupted invocations."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch
from klayout_tools.cli import main
from test_sim_batch import _status
from test_sim_batch_errored_retry_run import (
    SHARDED,
    _graded,
    _launches,
    _sweep,
    _timed_out_run,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    return _sweep(tmp_path, monkeypatch)


def _partial(sweep, error=None, *flags):
    fleet = sweep.fleet
    fleet.keep_report = True
    fleet.interrupt_at = 27
    fleet.stops = lambda corner: error if corner["temperature_c"] == 26 else None
    status = _status("timeout", exit_code="124", concurrency="1")
    fleet.default = fake_completed(status)
    old_jobs = set(fleet.contracts)
    report = sweep.run(4, "--resume", *flags)
    for job in fleet.contracts.keys() - old_jobs:
        fleet.status_by_job[job] = status
    fleet.interrupt_at = None
    fleet.default = fake_completed(_status("done"))
    fleet.stops = lambda corner: None
    return report


def _pause_after_launch(sweep, monkeypatch, *flags):
    with monkeypatch.context() as patch:

        def poll(*args, **kwargs):
            raise sim_batch.BatchPollTimeout("poll budget spent", last_state="running")

        patch.setattr(sim_batch, "_poll_status_interruptibly", poll)
        return sweep.run(4, "--resume", *flags)


@pytest.mark.parametrize(
    "legacy_receipt", [False, True], ids=["current", "digest-only"]
)
def test_retry_collects_the_already_paid_outstanding_job(
    sweep, monkeypatch, legacy_receipt
):
    first = _partial(sweep, "sim_failed")
    errored = first["corners"][2]["corner_id"]
    _pause_after_launch(sweep, monkeypatch)
    receipt_path = sweep.local / "batch-receipt.json"
    receipt = json.loads(receipt_path.read_text())
    if legacy_receipt:
        receipt.pop("corner_ids", None)
        receipt_path.write_text(json.dumps(receipt))
    assert _launches(sweep.fleet) == 2

    report = sweep.run(0, "--resume", "--retry-errored")

    assert _graded(sweep.fleet) == {26}
    assert _launches(sweep.fleet) == 3
    remote = report["environment"]["remote"]
    assert any(row["job_id"] == receipt["job_id"] for row in remote["fleet"])
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [errored],
        "attempts": {errored: 1},
    }


def test_retry_preserves_the_receipt_while_the_other_job_is_running(
    sweep, monkeypatch, capsys
):
    _partial(sweep, "sim_failed")
    _pause_after_launch(sweep, monkeypatch)
    receipt_path = sweep.local / "batch-receipt.json"
    receipt = receipt_path.read_bytes()
    checkpoint_path = sweep.local / "checkpoint.json"
    checkpoint = checkpoint_path.read_bytes()
    job = json.loads(receipt)["job_id"]
    capsys.readouterr()

    def poll(*args, **kwargs):
        raise sim_batch.BatchPollTimeout("poll budget spent", last_state="running")

    with monkeypatch.context() as patch:
        patch.setattr(sim_batch, "_poll_status_interruptibly", poll)
        assert (
            main(
                [
                    "sim",
                    str(sweep.path),
                    "-o",
                    str(sweep.local),
                    "--resume",
                    "--retry-errored",
                ]
            )
            == 1
        )

    assert job in capsys.readouterr().err
    assert _launches(sweep.fleet) == 2
    assert receipt_path.read_bytes() == receipt
    assert checkpoint_path.read_bytes() == checkpoint


def test_retry_reuses_a_paid_jobs_newer_result_for_a_checkpointed_timeout(
    sweep, monkeypatch
):
    _partial(sweep, "timeout")
    _pause_after_launch(sweep, monkeypatch)
    assert _graded(sweep.fleet) == {26, 27}

    report = sweep.run(0, "--resume", "--retry-errored")

    assert _launches(sweep.fleet) == 2
    assert not _graded(sweep.fleet)
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [],
        "attempts": {},
    }
    assert (sweep.local / "batch-complete.json").exists()
    assert sweep.run(0, "--resume")["corners"] == report["corners"]
    assert _launches(sweep.fleet) == 2


@pytest.mark.parametrize("source", ["checkpoint", "receipt"])
def test_unsharded_timeout_is_selected_before_dispatch(sweep, source):
    first = _partial(sweep, "timeout" if source == "checkpoint" else None)
    index = 2
    if source == "receipt":
        index = 3
        sweep.fleet.stops = lambda corner: "timeout"
        first = sweep.run(4, "--resume")
        assert not (sweep.local / "batch-complete.json").exists()
    errored = first["corners"][index]["corner_id"]
    sweep.fleet.stops = lambda corner: None
    launches = _launches(sweep.fleet)

    report = sweep.run(0, "--resume", "--retry-errored")

    assert _graded(sweep.fleet) == ({26, 27} if source == "checkpoint" else {27})
    assert _launches(sweep.fleet) == launches + 1
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [errored],
        "attempts": {errored: 1},
    }


@pytest.mark.parametrize("source", ["receipt", "completion-record"])
def test_checkpoint_write_failure_returns_an_error_before_retry_submission(
    sweep, capsys, source
):
    checkpoint = sweep.local / "checkpoint.json"
    if source == "receipt":
        _partial(sweep, "timeout")
        retained = checkpoint.read_bytes()
    else:
        _timed_out_run(sweep, *SHARDED)
        retained = None
    launches = _launches(sweep.fleet)
    # Force the atomic checkpoint write to fail even on a privileged worker.
    checkpoint.with_suffix(".json.tmp").mkdir()
    capsys.readouterr()

    argv = [
        "sim",
        str(sweep.path),
        "-o",
        str(sweep.local),
        "--resume",
        "--retry-errored",
    ]
    assert main([*argv, "--format", "json"]) == 1

    stderr = capsys.readouterr().err
    error = json.loads(stderr[stderr.index("{") :])["error"]
    assert error["code"] == "batch_retry_record_failed"
    assert str(checkpoint) in error["message"]
    assert _launches(sweep.fleet) == launches
    if retained is None:
        assert not checkpoint.exists()
    else:
        assert checkpoint.read_bytes() == retained


def test_a_new_request_gets_its_own_retry_attempt(sweep):
    _partial(sweep, "sim_failed")
    first = _partial(sweep, "sim_failed", "--retry-errored")
    errored = first["corners"][2]["corner_id"]
    assert first["environment"]["resume"]["retry_errored"]["attempts"] == {errored: 1}
    sweep.request["options"]["retry_on_convergence_error"] = {"reltol": 0.01}
    sweep.path.write_text(json.dumps(sweep.request))

    _partial(sweep, "sim_failed")
    report = sweep.run(0, "--resume", "--retry-errored")

    assert _graded(sweep.fleet) == {26, 27}
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [errored],
        "attempts": {errored: 1},
    }


def test_a_second_unsharded_timeout_is_reused_after_a_budget_change(sweep):
    _partial(sweep)
    sweep.fleet.stops = lambda corner: "timeout"
    sweep.run(4, "--resume")
    retry = sweep.run(4, "--resume", "--retry-errored")
    launches = _launches(sweep.fleet)
    assert _graded(sweep.fleet) == {27}
    sweep.fleet.stops = lambda corner: None

    replay = sweep.run(4, "--resume", "--budget-s", "600")

    assert replay["corners"] == retry["corners"]
    assert not _graded(sweep.fleet)
    assert _launches(sweep.fleet) == launches


def test_finished_record_retry_counts_a_round_and_offline_replay_does_not(
    sweep, capsys
):
    _timed_out_run(sweep, *SHARDED)
    capsys.readouterr()

    retried = sweep.run(0, "--resume", "--retry-errored", *SHARDED)

    assert "nothing submitted" not in capsys.readouterr().err
    run = retried["environment"]["remote"]["run"]
    assert run["rounds"] == 2
    assert run["observed_launched_jobs"] == 3
    record = json.loads((sweep.local / "batch-complete.json").read_bytes())
    assert record["history"]["observed_rounds"] == 2

    replay = sweep.run(0, "--resume", "--retry-errored", *SHARDED)

    assert replay["environment"]["remote"]["run"] == run
    assert "nothing submitted" in capsys.readouterr().err
    assert _launches(sweep.fleet) == 3
