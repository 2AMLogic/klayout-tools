"""What ``--retry-errored`` must not pay for twice (issue #11689): units a
newer shard job owns, units whose retry is spent, a timed-out job replayed
from a full checkpoint, and a ``--batch-set`` with an ineligible member."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch
from klayout_tools.cli import main
from klayout_tools.sim_batch_errored_retry import refuse_set_member
from klayout_tools.sim_errors import SimError
from test_sim_batch import _status
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_errored_retry_checkpoint import _partial, _pause_after_launch
from test_sim_batch_errored_retry_run import (
    SHARDED,
    _graded,
    _jobs,
    _launches,
    _submit_two_shards,
    _sweep,
)
from test_sim_batch_unsharded_resume import _deny_removal
from test_sim_decks import write_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

RETRY = ["--resume", "--retry-errored"]


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    return _sweep(tmp_path, monkeypatch)


def test_live_submitter_blocks_retry_before_superseding_a_shard(sweep, tmp_path):
    _submit_two_shards(sweep)
    sweep.fleet.heartbeats.rewrite(state="running")
    copy = tmp_path / "copy"
    copy.mkdir()
    path = copy / sim_batch.BATCH_SHARDS_FILENAME
    original = (sweep.local / path.name).read_bytes()
    path.write_bytes(original)
    launches = _launches(sweep.fleet)

    with pytest.raises(SimError) as err:
        sim.run_sim(
            str(sweep.path),
            artifacts_dir=str(copy),
            hosts=2,
            resume=True,
            retry_errored=True,
        )

    assert err.value.code == "batch_submitter_live"
    assert path.read_bytes() == original
    assert _launches(sweep.fleet) == launches


def test_retry_collects_newer_shards_before_selecting(sweep, monkeypatch):
    _partial(sweep, "timeout")
    _pause_after_launch(sweep, monkeypatch, *SHARDED)
    assert _launches(sweep.fleet) == 3

    report = sweep.run(0, *RETRY, *SHARDED)

    assert _launches(sweep.fleet) == 3
    assert not sweep.fleet.grades
    assert report["environment"]["resume"]["retry_errored"]["units"] == []


def test_retry_leaves_a_unit_to_an_unresolved_shard(sweep, monkeypatch, capsys):
    _partial(sweep, "timeout")
    _pause_after_launch(sweep, monkeypatch, *SHARDED)
    shard_map = sweep.local / "batch-shards.json"
    jobs = [row["job_id"] for row in json.loads(shard_map.read_text())["shards"]]
    for job in jobs:
        sweep.fleet.status_by_job[job] = _status("running")
    capsys.readouterr()

    argv = ["sim", str(sweep.path), "-o", str(sweep.local), *RETRY, *SHARDED]
    assert main(argv) == 1

    assert "No new job was submitted" in capsys.readouterr().err
    assert _launches(sweep.fleet) == 3
    assert "retry_superseded_at" not in shard_map.read_text()


def test_plain_resume_keeps_a_spent_retry_of_a_partial_checkpoint(sweep):
    _partial(sweep, "timeout")
    _partial(sweep, "timeout", "--retry-errored")

    report = sweep.run(4, "--resume", "--budget-s", "600")

    assert _graded(sweep.fleet) == {27}
    assert report["corners"][2]["status"] == "error"


def test_plain_resume_keeps_a_spent_retry_of_a_full_checkpoint(sweep, monkeypatch):
    fleet = sweep.fleet
    fleet.stops = lambda corner: "sim_failed" if corner["temperature_c"] == 26 else None
    fleet.keep_report = True
    fleet.interrupt_at = 27
    fleet.default = fake_completed(_status("timeout", exit_code="124"))
    sweep.run(4, "--resume")
    fleet.interrupt_at = None
    fleet.default = fake_completed(_status("done"))
    with monkeypatch.context() as patch:
        _deny_removal(patch, sweep.local / "checkpoint.json")
        sweep.run(4, *RETRY)
    # Cleanup was interrupted before the completion record was kept.
    (sweep.local / "batch-complete.json").unlink(missing_ok=True)
    launches = _launches(fleet)

    sweep.run(4, "--resume")

    assert not fleet.grades
    assert _launches(fleet) == launches


def test_retry_keeps_a_full_checkpoints_whole_job_timeout(tmp_path, monkeypatch):
    fleet, request = setup_job(tmp_path, monkeypatch, temps=range(24, 28))
    local = tmp_path / "client"
    argv = ["sim", str(request), "--resume", "-o", str(local)]
    with monkeypatch.context() as patch:
        _deny_removal(patch, local / "checkpoint.json")
        assert main(argv) == 4

    for _ in range(2):
        assert main([*argv, "--retry-errored"]) == 4
        report = json.loads((local / "report.json").read_text())
        [job] = _jobs(report)
        assert (job["state"], job["recovered_corners"]) == ("timeout", 4)
    assert len(fleet.argvs_matching("launch", "--apply")) == 1


@pytest.mark.parametrize("dry_run", [["--dry-run"], []], ids=["dry-run", "run"])
def test_batch_set_refuses_an_ineligible_member_before_submitting(
    sweep, tmp_path, capsys, dry_run
):
    commands = {"backend": "batch", "commands": [{"id": "u", "argv": ["true"]}]}
    other = tmp_path / "other"
    other.mkdir()
    argv = [
        "sim",
        "--batch-set",
        str(sweep.path),
        str(write_request(other, commands)),
        "-o",
        str(tmp_path / "set"),
        *RETRY,
        "--max-in-flight",
        "1",
        *dry_run,
    ]

    assert main(argv) == 1

    assert "only applies to corner requests" in capsys.readouterr().err
    assert not sweep.fleet.argvs_matching("launch")
    assert sim_batch.BATCH_RECEIPT_FILENAME not in {
        path.name for path in (tmp_path / "set").rglob("*")
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "nothing to re-open"),
        ({"resume": False}, "only applies with --resume"),
        ({"attach_job_id": "klt-sim-none"}, "does not apply with --attach"),
    ],
)
def test_set_preflight_applies_each_refusal(sweep, tmp_path, kwargs, message):
    (tmp_path / sim_batch.BATCH_RECEIPT_FILENAME).write_text("{}")
    options = {"retry_errored": True, "resume": True, **kwargs}

    with pytest.raises(SimError, match=message):
        refuse_set_member(str(sweep.path), options, str(tmp_path))
