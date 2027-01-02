"""A late partial report keeps every job its caller must still recover (#12638)."""

import json
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from klayout_tools import sim, sim_batch_capacity_retry, sim_set, sim_set_runtime
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_errors import ShardDispatchClosed
from klayout_tools.sim_set_stall import reconcile_stall
from test_sim_batch import _fake_report, _write_set
from test_sim_batch_set_forwarding import _patch_set_run
from test_sim_set_interrupted_retry import _interrupted, _report
from test_sim_set_partial_capacity_retry import _corner_fleet
from test_sim_set_shard_grace import _FakeClock
from test_sim_set_stall_retry import (
    BUDGET_S,
    SET_SCHEMA_PATH,
    _Cancel,
    _fast_scan,
    _shards,
    queued_probe,  # noqa: F401 (pytest fixture)
)
from test_sim_set_unsupported_withdrawal import _UnsupportedCancel


class _LateSet:
    """Two members: the real scan closes the first at ``stall``, and the sibling
    keeps the set open until the first one's worker has exited."""

    def __init__(self, tmp_path, monkeypatch, paths, member, budget_s=BUDGET_S):
        self.out = tmp_path / "out"
        self.budget_s = budget_s
        self.paths = paths
        self.clock = _FakeClock()
        self.abandoned = threading.Event()
        self.started = threading.Event()
        self.member = member
        finish = sim_set_runtime._MemberScheduler._finish

        def observe_finish(scheduler, index, code, message):
            finish(scheduler, index, code, message)
            if index == 0 and code == sim_set.NOT_LAUNCHED_CODE:
                self.abandoned.set()

        _fast_scan(monkeypatch, self.clock)
        monkeypatch.setattr(sim_set_runtime._MemberScheduler, "_finish", observe_finish)
        _patch_set_run(monkeypatch, self._run_member)

    def _run_member(self, path, **kwargs):
        if path == self.paths[0]:
            self.worker = threading.current_thread()
            self.started.set()
            return self.member(path, **kwargs)
        assert self.started.wait(10)
        self.worker.join(30)
        assert not self.worker.is_alive()
        return _fake_report(job_id="sibling")

    def stall(self):
        self.clock.now += 2 * self.budget_s
        assert self.abandoned.wait(10)

    def run(self, *flags):
        report = self.out / "set.json"
        code = main(
            [
                "sim", "--batch-set", *self.paths, "-o", str(self.out),
                "--wait-for-capacity", str(self.budget_s), "--report-out", str(report),
                *flags,
            ]
        )  # fmt: skip
        assert self.abandoned.is_set()
        envelope = json.loads(report.read_text())
        jsonschema.validate(envelope, json.loads(SET_SCHEMA_PATH.read_text()))
        first, sibling = envelope["requests"]
        assert sibling["status"] == "pass", sibling
        assert code == first["exit_code"]
        manifest = json.loads((self.out / sim_set.MANIFEST_FILENAME).read_text())
        row = manifest["requests"][0]
        assert row["job_ids"] == first["job_ids"] and row["job_id"] == first["job_id"]
        return envelope, first, row


@pytest.mark.parametrize("flags", [("--capacity-retries", "0"), ()], ids=["0", "unset"])
@pytest.mark.parametrize("budget_s", [BUDGET_S, 600], ids=["spent", "barred"])
def test_late_mixed_shards_keep_the_refusal_and_the_queued_job(
    tmp_path, monkeypatch, capsys, flags, budget_s
):
    """One shard finished; the fleet refuses the other after the stall. The
    report has no ``fleet[]`` block for the refused one. Neither the member's
    own default retry passes (launch budget spent) nor the launch's next
    attempt (budget left, barred by the closure) may hide the refusal."""
    path, submitted, jobs, cancelled = _corner_fleet(tmp_path, monkeypatch, retries=1)
    sibling = shutil.copy(path, tmp_path / "sibling.json")
    paths = [str(path), str(sibling)]
    late = _LateSet(tmp_path, monkeypatch, paths, sim.run_sim, budget_s)
    fleet = sb._run_subprocess

    def transport(argv, timeout):
        if argv[1] == "launch" and "--apply" in argv and jobs:
            late.stall()
            threading.Event().wait(BUDGET_S)  # the fleet fake patches time.sleep
        return fleet(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    envelope, entry, row = late.run(*flags)
    done, queued = jobs
    assert not cancelled
    assert entry["error"] is None and entry["exit_code"] == 4, entry
    assert entry["job_ids"] == [done, queued] and entry["job_id"] is None
    assert _shards(entry) == {done: "done", queued: "pending"}
    assert entry["refused_codes"] == ["batch_no_capacity"]
    assert envelope["refused_codes"] == ["batch_no_capacity"]
    assert "error_code" not in row
    finished, refused = json.loads(Path(entry["report"]).read_text())["corners"]
    assert [finished["corner_id"]] == submitted[done] and not finished["diagnostics"]
    cause = "batch_no_capacity" if budget_s == BUDGET_S else None
    assert refused["diagnostics"][0].get("cause_code") == cause
    assert "capacity retry pass 1" not in capsys.readouterr().err


def test_shard_barred_during_a_retry_pass_keeps_its_refusal():
    """A relaunched shard can stall while the next one waits its turn."""

    def relaunch(points):
        if points == ["barred"]:
            raise ShardDispatchClosed("closed")
        if points == ["lost"]:
            raise sb.BatchError("transport")
        return "collected"

    fleet = SimpleNamespace(retry_shard_points=relaunch)
    shards = [["recovered"], ["barred"], ["lost"]]
    outcomes = sim_batch_capacity_retry._run_pass(fleet, shards, [0, 1, 2], 1)
    assert outcomes == {0: ("collected", None), 2: (None, "transport")}


def test_resume_barred_as_it_starts_keeps_the_interrupted_report(tmp_path, monkeypatch):
    """The set closes the member after the backoff, as the resume is admitted."""

    def member(path, **kwargs):
        observer = current_job_observer()
        for job, state in (("late", "interrupted"), ("queued", "pending")):
            observer.on_job(job)
            observer.on_state(job, state)
        return _interrupted("late")

    late = _LateSet(tmp_path, monkeypatch, _write_set(tmp_path, 2), member)
    tracker = sim_set_runtime._ShardTracker.func
    start_attempt = tracker.start_attempt

    def stall_then_start(tracker, **kwargs):
        if kwargs.get("resuming_interrupted"):
            late.stall()
        return start_attempt(tracker, **kwargs)

    monkeypatch.setattr(tracker, "start_attempt", stall_then_start)
    monkeypatch.setattr(sim_set, "CAPACITY_RETRY_BACKOFF_S", 0)
    _, entry, row = late.run("--retry-interrupted", "1")
    assert entry["error"] is None and entry["exit_code"] == 4, entry
    assert row["attempts"] == 1 and "interrupted_retries" not in entry
    assert entry["job_ids"] == ["late", "queued"] and entry["job_id"] is None
    assert json.loads(Path(entry["report"]).read_text()) == _interrupted("late")


def test_late_report_omits_cancelled_and_superseded_jobs():
    """A retry replaced both: one was withdrawn, one left queued (#12160)."""
    tracker = sim_set_runtime._ShardTracker()
    jobs = ["withdrawn", "superseded", "done", "queued"]
    for job in jobs:
        tracker.on_job(job)
    tracker.on_state("withdrawn", "cancelled")
    tracker.retire_for_retry(["withdrawn"])
    tracker.retire_for_retry(["superseded"], queued=True)
    tracker.on_state("done", "done")
    rows = [{"job_id": "done", "last_state": "done", "interrupted_observations": 0}]
    returned = {"error": None, "report": "r.json", "job_ids": ["done"], "shards": rows}
    entry = reconcile_stall("queued", {"job_ids": jobs}, returned, tracker.snapshot())
    assert entry["job_ids"] == ["done", "queued"] and entry["job_id"] is None


@pytest.mark.usefixtures("queued_probe")
@pytest.mark.parametrize(
    ("withdraw", "original_state"),
    [(_Cancel, "cancelled"), (_UnsupportedCancel, "pending")],
)
@pytest.mark.parametrize(
    ("code", "state"),
    [("batch_no_capacity", "pending"), ("batch_job_failed", "failed")],
)
def test_late_raised_error_keeps_only_the_replacement_job(
    tmp_path, monkeypatch, code, state, withdraw, original_state
):
    """The first job was withdrawn or superseded. Only its replacement belongs
    in recovery IDs if the scan closed the member before it raised (#12160)."""
    jobs = iter(["original", "replacement"])
    cancel = withdraw()

    def member(path, **kwargs):
        job_id = next(jobs)
        observer = current_job_observer()
        observer.on_job(job_id)
        if job_id == "original":
            raise sim.SimError("full", code="batch_no_capacity")
        late.stall()
        observer.on_state(job_id, state)
        raise sim.SimError("second attempt failed", code=code)

    paths = _write_set(tmp_path, 2)
    late = _LateSet(tmp_path, monkeypatch, paths, member)
    monkeypatch.setitem(sim_set.run_sim_set.__kwdefaults__, "cancel", cancel)
    monkeypatch.setitem(sim_set.run_sim_set.__kwdefaults__, "sleep", lambda _: None)
    envelope, entry, row = late.run("--capacity-retries", "1")
    assert cancel.calls == [(paths[0], "original")]
    assert entry["error"]["code"] == row["error_code"] == code
    assert envelope["refused_codes"] == [code]
    assert _shards(entry) == {"original": original_state, "replacement": state}
    assert entry["job_ids"] == ["replacement"] and entry["job_id"] == "replacement"


def test_refusal_after_the_stall_still_ends_the_unstarted_members(
    tmp_path, monkeypatch
):
    """A closed member has no retry to await. Its refused job must not hold the
    only slot forever."""
    _fast_scan(monkeypatch)
    abandoned = threading.Event()
    hold = sim_set_runtime._MemberScheduler._hold_replacement

    def observe_hold(scheduler, index):
        hold(scheduler, index)
        abandoned.set()

    def run(path, **kwargs):
        observer = current_job_observer()
        observer.on_job("refused")
        assert abandoned.wait(10)
        observer.on_awaiting_retry("refused", True)
        return _report("batch_no_capacity", "refused")

    monkeypatch.setattr(
        sim_set_runtime._MemberScheduler, "_hold_replacement", observe_hold
    )
    paths = _write_set(tmp_path, 2)
    envelope = {}

    def run_set():
        options = {"max_in_flight": 1, "capacity_wait_s": BUDGET_S}
        out = str(tmp_path / "out")
        envelope.update(sim_set.run_sim_set(paths, outdir=out, run=run, **options))

    worker = threading.Thread(target=run_set, daemon=True)
    worker.start()
    worker.join(20)
    assert not worker.is_alive(), "the set never ended"
    first, second = envelope["requests"]
    assert first["refused_codes"] == ["batch_no_capacity"] and first["report"]
    assert second["error"]["code"] == "not_launched" and second["job_ids"] == []
