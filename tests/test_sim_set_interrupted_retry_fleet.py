"""``klt sim --batch-set --retry-interrupted`` through the real ``run_sim`` and
a fake fleet (issue #9310): a member whose job the fleet's poll reports
``batch_job_interrupted`` is resumed by the set itself, and the pre-flag
behaviour -- a terminal member that a manual ``--resume`` still recovers --
is intact. Split from ``tests/test_sim_set_interrupted_retry.py`` (the
scripted-``run`` unit tests) to keep both files small."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.sim_batch_contract import BATCH_JOB_INTERRUPTED_CODE
from test_sim_batch_fleet_status import inventory
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    write_request,
)
from test_sim_set_stall_retry import _fleet_job_store, _shards

SET_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "sim-set-report.schema.json"
)


class _ReclaimingFleet(_FakeFleet):
    """The fleet reclaims the Spot instance of the first job it accepts: its
    poll reports ``batch_job_interrupted`` the way the real ``poll_status``
    does once the grace has run out. Every other job runs to ``done``."""

    def __init__(self, status: dict) -> None:
        super().__init__(status)
        self.reclaimed: str | None = None

    def submit(self, config, job_id, spec, **kwargs):
        super().submit(config, job_id, spec, **kwargs)
        if self.reclaimed is None:
            self.reclaimed = job_id

    def poll(self, config, job_id, **kwargs):
        if job_id == self.reclaimed:
            raise sb.BatchJobInterrupted(
                f"job {job_id} stayed 'interrupted' (Spot reclaimed) for 1820s, "
                "past batch.interrupted_grace_s=1800s; to recover, re-run the "
                "same request with the same -o and --resume",
                interrupted_s=1820.0,
            )
        return super().poll(config, job_id, **kwargs)


def _deck_set(tmp_path: Path, count: int) -> list[str]:
    """Deck-list members that poll without pausing."""
    paths = []
    for i in range(count):
        request = batch_deck_request(tmp_path)
        request["batch"]["poll_interval_s"] = 0.0
        paths.append(str(write_request(tmp_path, request, name=f"req{i}.json")))
    return paths


def _codes(report_path: str) -> set[str]:
    on_disk = json.loads(Path(report_path).read_text())
    return {d["code"] for u in on_disk["units"] for d in u["diagnostics"]}


def test_a_reclaimed_member_is_resumed_through_the_real_run_sim(tmp_path, monkeypatch):
    """The first member's job reports ``batch_job_interrupted``; the set's
    resume submits its replacement through ``run_sim(resume=True)``, which
    finishes, while the sibling runs once. The real resume path is what the
    retry call must satisfy: no ``--attach`` kwarg may ride along."""
    fleet = install_fake_batch(
        monkeypatch, _ReclaimingFleet({"state": "done", "exit_code": "0"})
    )
    paths = _deck_set(tmp_path, 2)

    # One member in flight, so the first member's job is the one reclaimed.
    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        max_in_flight=1,
        retry_interrupted=1,
        sleep=lambda s: None,
    )

    first, sibling = report["requests"]
    assert report["status"] == "pass"
    assert first["status"] == "pass" and first["interrupted_retries"] == 1
    assert sibling["status"] == "pass" and "interrupted_retries" not in sibling
    assert json.loads(Path(first["report"]).read_text())["status"] == "pass"
    # Three jobs in all: the reclaimed one, its replacement and the sibling's.
    assert set(fleet.specs) == {fleet.reclaimed, first["job_id"], sibling["job_id"]}
    assert first["job_id"] != fleet.reclaimed
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


def test_without_the_flag_the_member_ends_interrupted_and_a_manual_resume_recovers(
    tmp_path, monkeypatch
):
    """The pre-flag behaviour is intact: the member ends ``error`` with its
    ``batch_job_interrupted`` report on disk, and the documented recovery --
    re-run the same set with the same ``-o`` and ``--resume`` -- finishes it."""
    install_fake_batch(
        monkeypatch, _ReclaimingFleet({"state": "done", "exit_code": "0"})
    )
    paths = _deck_set(tmp_path, 1)
    out = tmp_path / "out"

    report = sim_set.run_sim_set(paths, outdir=str(out))

    (entry,) = report["requests"]
    assert report["status"] == "error"
    assert entry["status"] == "error" and entry["exit_code"] == 4
    assert "interrupted_retries" not in entry
    assert _codes(entry["report"]) == {BATCH_JOB_INTERRUPTED_CODE}
    resumed = sim_set.run_sim_set(paths, outdir=str(out), resume=True)
    assert resumed["status"] == "pass"
    assert "interrupted_retries" not in resumed["requests"][0]


def test_a_reclaimed_corner_member_is_resumed_through_the_real_run_sim(
    tmp_path, monkeypatch, capsys
):
    """The corner path resumes through the submit receipt: the retry
    re-attaches to the reclaimed job for the short resume grace, then submits
    its replacement once. The set's ``resume=True`` must satisfy the real
    ``run_sim`` resume, which refuses nothing here."""
    from helpers.subprocess_fakes import fake_completed
    from test_sim_batch import (
        _batch_request,
        _FakeRunner,
        _install_fake_batch_transport,
        _sim_report,
        _status,
        _write_body,
    )

    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.01)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    # The worker reports the request's own corner: a resume maps each corner
    # back to its point, where a mismatched id is refused.
    runner.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    paths = []
    for i in range(2):
        request = _batch_request(tmp_path)
        request["batch"]["interrupted_grace_s"] = 0.05
        path = tmp_path / f"req{i}.json"
        path.write_text(json.dumps(request))
        paths.append(str(path))
    stuck: set[str] = set()
    real_read = sb._read_status

    def read(config, job_id, run):
        if not stuck:
            stuck.add(job_id)  # the fleet reclaims the first job it accepts
        if job_id in stuck:
            return {"state": "interrupted"}
        return real_read(config, job_id, run)

    monkeypatch.setattr(sb, "_read_status", read)
    launches_before = len(runner.argvs_matching("launch"))

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        max_in_flight=1,
        retry_interrupted=1,
        sleep=lambda s: None,
    )

    (reclaimed,) = stuck
    first, sibling = report["requests"]
    # The fake worker's report carries no measurement, so a finished member
    # reads ``not_checked`` -- what matters is that the resumed member reads
    # exactly like its sibling, which ran once.
    assert first["status"] == sibling["status"] != "error"
    assert first["interrupted_retries"] == 1
    assert first["job_id"] != reclaimed  # the replacement job's report
    assert reclaimed in {shard["job_id"] for shard in first["shards"]}
    assert "interrupted_retries" not in sibling
    # Three launches: the reclaimed job, its replacement, the sibling's.
    assert len(runner.argvs_matching("launch")) == launches_before + 3
    err = capsys.readouterr().err
    assert f"--resume re-attaching to batch job {reclaimed}" in err
    assert (
        f"klt sim: {paths[0]}: job interrupted (Spot reclaimed); resuming member "
        "(retry 1 of 1) in 5s"
    ) in err


@pytest.mark.parametrize(
    ("manual_resume", "prior_state", "prior_code"),
    [
        (False, "interrupted", BATCH_JOB_INTERRUPTED_CODE),
        (True, "interrupted", BATCH_JOB_INTERRUPTED_CODE),
        (True, "failed", "batch_job_failed"),
    ],
    ids=["automatic", "manual", "failed-receipt"],
)
def test_capacity_retry_after_corner_resume(
    tmp_path, monkeypatch, manual_resume, prior_state, prior_code
):
    """A resumed job's capacity refusal can be retried with its old history intact."""
    from test_sim_batch import (
        _CAPACITY_REFUSAL,
        _batch_request,
        _FakeRunner,
        _install_fake_batch_transport,
        _sim_report,
        _status,
        _write_body,
    )

    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.01)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    _fleet_job_store(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"]["interrupted_grace_s"] = 0.05
    path = write_request(tmp_path, request)
    jobs = []

    def transport(argv, timeout):
        if "launch" in argv and "--apply" in argv:
            jobs.append(argv[3])
            if len(jobs) == 2:
                runner.calls.append(list(argv))
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if jobs and argv[-2].endswith(f"/{jobs[0]}/status.json"):
            return fake_completed(_status(prior_state, exit_code="1"))
        if len(jobs) >= 2 and argv[-2].endswith(f"/{jobs[1]}/status.json"):
            return fake_completed('{"state":"pending"}')
        return runner(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    options = {
        "outdir": str(tmp_path / "out"),
        "capacity_retries": 1,
        "sleep": lambda _: None,
    }
    paths = [str(path)]
    if manual_resume:
        prior = sim_set.run_sim_set(paths, **options)["requests"][0]
        assert prior["status"] == "error"
        assert prior["job_ids"] == jobs and len(jobs) == 1
        assert _shards(prior) == {jobs[0]: prior_state}
        report = json.loads(Path(prior["report"]).read_text())
        assert {
            d["code"] for corner in report["corners"] for d in corner["diagnostics"]
        } == {prior_code}
        result = sim_set.run_sim_set(paths, resume=True, **options)
    else:
        result = sim_set.run_sim_set(paths, retry_interrupted=1, **options)
    (entry,) = result["requests"]
    previous, refused, fresh = jobs
    (cancel,) = runner.argvs_matching("cancel")
    assert cancel[2] == refused
    assert runner.calls.index(cancel) < runner.calls.index(
        runner.argvs_matching("launch", "--apply")[-1]
    )
    assert entry["status"] == "not_checked" and entry["error"] is None
    assert entry["job_ids"] == [fresh]
    assert entry["capacity_retries"] == 1
    assert entry.get("interrupted_retries", 0) == (0 if manual_resume else 1)
    assert _shards(entry) == {
        previous: prior_state,
        refused: "cancelled",
        fresh: "done",
    }


def _record_launch(jobs: list[str], job_id: str) -> None:
    """Record a launch; the second one (the replacement) outlasts the budget."""
    jobs.append(job_id)
    if len(jobs) == 2:
        # Outlast the budget for real (``time.sleep`` is faked here).
        threading.Event().wait(0.2)


@pytest.mark.parametrize(
    ("status_present", "capacity_retries"),
    [(True, 1), (False, 1), (False, 0)],
    ids=["pending", "missing", "missing-retries-disabled"],
)
def test_capacity_retry_after_resuming_queued_corner(
    tmp_path, monkeypatch, status_present, capacity_retries
):
    """A verified receipt identifies the queued job even before its first status."""
    from test_sim_batch import (
        _batch_request,
        _FakeRunner,
        _install_fake_batch_transport,
        _sim_report,
        _status,
        _write_body,
    )

    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    # The launch budget runs on a clock that moves only while the first job is
    # polled unlaunched, so no other job can outlive it. On the wall clock, a
    # replacement launch over 0.05s closed the member as not launched.
    now = [0.0]

    class ClockedTracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory):
            super().__init__(lambda: now[0], inventory=inventory)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", ClockedTracker)
    _write_body(tmp_path)
    _fleet_job_store(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=0.25, poll_interval_s=0.01)
    path = write_request(tmp_path, request)
    jobs = []
    cancelled = set()

    def transport(argv, timeout):
        if "launch" in argv and "--apply" in argv:
            _record_launch(jobs, argv[3])
        if argv[1] == "cancel-queued":
            cancelled.add(argv[2])
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if jobs and argv[-2].endswith(f"/{jobs[0]}/status.json"):
            if jobs[0] in cancelled:
                return fake_completed(_status("cancelled"))
            now[0] += 0.1
            if status_present:
                return fake_completed('{"state":"pending"}')
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return runner(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    out = str(tmp_path / "out")
    paths = [str(path)]
    initial = sim_set.run_sim_set(paths, outdir=out)["requests"][0]
    (queued,) = jobs
    assert initial["status"] == "error"
    assert initial["job_ids"] == [queued]

    resumed = sim_set.run_sim_set(
        paths,
        outdir=out,
        resume=True,
        capacity_wait_s=0.05,
        capacity_retries=capacity_retries,
        sleep=lambda _: None,
    )
    (entry,) = resumed["requests"]
    if not capacity_retries:
        assert entry["status"] == "error"
        assert "capacity_retries" not in entry
        assert jobs == [queued]
        assert runner.argvs_matching("cancel") == []
        return
    assert entry["status"] == "not_checked" and entry["error"] is None
    assert entry["capacity_retries"] == 1
    _, fresh = jobs
    (cancel,) = runner.argvs_matching("cancel")
    assert cancel[2] == queued
    assert runner.calls.index(cancel) < runner.calls.index(
        runner.argvs_matching("launch", "--apply")[-1]
    )
    assert entry["job_ids"] == [fresh]
    assert _shards(entry) == {queued: "cancelled", fresh: "done"}
