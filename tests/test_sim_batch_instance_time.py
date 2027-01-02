"""``instance_time`` on a corner-grid ``klt sim --backend batch`` report
(issue #12524): one job, a split run, a later ``--attach``, a ``--resume``,
and a ledger that cannot be read.

Every report here comes off ``sim.run_sim`` against the faked S3 transport,
with the fleet's ledger served in its current record format
(``helpers.batch_ledger_fakes``). Deck lists, command lists and the block
shapes are in ``test_sim_batch_instance_time_paths.py``.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime

import pytest

from helpers.batch_ledger_fakes import PRIVATE_VALUES, FleetLedger
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_instance_time as instance_time
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _run,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)
from test_sim_batch_resume_harvest_run import _harvest_run_fixture

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_CLIENT_FIELDS = (
    "client_submitted_at",
    "client_launched_at",
    "client_status_terminal_at",
    "client_collected_at",
)


def _serve(monkeypatch, ledger: FleetLedger) -> None:
    """Answer every ledger read from ``ledger``; the rest goes where it did."""
    monkeypatch.setattr(sb, "_run_subprocess", ledger.serving(sb._run_subprocess))


def _single_job(tmp_path, monkeypatch, ledger, *, state="done", **status):
    """One unsplit job, its ``status.json`` as given; ``(runner, path)``."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status(state, **status))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _serve(monkeypatch, ledger)
    _write_body(tmp_path)
    return runner, _write_request(tmp_path, _batch_request(tmp_path))


def _split_jobs(tmp_path, monkeypatch, ledger, plan, *, lost_shard=None, via="cap"):
    """Four units as two jobs. ``plan(index, job_id)`` writes each job's
    ledger as it is submitted, by shard index -- derived from the units the
    job was sent, never from upload order."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def _capture(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = document["_explicit_points"]
            index = int(points[0]["temperature_c"]) // 2
            if index == lost_shard:
                runner.queue(
                    f"launch --job {job_id} --apply",
                    fake_completed(returncode=1, stderr="create-fleet refused"),
                )
            plan(index, job_id)
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=tuple(
                        f"tt_1.800_{int(p['temperature_c'])}" for p in points
                    )
                )
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _capture)
    _serve(monkeypatch, ledger)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path, corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1, 2, 3]}
    )
    if via == "hosts":
        request["remote"] = {"hosts": 2}
    else:
        request["batch"]["max_units_per_job"] = 2
    report = _run(_write_request(tmp_path, request), tmp_path)
    return runner, report


def _relaunched_and_single(ledger):
    """Shard 0 was reclaimed once (30 s, then 60 s); shard 1 ran 120 s."""

    def plan(index, job_id):
        if index == 0:
            ledger.launch(job_id, wall=30, cost="0.0100", outcome="interrupted")
            ledger.launch(job_id, wall=60)
        else:
            ledger.launch(job_id, wall=120, cost="0.0200")

    return plan


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# --------------------------------------------------------------------------- #
# One job
# --------------------------------------------------------------------------- #


def test_single_job_reports_the_fleet_span_beside_the_values_it_already_had(
    tmp_path, monkeypatch
):
    """27 s on the runner's clock, 704 s from submit to collection, and a
    90 s span in the fleet's completion record. The report says 90 estimated
    instance seconds, says where that came from, and keeps the other two."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=90, cost="0.0100")
    runner, path = _single_job(tmp_path, monkeypatch, ledger, elapsed_seconds=27)
    stamps = iter(
        f"2027-01-01T00:{minute:02d}:{second:02d}.000000Z"
        for minute, second in ((0, 0), (0, 20), (11, 30), (11, 44))
    )
    # The job's default clock, bound when the function was defined.
    monkeypatch.setitem(sb._run_batch_job.__kwdefaults__, "now", lambda: next(stamps))

    report = _run(path, tmp_path)

    remote = report["environment"]["remote"]
    assert remote["elapsed_seconds"] == 27
    assert [remote[field] is not None for field in _CLIENT_FIELDS] == [True] * 4
    waited = _seconds(remote["client_collected_at"]) - _seconds(
        remote["client_submitted_at"]
    )
    assert waited == 704
    block = remote["instance_time"]
    assert block["estimated_instance_seconds"] == 90
    assert block["status"] == "complete"
    assert block["source"] == "fleet_completion_record"
    assert block["basis"] == "launch_request_to_last_worker_status"
    assert [a["estimated_instance_seconds"] for a in block["attempts"]] == [90]
    assert block["estimated_cost"] == {
        "status": "complete",
        "amount": 0.01,
        "known_amount": 0.01,
        "currency": "USD",
    }
    # No launch time, termination time or billed second is claimed.
    assert not {"launched_at", "terminated_at", "billed_seconds"} & block.keys()
    assert set(block["attempts"][0]) == {
        "launch_requested_at",
        "status",
        "reason",
        "estimated_instance_seconds",
        "instances",
        "outcome",
        "estimated_cost_usd",
    }
    # One launch, one ledger read, and the verdict is the simulation's.
    assert len(_launches(runner)) == 1
    assert ledger.reads == [remote["job_id"]]
    assert [corner["status"] for corner in report["corners"]] == ["pass"]


def test_no_fleet_identifier_reaches_the_report(tmp_path, monkeypatch):
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=90, cost="0.0100")
    _, path = _single_job(tmp_path, monkeypatch, ledger)

    text = json.dumps(_run(path, tmp_path))

    assert "instance_time" in text
    for private in (*PRIVATE_VALUES, FAKE_BUCKET, "availability_zone", "ami_id"):
        assert private not in text
    assert '"instance_id"' not in text


def test_a_record_not_written_yet_is_unknown_and_a_later_attach_reports_it(
    tmp_path, monkeypatch
):
    """Reconciliation closes the launch after the client has collected. The
    first report says unknown; ``--attach`` reads the ledger again."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, closed=False)
    runner, path = _single_job(tmp_path, monkeypatch, ledger)

    first = _run(path, tmp_path)

    remote = first["environment"]["remote"]
    job_id = remote["job_id"]
    assert remote["instance_time"]["status"] == "unknown"
    assert remote["instance_time"]["reason"] == "completion_record_pending"
    assert remote["instance_time"]["estimated_instance_seconds"] is None
    assert remote["instance_time"]["estimated_cost"]["amount"] is None

    ledger.objects.pop(job_id)
    ledger.launch(job_id, wall=90, cost="0.0100")
    launches = len(_launches(runner))
    second = _run(path, tmp_path, attach_job_id=job_id)

    block = second["environment"]["remote"]["instance_time"]
    assert block["estimated_instance_seconds"] == 90
    assert block["estimated_cost"]["amount"] == 0.01
    assert len(_launches(runner)) == launches  # the attach launched nothing
    assert [c["status"] for c in second["corners"]] == [
        c["status"] for c in first["corners"]
    ]


def test_a_job_the_client_gave_up_on_is_not_a_finished_total(tmp_path, monkeypatch):
    """A poll timeout leaves the job running. Its closed attempt is a
    subtotal, and the corner keeps the timeout it was given."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(
        job_id, wall=30, outcome="interrupted"
    )
    runner = _FakeRunner()
    runner.default = fake_completed(_status("running"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _serve(monkeypatch, ledger)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"]["poll_timeout_s"] = 0.01

    report = _run(_write_request(tmp_path, request), tmp_path)

    remote = report["environment"]["remote"]
    assert remote["state"] == "running"
    assert remote["instance_time"]["status"] == "partial"
    assert remote["instance_time"]["reason"] == "job_not_terminal"
    assert remote["instance_time"]["estimated_instance_seconds"] is None
    assert remote["instance_time"]["known_instance_seconds"] == 30
    codes = [d["code"] for d in report["corners"][0]["diagnostics"]]
    assert codes == ["batch_poll_timeout"]


# --------------------------------------------------------------------------- #
# A ledger that cannot be read
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "answer",
    [
        fake_completed(
            returncode=1,
            stderr=f"fatal error: AccessDenied on s3://{FAKE_BUCKET}/_records/",
        ),
        subprocess.TimeoutExpired(["aws"], 30.0),
        OSError("aws: command not found"),
        RuntimeError("a transport that raises anything at all"),
    ],
    ids=["denied", "timeout", "not-spawned", "raises"],
)
def test_an_unreadable_ledger_changes_nothing_but_the_time(
    tmp_path, monkeypatch, answer
):
    (tmp_path / "readable").mkdir()
    (tmp_path / "broken").mkdir()
    ledger = FleetLedger()
    _, path = _single_job(tmp_path / "readable", monkeypatch, ledger)
    readable = _run(path, tmp_path / "readable")

    broken = FleetLedger()
    broken.populate = lambda job_id: broken.answers.setdefault(job_id, answer)
    runner, path = _single_job(tmp_path / "broken", monkeypatch, broken)
    report = _run(path, tmp_path / "broken")

    block = report["environment"]["remote"]["instance_time"]
    assert block["status"] == "unknown"
    assert block["reason"] == "ledger_unreadable"
    assert block["estimated_instance_seconds"] is None
    assert block["attempts"] is None
    assert FAKE_BUCKET not in json.dumps(report)
    assert len(broken.reads) == 1  # asked once, never retried
    assert len(_launches(runner)) == 1
    for field in ("status", "corner_count", "passed", "failed", "errored"):
        assert report.get(field) == readable.get(field)
    assert [c["status"] for c in report["corners"]] == ["pass"]


def test_a_ledger_read_asks_only_for_the_jobs_own_records(tmp_path, monkeypatch):
    ledger = FleetLedger()
    seen: list[tuple[list[str], float]] = []
    runner, path = _single_job(tmp_path, monkeypatch, ledger)
    inner = sb._run_subprocess

    def spy(argv, timeout_s):
        if FleetLedger.job_of(argv) is not None:
            seen.append((list(argv), timeout_s))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", spy)

    report = _run(path, tmp_path)

    job_id = report["environment"]["remote"]["job_id"]
    ((argv, timeout_s),) = seen
    source = argv[argv.index("sync") + 1]
    assert source == f"s3://{FAKE_BUCKET}/_records/{job_id}/"
    assert argv[argv.index("sync") + 3 :] == list(instance_time._FILTER)
    # Not the shape of an upload or of an output collection.
    assert "cp" not in argv and "--recursive" not in argv
    assert ("--exclude", "*") == tuple(argv[argv.index("--exclude") :][:2])
    assert timeout_s == instance_time._READ_TIMEOUT_S
    # The job left no launch record the fake knows of: unknown, not free.
    block = report["environment"]["remote"]["instance_time"]
    assert (block["status"], block["reason"]) == ("unknown", "no_launch_record")


# --------------------------------------------------------------------------- #
# A split run
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("via", ["cap", "hosts"])
def test_split_corners_report_each_job_and_their_sum(tmp_path, monkeypatch, via):
    """Two attempts of 30 s and 60 s for one job and 120 s for the other,
    run side by side: 90 s and 120 s per job, 210 s for the request."""
    ledger = FleetLedger()
    runner, report = _split_jobs(
        tmp_path, monkeypatch, ledger, _relaunched_and_single(ledger), via=via
    )

    remote = report["environment"]["remote"]
    fleet = remote["fleet"]
    assert [
        entry["instance_time"]["estimated_instance_seconds"] for entry in fleet
    ] == [
        90,
        120,
    ]
    assert [len(entry["instance_time"]["attempts"]) for entry in fleet] == [2, 1]
    rollup = remote["instance_time"]
    assert rollup["status"] == "complete"
    assert rollup["estimated_instance_seconds"] == 210
    assert rollup["source"] == "fleet_completion_record"
    assert [job["job_id"] for job in rollup["jobs"]] == remote["job_ids"]
    assert [job["estimated_instance_seconds"] for job in rollup["jobs"]] == [90, 120]
    # One attempt was not priced: the time stands, the cost says partial.
    assert rollup["estimated_cost"] == {
        "status": "partial",
        "amount": None,
        "known_amount": 0.03,
        "currency": "USD",
    }
    assert sorted(ledger.reads) == sorted(remote["job_ids"])
    assert len(_launches(runner)) == 2
    assert [corner["status"] for corner in report["corners"]] == ["pass"] * 4


def test_a_lost_shard_keeps_its_position_and_the_total_stays_partial(
    tmp_path, monkeypatch
):
    ledger = FleetLedger()
    _, report = _split_jobs(
        tmp_path, monkeypatch, ledger, _relaunched_and_single(ledger), lost_shard=1
    )

    remote = report["environment"]["remote"]
    assert remote["fleet"][1] is None
    rollup = remote["instance_time"]
    assert rollup["jobs"][1] is None
    assert rollup["jobs"][0]["estimated_instance_seconds"] == 90
    assert rollup["status"] == "partial"
    assert rollup["estimated_instance_seconds"] is None
    assert rollup["known_instance_seconds"] == 90
    assert (rollup["job_count"], rollup["incomplete_jobs"]) == (2, 1)


def test_a_delayed_record_of_one_shard_makes_the_run_a_subtotal(tmp_path, monkeypatch):
    ledger = FleetLedger()

    def plan(index, job_id):
        ledger.launch(job_id, wall=120, closed=index == 0)

    _, report = _split_jobs(tmp_path, monkeypatch, ledger, plan)

    remote = report["environment"]["remote"]
    assert [e["instance_time"]["status"] for e in remote["fleet"]] == [
        "complete",
        "unknown",
    ]
    assert remote["instance_time"]["status"] == "partial"
    assert remote["instance_time"]["estimated_instance_seconds"] is None
    assert remote["instance_time"]["known_instance_seconds"] == 120


def test_a_ledger_that_hangs_is_given_up_on_for_the_whole_report(tmp_path, monkeypatch):
    """The first read times out; the other job's ledger is not asked for, so
    an unavailable ledger costs one timeout and not one per job."""
    monkeypatch.setattr(instance_time, "_READ_WORKERS", 1)
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.answers.setdefault(
        job_id, subprocess.TimeoutExpired(["aws"], 30.0)
    )
    _, report = _split_jobs(tmp_path, monkeypatch, ledger, lambda *_: None)

    remote = report["environment"]["remote"]
    assert len(ledger.reads) == 1
    assert sorted(e["instance_time"]["reason"] for e in remote["fleet"]) == [
        "ledger_read_skipped",
        "ledger_unreadable",
    ]
    assert remote["instance_time"]["status"] == "unknown"
    assert [corner["status"] for corner in report["corners"]] == ["pass"] * 4


def test_a_spent_read_budget_reads_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(instance_time, "_READ_BUDGET_S", 0.0)
    ledger = FleetLedger()
    _, report = _split_jobs(
        tmp_path, monkeypatch, ledger, _relaunched_and_single(ledger)
    )

    remote = report["environment"]["remote"]
    assert ledger.reads == []
    assert {e["instance_time"]["reason"] for e in remote["fleet"]} == {
        "ledger_read_skipped"
    }
    assert remote["instance_time"]["estimated_instance_seconds"] is None


# --------------------------------------------------------------------------- #
# --resume
# --------------------------------------------------------------------------- #


def test_a_resume_reads_the_jobs_it_followed_and_a_replay_reads_none(
    tmp_path, monkeypatch
):
    """Three jobs, one of which fails and is replaced. The resume reads the
    ledger of the job it dispatched and of no job an earlier invocation
    finished. Its total still covers the run: four jobs of 60 s, from the
    readings the run kept. Reporting the finished run again re-emits what the
    run recorded: no read, no fleet configuration, the same report."""
    ledger = FleetLedger()
    ledger.populate = lambda job_id: ledger.launch(job_id, wall=60, cost="0.0100")
    runner, run, _, _ = _harvest_run_fixture(
        tmp_path,
        monkeypatch,
        fail_second_shard=True,
        supplies=(1.6, 1.8, 2.0),
        hosts=3,
    )
    _serve(monkeypatch, ledger)

    first = run(resume=True)
    assert first["environment"]["remote"]["instance_time"]["job_count"] == 3
    earlier = sorted(ledger.reads)
    second = run(resume=True)

    remote = second["environment"]["remote"]
    (new,) = remote["fleet"]
    assert len(earlier) == 3 and sorted(ledger.reads) == sorted(
        [*earlier, new["job_id"]]
    )
    total = remote["instance_time"]
    assert (total["status"], total["estimated_instance_seconds"]) == ("complete", 240)
    assert total["estimated_cost"]["amount"] == 0.04
    assert (total["job_count"], total["incomplete_jobs"]) == (4, 0)
    # The listed jobs keep their positions; the run's other jobs follow them.
    assert total["jobs"][0]["job_id"] == new["job_id"]
    assert sorted(job["job_id"] for job in total["jobs"][1:]) == earlier
    assert new["instance_time"]["estimated_instance_seconds"] == 60
    # Every job of the run keeps the reading of the invocation that followed it.
    listed = remote["run"]["jobs"]
    assert len(listed) == 4 and "instance_time" not in remote["run"]
    assert all(j["instance_time"]["estimated_instance_seconds"] == 60 for j in listed)

    launched, read = len(_launches(runner)), list(ledger.reads)
    monkeypatch.setattr(
        sb,
        "resolve_batch_config",
        lambda *a, **kw: pytest.fail("a replay resolved the fleet configuration"),
    )
    third = run(resume=True)  # reports the finished run again

    assert len(_launches(runner)) == launched and ledger.reads == read
    assert third["environment"]["remote"] == remote
