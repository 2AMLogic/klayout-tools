"""``--retry-errored`` supersedes a *job*, not a unit (issue #11689): the old
job that reported a re-opened unit is never collected or reused for it again,
while the retry's own job is harvested like any other."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch, sim_batch_shard_map
from klayout_tools import sim_batch_errored_retry as retry
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from klayout_tools.sim_checkpoint_file import _Checkpoint
from klayout_tools.sim_corner_point import CornerPoint
from test_sim_batch import _status
from test_sim_batch_errored_retry_run import (
    SHARDED,
    _graded,
    _launches,
    _submit_two_shards,
    _sweep,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.fixture
def sweep(tmp_path, monkeypatch):
    return _sweep(tmp_path, monkeypatch)


def _lose_client_after_launch(sweep, monkeypatch, *flags):
    """``--resume --retry-errored`` that submits and launches the retry, then
    spends its poll budget with that job still running."""
    real = sim_batch._poll_status_interruptibly
    old = set(sweep.fleet.contracts)

    def poll(config, job_id, **kwargs):
        if job_id in old:
            return real(config, job_id, **kwargs)
        raise sim_batch.BatchPollTimeout("poll budget spent", last_state="running")

    with monkeypatch.context() as stopped:
        stopped.setattr(sim_batch, "_poll_status_interruptibly", poll)
        report = sweep.run(4, "--resume", "--retry-errored", *flags)
    assert report["corners"][3]["diagnostics"][0]["code"] == "batch_poll_timeout"


@pytest.mark.parametrize("retry_flags", [SHARDED, []], ids=["sharded", "single-job"])
@pytest.mark.parametrize("next_flags", [SHARDED, []], ids=["then-sharded", "then-one"])
@pytest.mark.parametrize("again", ["pass", "timeout"])
def test_a_retry_left_uncollected_is_harvested_not_resubmitted(
    sweep, monkeypatch, capsys, retry_flags, next_flags, again
):
    unit = _submit_two_shards(sweep)
    fleet = sweep.fleet
    if again == "timeout":
        fleet.stops = lambda corner: (
            "timeout" if corner["temperature_c"] == 27 else None
        )
        fleet.default = fake_completed(_status("failed", exit_code="4"))
    before = set(fleet.contracts)
    _lose_client_after_launch(sweep, monkeypatch, *retry_flags)
    fleet.stops = lambda corner: None
    assert _launches(fleet) == 3
    (retry_job,) = set(fleet.contracts) - before
    capsys.readouterr()

    expected = 0 if again == "pass" else 4
    report = sweep.run(expected, "--resume", "--retry-errored", *next_flags)

    assert _launches(fleet) == 3
    assert not fleet.grades
    assert f"batch job {retry_job}: " in capsys.readouterr().err
    assert report["corners"][3]["corner_id"] == unit
    assert report["corners"][3]["status"] == ("pass" if again == "pass" else "error")
    resume = report["environment"]["resume"]
    assert resume["retry_errored"] == {"units": [], "attempts": {unit: 1}}
    record = json.loads((sweep.local / COMPLETE_FILENAME).read_bytes())
    assert record["retry_attempts"] == {unit: 1}


def test_a_retry_never_reuses_the_job_that_reported_the_error(sweep):
    """The errored unit is alone in the shard at index 0, exactly the group
    and place the retry dispatches: a new job must run it all the same."""
    fleet = sweep.fleet
    fleet.stops = lambda corner: "timeout" if corner["temperature_c"] == 24 else None
    fleet.keep_report = True
    four = ["--hosts", "4"]
    sim.run_sim(
        str(sweep.path), submit_only=True, artifacts_dir=str(sweep.local), hosts=4
    )
    fleet.default = fake_completed(_status("done"))
    fleet.stops = lambda corner: None
    launches = _launches(fleet)

    report = sweep.run(0, "--resume", "--retry-errored", *four)

    assert _graded(fleet) == {24}
    assert _launches(fleet) == launches + 1
    assert report["passed"] == 4


def test_a_retry_never_reuses_the_single_job_whose_receipt_it_supersedes(sweep):
    """A ``--resume`` ran the last outstanding unit as a job of its own and it
    errored: the receipt names exactly the group the retry dispatches. (Not a
    ``timeout``: an unsharded sweep leaves no record of a limit-stopped unit.)"""
    fleet = sweep.fleet
    fleet.keep_report = True
    fleet.interrupt_at = 27
    sweep.run(4, "--resume")
    fleet.interrupt_at = None
    fleet.default = fake_completed(_status("done"))
    fleet.stops = lambda corner: "sim_failed" if corner["temperature_c"] == 27 else None
    second = sweep.run(4, "--resume")
    unit = second["corners"][3]["corner_id"]
    assert second["corners"][3]["diagnostics"][0]["code"] == "sim_failed"
    fleet.stops = lambda corner: None
    launches = _launches(fleet)

    report = sweep.run(0, "--resume", "--retry-errored")

    assert _graded(fleet) == {27}
    assert _launches(fleet) == launches + 1
    assert report["passed"] == 4
    assert report["environment"]["resume"]["retry_errored"] == {
        "units": [unit],
        "attempts": {unit: 1},
    }


@pytest.mark.parametrize("name", ["batch-shards.json", "batch-receipt.json"])
def test_a_job_that_cannot_be_marked_superseded_stops_the_retry(tmp_path, name):
    (tmp_path / name).write_text("not json")
    checkpoint = _Checkpoint(str(tmp_path / "checkpoint.json"), "fp")
    point = CornerPoint("tt", {"vdd": 1.8}, 27.0)
    corner = {"corner_id": point.corner_id, "status": "error", "diagnostics": []}

    with pytest.raises(sim.SimError) as refused:
        retry.reopen(True, False, {point.corner_id: corner}, checkpoint, [point])

    assert refused.value.code == retry.RECORD_CODE
    assert name in str(refused.value)
    assert not (tmp_path / "checkpoint.json").exists()


def test_a_map_defers_to_the_receipt_only_once_its_jobs_are_superseded(tmp_path):
    path = tmp_path / "batch-shards.json"
    old = {"units": ["a", "b"], retry.SUPERSEDED_FIELD: "2026-01-01T00:00:00+00:00"}
    old["units_sha256"] = sim_batch._ids_digest(old["units"])
    other = {"units": ["c"], "units_sha256": sim_batch._ids_digest(["c"])}
    path.write_text(json.dumps({"shards": [old, other]}))

    assert retry.map_defers_to_receipt(str(path), {"a"})
    assert not retry.map_defers_to_receipt(str(path), {"a", "c"})
    assert not retry.map_defers_to_receipt(str(path), {"d"})
    other["units"] = ["edited"]
    path.write_text(json.dumps({"shards": [old, other]}))
    assert not retry.map_defers_to_receipt(str(path), {"a"})
    path.write_text("not json")
    assert not retry.map_defers_to_receipt(str(path), {"a"})


@pytest.mark.parametrize("stamp", [None, ""])
def test_empty_supersession_stamp_keeps_a_job_available(tmp_path, stamp):
    entry = {
        "job_id": "job-a",
        "units": ["a"],
        "units_sha256": sim_batch._ids_digest(["a"]),
        "state": "launched",
        retry.SUPERSEDED_FIELD: stamp,
    }
    path = tmp_path / "batch-shards.json"
    path.write_text(json.dumps({"shards": [entry]}))

    assert sim_batch_shard_map.attached(entry, {"job-a": None})
    assert not retry.map_defers_to_receipt(str(path), {"a"})


@pytest.mark.parametrize("index", ["0", "1"], ids=["in-place", "moved"])
def test_a_superseded_shard_is_neither_attached_nor_kept(index):
    entry = {
        "job_id": "job-a",
        "units": ["a"],
        "units_sha256": sim_batch._ids_digest(["a"]),
        "state": "launched",
        retry.SUPERSEDED_FIELD: "2026-01-01T00:00:00+00:00",
    }

    assert not sim_batch_shard_map.attached(entry, {"job-a": None})
    reusable, pending = sim_batch_shard_map.dispatch_entries(
        {index: entry},
        [[SimpleNamespace(corner_id="a")]],
        {"job-a": None},
        frozenset({"job-a"}),
    )
    assert reusable == {}
    assert pending["0"]["job_id"] != "job-a"
