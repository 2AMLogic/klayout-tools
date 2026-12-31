"""``klt sim --cancel <dir>/batch-shards.json`` (issue #12375): which jobs are
cancelled, what is reported and recorded, and what a repeat does.

The refusals made before any cancel are in
test_sim_batch_cancel_map_refusals.py.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.cancel_map_fakes import (
    FLEET_ENV,
    CancelFleet,
    install,
    records,
    refused,
    row,
    write_map,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_map
from klayout_tools.cli import main
from test_sim_batch import FAKE_BUCKET, _FakeRunner, _install_fake_batch_transport
from test_sim_batch_async_hosts import _cli_request
from test_sim_batch_resume_cancelled_shard import _Cloud, _lost_messages
from test_sim_decks import write_request
from test_sim_decks_batch_split import _submit_split
from test_sim_decks_split_submit import _install, _request, _submit_args


def _cancel(path, capsys, *extra, request=None):
    """The exit status and the JSON envelope of one map cancel."""
    argv = ["sim", *([str(request)] if request else []), "--cancel", str(path)]
    code = main([*argv, "--format", "json", *extra])
    return code, json.loads(capsys.readouterr().out)


def _outcomes(payload):
    return {job["job_id"]: job["outcome"] for job in payload["jobs"]}


def _without_records(path):
    document = json.loads(path.read_text())
    for entry in document["shards"]:
        entry.pop("cancel", None)
    return document


def test_a_mixed_map_cancels_each_possibly_live_job_once(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(
        tmp_path,
        [
            row(0, "j-submitted", "submitted"),
            row(1, "j-launching", "launching"),
            row(2, "j-launched", note="kept"),
            row(3, "j-pending", "pending"),
            row(4, "j-collected", "collected"),
            row(5, "j-superseded", retry_superseded_at="2026-12-31T00:00:00+00:00"),
            row(9, "j-tail"),
        ],
        hosts=6,
        replacement_jobs=["j-replaced"],
        extra={"unrelated": 1},
    )
    before = json.loads(path.read_text())

    code, payload = _cancel(path, capsys)

    live = ["j-submitted", "j-launching", "j-launched"]
    assert code == 0
    assert runner.cancelled == live
    assert _outcomes(payload) == dict.fromkeys(live, "cancelled")
    assert {item["job_id"]: item["reason"] for item in payload["skipped"]} == {
        "j-pending": "pending",
        "j-collected": "collected",
        "j-superseded": "retired",
        "j-tail": "retired",
        "j-replaced": "replaced",
    }
    assert payload["schema_version"] == 1
    assert payload["status"] == "complete"
    assert (payload["attempted"], payload["unresolved"]) == (3, 0)
    assert payload["unrecorded_job_ids"] == []
    assert payload["jobs"][0]["job_uri"] == f"s3://{FAKE_BUCKET}/jobs/j-submitted"
    assert records(path) == dict.fromkeys(live, "cancelled")
    # Only the `cancel` field was added, and the bucket name is not in the map.
    assert _without_records(path) == before
    assert FAKE_BUCKET not in path.read_text()
    assert not runner.argvs_matching("status --json")


@pytest.mark.parametrize("change", ["profile", "store", "new_region"])
def test_cancel_keeps_validated_destination(tmp_path, monkeypatch, capsys, change):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.delenv(sb.REGION_ENV)
    fleet = tmp_path / "batch-fleet.env"
    region = None if change == "new_region" else "us-east-1"
    if region:
        fleet.write_text(FLEET_ENV + "BATCH_REGION=us-east-1\n")
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")], region=region)

    def change_fleet():
        store = FLEET_ENV.replace("jobs", "other") if change == "store" else FLEET_ENV
        fleet.write_text(
            store + "BATCH_REGION=eu-west-1\nBATCH_SUBMIT_PROFILE=profile-b\n"
        )
        return fake_completed()

    runner.cancel_answers["a"] = change_fleet
    code, payload = _cancel(path, capsys)

    assert payload["region"] == region
    if change != "profile":
        assert code == 4
        assert runner.cancelled == ["a"]
        assert payload["attempted"] == 1
        assert payload["jobs"][1]["attempted"] is False
        assert "cannot cancel" in payload["jobs"][1]["detail"]
    else:
        assert code == 0
        assert runner.cancelled == ["a", "b"]
        assert runner.calls[1][3:] == [
            "--apply",
            "--profile",
            sb.DEFAULT_BATCH_PROFILE,
            "--region",
            "us-east-1",
        ]


def test_an_empty_eligible_set_succeeds_with_no_attempts(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "j-done", "collected")])

    code, payload = _cancel(path, capsys)

    assert code == 0
    assert (payload["status"], payload["attempted"], payload["jobs"]) == (
        "complete",
        0,
        [],
    )
    assert runner.cancelled == []


def _fleet_of_failures(runner):
    """One job per way a cancel can end."""
    jobs = ["ok", "denied", "slow", "killed", "done", "idle", "queued", "stuck"]
    runner.cancel_answers = {
        "denied": refused(f"could not mark denied cancelled in s3://{FAKE_BUCKET}/x"),
        "slow": subprocess.TimeoutExpired("cancel", 900),
        "killed": fake_completed(returncode=-9),
        "done": refused("job done already finished ('failed') — its outcome stands"),
        "idle": refused("job idle has no instance — nothing to cancel"),
        "queued": refused("job queued has no instance — nothing to cancel"),
        "stuck": fake_completed("", stderr="WARNING: could not terminate i-0abc"),
    }
    runner.states = {"queued": "pending", "idle": "done"}
    return jobs


def test_one_failure_does_not_stop_the_others(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    jobs = _fleet_of_failures(runner)
    path = write_map(tmp_path, [row(i, job) for i, job in enumerate(jobs)])

    code, payload = _cancel(path, capsys)

    expected = {
        "ok": "cancelled",
        "denied": "failed",
        "slow": "unknown",
        "killed": "unknown",
        "done": "finished",
        "idle": "nothing_to_cancel",
        "queued": "nothing_to_cancel",
        "stuck": "unterminated",
    }
    assert code == 4
    assert runner.cancelled == jobs  # each once: nothing is retried in a run
    assert _outcomes(payload) == expected
    assert records(path) == expected
    by_job = {job["job_id"]: job for job in payload["jobs"]}
    assert {job for job, item in by_job.items() if item["resolved"]} == {
        "ok",
        "done",
        "idle",
    }
    assert payload["status"] == "incomplete"
    assert payload["unresolved"] == 5
    assert "could not mark denied" in by_job["denied"]["detail"]
    assert "<bucket>" in by_job["denied"]["detail"]
    assert "timed out" in by_job["slow"]["detail"]
    assert "queued but not launched" in by_job["queued"]["hint"]
    assert "hint" not in by_job["idle"]
    assert by_job["idle"]["status_state"] == "done"
    assert by_job["idle"]["detail"]
    assert by_job["stuck"]["unterminated_instances"] == ["i-0abc"]
    assert by_job["stuck"]["warnings"] == ["WARNING: could not terminate i-0abc"]
    assert FAKE_BUCKET not in path.read_text()


def test_a_repeat_skips_settled_jobs_and_reports_the_rest(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    jobs = _fleet_of_failures(runner)
    path = write_map(tmp_path, [row(i, job) for i, job in enumerate(jobs)])
    _cancel(path, capsys)
    runner.cancelled.clear()
    del runner.cancel_answers["slow"]

    code, payload = _cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["denied", "slow", "killed", "idle", "queued", "stuck"]
    by_job = {job["job_id"]: job for job in payload["jobs"]}
    assert set(by_job) == set(jobs)
    for job in ("ok", "done"):
        assert by_job[job]["attempted"] is False
        assert by_job[job]["resolved"] is True
    assert by_job["done"]["outcome"] == "finished"
    assert by_job["slow"]["previous_outcome"] == "unknown"
    assert by_job["slow"]["outcome"] == "cancelled"
    assert by_job["killed"]["outcome"] == "unknown"
    assert payload["attempted"] == 6


def test_an_interrupted_run_keeps_what_it_learned(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(i, job) for i, job in enumerate("abc")])
    runner.cancel_answers["b"] = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        _cancel(path, capsys)

    assert records(path) == {"a": "cancelled", "b": "unknown"}

    del runner.cancel_answers["b"]
    runner.cancelled.clear()
    code, payload = _cancel(path, capsys)
    assert code == 0
    assert runner.cancelled == ["b", "c"]
    assert payload["jobs"][1]["previous_outcome"] == "unknown"


def test_a_record_that_cannot_be_written_is_reported(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")])
    before = path.read_text()

    def full(path, document):
        raise OSError("No space left on device")

    monkeypatch.setattr(sim_batch_shard_map, "_publish_batch_json", full)

    code, payload = _cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["a", "b"]
    assert payload["status"] == "incomplete"
    assert payload["unrecorded_job_ids"] == ["a", "b"]
    assert _outcomes(payload) == {"a": "cancelled", "b": "cancelled"}
    assert "No space left" in payload["jobs"][0]["record_error"]
    assert path.read_text() == before


@pytest.mark.parametrize("change", ["removed", "reassigned", "units", "state"])
def test_a_change_made_during_a_cancel_is_not_overwritten(
    tmp_path, monkeypatch, capsys, change
):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b"), row(2, "c")])

    def edit():
        document = json.loads(path.read_text())
        document["shards"][2]["collected_at"] = "later"
        if change == "removed":
            del document["shards"][1]
        elif change == "reassigned":
            document["shards"][1]["job_id"] = "b-replacement"
        elif change == "units":
            document["shards"][1]["units_sha256"] = "1" * 64
        else:
            document["shards"][1]["state"] = "launching"
        path.write_text(json.dumps(document))
        return fake_completed("cancelled job a")

    runner.cancel_answers["a"] = edit

    code, payload = _cancel(path, capsys)

    assert code == 4
    assert runner.cancelled == ["a", "c"]
    assert payload["jobs"][1]["attempted"] is False
    assert payload["unrecorded_job_ids"] == ["b"]
    assert payload["jobs"][1]["record_error"]
    rows = json.loads(path.read_text())["shards"]
    assert rows[-1]["collected_at"] == "later"
    assert records(path) == {"a": "cancelled", "c": "cancelled"}


@pytest.mark.parametrize("reason", ["collected", "retired", "replaced"])
def test_row_that_became_ineligible_is_skipped(tmp_path, monkeypatch, capsys, reason):
    runner = install(tmp_path, monkeypatch)
    path = write_map(tmp_path, [row(0, "a"), row(1, "b")])

    def edit():
        document = json.loads(path.read_text())
        if reason == "collected":
            document["shards"][1]["state"] = "collected"
        elif reason == "retired":
            document["hosts"] = 1
        else:
            document["replacement_jobs"] = ["b"]
        path.write_text(json.dumps(document))
        return fake_completed()

    runner.cancel_answers["a"] = edit
    code, payload = _cancel(path, capsys)

    assert code == 0
    assert runner.cancelled == ["a"]
    assert payload["attempted"] == 1
    assert payload["skipped"][0]["reason"] == reason
    assert records(path) == {"a": "cancelled"}


def test_text_output_names_each_job_and_outcome(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    jobs = _fleet_of_failures(runner)
    rows = [row(i, job) for i, job in enumerate(jobs)]
    path = write_map(tmp_path, [*rows, row(8, "waiting", "pending")])

    assert main(["sim", "--cancel", str(path)]) == 4
    out = capsys.readouterr().out

    assert f"shard map: {path}" in out
    assert "cancelled: ok  (shard 0, launched)" in out
    assert "failed: denied  (shard 1, launched)" in out
    assert "unknown: slow  (shard 2, launched)" in out
    assert "  hint: job is pending" in out
    assert "  warning: WARNING: could not terminate i-0abc" in out
    assert "ask for an authorized cancel" in out
    assert "skipped: waiting  (shard 8): pending" in out
    assert "status: incomplete -- 8 attempted, 5 unresolved, 0 not recorded" in out

    assert main(["sim", "--cancel", str(path)]) == 4
    out = capsys.readouterr().out
    assert "cancelled: ok  (shard 0, launched, recorded by an earlier run)" in out
    assert "  previous outcome: unknown" in out


@pytest.mark.parametrize("inventory", ["listed", "unreadable"])
def test_resume_still_reads_the_map_and_needs_the_inventory(
    tmp_path, monkeypatch, capsys, inventory
):
    """The map's ``cancel`` records authorize no replacement by themselves."""
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)
    cloud = _Cloud(tmp_path, monkeypatch)
    code, _ = _cancel(cloud.fleet.map_path, capsys, request=cloud.fleet.path)
    assert code == 0
    assert set(records(cloud.fleet.map_path).values()) == {"cancelled"}
    cloud.cancel()
    if inventory == "listed":
        cloud.listed = [cloud.job]
    else:
        cloud.inventory_readable = False

    report = cloud.resume()

    assert cloud.new_launches() == []
    (message,) = _lost_messages(report)
    assert f"job {cloud.job} was cancelled, but the fleet inventory" in message

    # With the inventory showing no instance, the units are submitted again.
    cloud.listed, cloud.inventory_readable = [], True
    cloud.resume()
    assert len(cloud.new_launches()) == 1


def test_attach_reads_an_updated_map(tmp_path, monkeypatch, capsys):
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)
    cloud = _Cloud(tmp_path, monkeypatch)
    _cancel(cloud.fleet.map_path, capsys, request=cloud.fleet.path)

    report = cloud.fleet.run(attach_job_id=str(cloud.fleet.map_path))

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert set(records(cloud.fleet.map_path).values()) == {"cancelled"}


def test_a_map_written_by_a_split_deck_run_is_read(tmp_path, monkeypatch, capsys):
    """The real writer's deck-list map, with the split flag the run used."""
    _fleet, request = _submit_split(tmp_path, monkeypatch)
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    document = json.loads(path.read_text())
    for entry in document["shards"]:
        entry.update(state="launched", collected_at=None)  # as if abandoned
    path.write_text(json.dumps(document))
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    runner = CancelFleet()
    monkeypatch.setattr(sb, "_run_subprocess", runner)

    code, payload = _cancel(
        path,
        capsys,
        "--max-units-per-job",
        "2",
        request=write_request(tmp_path, request),
    )

    assert code == 0
    assert runner.cancelled == [entry["job_id"] for entry in document["shards"]]
    assert payload["status"] == "complete"
    assert _without_records(path) == document


def _cancel_submitted(tmp_path, monkeypatch, capsys, request_path, flags):
    """Cancel the map the ``--submit-only`` just printed, under ``flags``."""
    receipt = json.loads(capsys.readouterr().out)
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={receipt['bucket']}\nBATCH_JOBS_PREFIX=jobs\n"
    )
    monkeypatch.setattr(sb, "_run_subprocess", CancelFleet())
    path = receipt["manifest_path"]
    code, payload = _cancel(path, capsys, *flags, request=request_path)
    assert code == 0
    assert sorted(_outcomes(payload)) == sorted(
        shard["job_id"] for shard in receipt["shards"]
    )
    assert set(_outcomes(payload).values()) == {"cancelled"}


# ``--cancel`` refuses ``--require-pdk-match``: it changes grading, not the jobs.
@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--require-pdk-match"],
        ["--capacity-retries", "1"],
        ["--max-units-per-job", "1"],
        ["--timeout-s", "90"],
        ["--budget-s", "600"],
        ["--max-workers", "2"],
    ],
    ids=lambda flags: flags[0] if flags else "none",
)
def test_the_request_of_a_corner_submit_matches_its_map(
    tmp_path, monkeypatch, capsys, flags
):
    _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request, cli = _cli_request(tmp_path)
    request["models"]["pdk_expect"] = {"stamp_sha256": "a" * 64}
    write_to = tmp_path / "corners.json"
    write_to.write_text(json.dumps(request))
    assert main([*cli, "--submit-only", "--hosts", "2", *flags]) == 0

    repeated = [flag for flag in flags if flag != "--require-pdk-match"]
    _cancel_submitted(tmp_path, monkeypatch, capsys, write_to, repeated)


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--require-pdk-match"],
        ["--capacity-retries", "1"],
        ["--max-workers", "2"],
    ],
    ids=lambda flags: flags[0] if flags else "none",
)
def test_the_request_of_a_deck_submit_matches_its_map(
    tmp_path, monkeypatch, capsys, flags
):
    _install(monkeypatch)
    request = _request(tmp_path)
    request["models"] = {"pdk_expect": {"stamp_sha256": "a" * 64}}
    path = write_request(tmp_path, request)
    assert main(_submit_args(str(path), "2", *flags)) == 0

    repeated = [flag for flag in flags if flag != "--require-pdk-match"]
    split = ["--max-units-per-job", "2", *repeated]
    _cancel_submitted(tmp_path, monkeypatch, capsys, path, split)
