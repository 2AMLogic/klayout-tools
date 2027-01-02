"""What a batch set reports about a job that kept its member's slot (#12638).

The member gave up first. The real CLI runs against a fake fleet, and the job's
state changes only after that."""

import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_set_stall import not_launched_message, refresh_held
from test_sim_batch import _CAPACITY_REFUSAL, _status, _write_request, job_id_of
from test_sim_batch import _FakeClock as _PollClock
from test_sim_batch_fleet_status import inventory
from test_sim_batch_launch_credentials import _sharded_request
from test_sim_set_partial_capacity_retry import _corner_fleet
from test_sim_set_shard_grace import _FakeClock
from test_sim_set_stall_retry import SET_SCHEMA_PATH, _fast_scan, _shards
from test_sim_set_withdrawal import _NoStatusFleet
from test_sim_set_withdrawal_races import _clocked_polls, _setup

BUDGET_S = 600
#: Status reads before the grace window ends, so that one is surely recorded.
HELD_READS = 3


class _HeldSlot:
    """Two requests and one slot. The launch of the first request's second job
    outlives the member, then ends in ``launch``. Each later status read, made
    while that job holds the slot, returns ``state``."""

    def __init__(self, tmp_path, monkeypatch, *, launch, state):
        self.out = tmp_path / "out"
        self.launch = launch
        self.state = state
        self.reads = 0
        self.blocked = threading.Event()
        self.clock = _FakeClock()
        self.abandoned = threading.Event()
        path, _, self.jobs, self.cancelled = _corner_fleet(tmp_path, monkeypatch, 0)
        self.fleet = sb._run_subprocess
        sibling = tmp_path / "sibling.json"
        sibling.write_text(json.dumps(_sharded_request(tmp_path)))
        self.paths = [str(path), str(sibling)]
        finish = sim_set_runtime._MemberScheduler._finish

        def observe_finish(scheduler, index, code, message):
            finish(scheduler, index, code, message)
            if index == 0:
                self.abandoned.set()

        _fast_scan(monkeypatch, self.clock)
        time = SimpleNamespace(monotonic=self.clock)
        monkeypatch.setattr(sim_set_runtime, "time", time)
        monkeypatch.setattr(sim_set_runtime._MemberScheduler, "_finish", observe_finish)
        monkeypatch.setattr(sb, "_run_subprocess", self._transport)

    def _transport(self, argv, timeout):
        if argv[1] == "launch" and "--apply" in argv and len(self.jobs) == 1:
            self.jobs.append(argv[3])
            self.clock.now += 2 * BUDGET_S
            assert self.abandoned.wait(10)
            return self.launch(argv, timeout)
        if argv[1:3] == ["status", "--json"] and self.state == "blocked":
            row = {"job_id": self.jobs[1], "instance_id": "i-0", "state": "running"}
            return fake_completed(json.dumps(inventory(row)))
        if argv[-2].endswith("/status.json") and job_id_of(argv[-2]) in self.jobs[1:2]:
            return self._status()
        return self.fleet(argv, timeout)

    def _status(self):
        if self.state == "blocked":
            self.clock.now += 2 * BUDGET_S  # only the blocked read is left
            assert self.blocked.wait(20)
        elif current_job_observer() is None:  # read by the slot watcher
            self.reads += 1
            if self.reads == HELD_READS:
                self.clock.now += 2 * BUDGET_S
            return fake_completed(_status(self.state))
        return fake_completed(returncode=1, stderr="NoSuchKey")

    def run(self, capsys):
        report = self.out / "set.json"
        try:
            main(
                [
                    "sim", "--batch-set", *self.paths, "-o", str(self.out),
                    "--max-in-flight", "1", "--wait-for-capacity", str(BUDGET_S),
                    "--capacity-retries", "0", "--report-out", str(report),
                    "--format", "text",
                ]
            )  # fmt: skip
        finally:
            self.blocked.set()
        envelope = json.loads(report.read_text())
        jsonschema.validate(envelope, json.loads(SET_SCHEMA_PATH.read_text()))
        manifest = json.loads((self.out / sim_set.MANIFEST_FILENAME).read_text())
        for entry, row in zip(envelope["requests"], manifest["requests"], strict=True):
            assert row["job_ids"] == entry["job_ids"]
            assert row["job_id"] == entry["job_id"]
        assert not self.cancelled
        return *envelope["requests"], capsys.readouterr().out


def _times_out(argv, timeout):
    raise subprocess.TimeoutExpired(argv, timeout)


def _refuses(argv, timeout):
    return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)


def _assert_status_check_only(job, text, *entries):
    for entry in entries:
        assert entry["error"]["code"] == "not_launched"
        message = entry["error"]["message"]
        assert f"--job-status {job}" in message
        assert "still pending" not in message and "--cancel" not in message
    assert "--cancel" not in text


@pytest.mark.parametrize("launch", [_times_out, _refuses])
@pytest.mark.parametrize("state", ["done", "cancelled", "running", "pending"])
def test_partial_report_names_the_uncollected_job_in_its_latest_state(
    tmp_path, monkeypatch, capsys, launch, state
):
    """Only a terminal state frees the slot. The finished job still has an
    output to collect, so its ID may not disappear from the report."""
    held = _HeldSlot(tmp_path, monkeypatch, launch=launch, state=state)
    first, second, text = held.run(capsys)
    collected, uncollected = held.jobs[:2]
    assert first["error"] is None and first["report"], first
    assert first["job_ids"] == [collected, uncollected] and first["job_id"] is None
    assert _shards(first) == {collected: "done", uncollected: state}
    assert f"shard {uncollected}: {state}" in text
    corners = json.loads(Path(first["report"]).read_text())["corners"]
    assert [bool(corner["diagnostics"]) for corner in corners] == [False, True]
    if state in ("done", "cancelled"):
        assert second["error"] is None and len(second["job_ids"]) == 2, second
        return
    assert len(held.jobs) == 2 and second["job_ids"] == []
    if state == "running" or launch is _times_out:
        _assert_status_check_only(uncollected, text, second)
    else:
        assert f"--cancel {uncollected}" in second["error"]["message"]


def _one_shard(held, tmp_path):
    """Make the held job its member's only one, which leaves no partial report."""
    _write_request(tmp_path, _sharded_request(tmp_path, hosts=1))
    held.jobs.append("placeholder")


@pytest.mark.parametrize(
    ("launch", "state"),
    [(_times_out, "blocked"), (_refuses, "running")],
    ids=["reconciling", "watched"],
)
def test_started_job_is_never_offered_for_cancellation(
    tmp_path, monkeypatch, capsys, launch, state
):
    """The launch timed out and the read that settles it is still blocked at set
    exit, or the fleet started a refused job that the slot watcher then saw."""
    held = _HeldSlot(tmp_path, monkeypatch, launch=launch, state=state)
    _one_shard(held, tmp_path)
    first, second, text = held.run(capsys)
    (_, job) = held.jobs  # and no replacement launched
    assert first["job_ids"] == [job] and second["job_ids"] == []
    assert _shards(first) == {job: "pending" if state == "blocked" else state}
    _assert_status_check_only(job, text, first, second)


class _TimedOutFleet(_NoStatusFleet):
    """The first job stays pending for its own member's poll and ends later."""

    def __init__(self, state):
        super().__init__()
        self.state = state

    def __call__(self, argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            first = self.argvs_matching("launch", "--apply")[0][3]
            polled = job_id_of(argv[-2]) == first and current_job_observer()
            return fake_completed(_status("pending" if polled else self.state))
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("state", ["done", "cancelled"])
def test_job_that_ends_after_an_ordinary_poll_timeout_is_shown_ended(
    tmp_path, monkeypatch, state
):
    """The member returned its report within the launch budget, so nothing was
    stalled. Its job kept the slot until the watcher read the terminal state."""
    path = _setup(tmp_path, monkeypatch, _TimedOutFleet(state), poll_timeout=0.15)
    sibling = tmp_path / "sibling.json"
    sibling.write_text(Path(path).read_text())
    _clocked_polls(monkeypatch, _PollClock())
    envelope = sim_set.run_sim_set(
        [path, str(sibling)],
        outdir=str(tmp_path / "out"),
        max_in_flight=1,
        capacity_wait_s=1.0,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    first, second = envelope["requests"]
    (job,) = first["job_ids"]
    assert first["error"] is None and first["report"], first
    assert _shards(first) == {job: state}
    assert len(_shards(second)) == 1 and job not in _shards(second)


def test_held_state_is_reported_without_freeing_the_slot():
    """A terminal state replaces it. Repeated sightings of one interruption
    count once."""
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_job("late")
    for state in ("running", "interrupted", "interrupted"):
        tracker.on_held_state("late", state)
        assert tracker.held_job() == "late"
    row = {"job_id": "late", "interrupted_observations": 1}
    assert tracker.summary(None) == [{**row, "last_state": "interrupted"}]
    tracker.on_state("late", "done")
    assert tracker.held_job() is None
    assert tracker.summary(None) == [{**row, "last_state": "done"}]


@pytest.mark.parametrize("state", ["running", None])
def test_workers_own_refusal_follows_the_slot_watcher(state):
    """The worker reported the exhausted stall itself, before the watcher read
    the job. A row known only from the report is kept."""
    tracker = sim_set_runtime._ShardTracker(clock=(clock := _FakeClock()))
    tracker.on_job("late")
    clock.now += 11
    assert tracker.expired_pending_job(10) == "late"
    message = not_launched_message("late", 10)
    only_reported = {"job_id": "other", "last_state": "unknown"}
    entry = {
        "error": {"code": "not_launched", "message": message},
        "shards": [only_reported, *tracker.summary(None)],
    }
    if state:
        tracker.on_held_state("late", state)
    refreshed = refresh_held(entry, tracker.snapshot())
    assert refreshed["shards"][0] == only_reported
    assert _shards(refreshed)["late"] == (state or "pending")
    assert ("--cancel" in refreshed["error"]["message"]) is (state is None)
    assert entry["error"]["message"] == message  # the worker's own entry
