"""A provisioner without queued-only withdrawal (#9993, #10053) and a paid
launch gated on the job's allocation evidence before every attempt."""

from __future__ import annotations

import json
import shlex
import threading
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch_reattach,
    sim_set,
    sim_set_member,
    sim_set_runtime,
)
from klayout_tools.cli import main
from klayout_tools.sim_batch_observer import (
    FleetAllocations,
    current_job_observer,
    observe_batch_jobs,
)
from klayout_tools.sim_set_tracker import _ShardTracker
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    _write_set,
)
from test_sim_batch_fleet_status import inventory
from test_sim_set_stall_retry import (
    _Cancel,
    _fleet_job_store,
    _Pass,
    _Runs,
    _shards,
    _Stall,
    queued_probe,  # noqa: F401 (pytest fixture)
)


def _launches(runner: _FakeRunner) -> list[list[str]]:
    """The paid ``launch --apply`` commands (not any argv that merely mentions
    the word, such as one under a test directory named for it)."""
    return [a for a in runner.calls if a[1] == "launch" and "--apply" in a]


#: The provisioner's argument parser answer for a verb it does not know
#: (2am ``batch-fleet-provision.sh``, ``unknown argument``, exit 2).
UNKNOWN_VERB = "unknown argument: cancel-queued (try --help)"


class _OldProvisioner(_FakeRunner):
    """Refuses the first job's launch for capacity, leaves it staged with no
    harness status, and rejects ``cancel-queued`` like a parser that never
    learned the verb. Every other job launches and finishes."""

    def __init__(self) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}
        self.refused: str | None = None

    def __call__(self, argv, timeout_s):
        if argv[1:2] == ["cancel-queued"]:
            self.calls.append(list(argv))
            return fake_completed(returncode=2, stderr=UNKNOWN_VERB)
        if "launch" in argv and "--apply" in argv:
            if self.refused is None:
                self.refused = argv[3]
            if argv[3] == self.refused:
                self.calls.append(list(argv))
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if self.refused and argv[-2].endswith(f"/{self.refused}/status.json"):
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        return super().__call__(argv, timeout_s)


def test_a_launch_refusal_keeps_its_retry_against_a_provisioner_without_the_verb(
    tmp_path, monkeypatch, capsys
):
    """On base a capacity refusal raised by the run re-submitted the member:
    two launch attempts. The unknown verb must not turn that into one."""
    runner = _OldProvisioner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(profile="fleet-west", region="us-west-2")
    path = tmp_path / "west fleet's request.json"
    path.write_text(json.dumps(request))
    _fleet_job_store(tmp_path)

    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=1,
        sleep=lambda seconds: None,
    )

    (entry,) = envelope["requests"]
    assert entry["error"] is None and entry["capacity_retries"] == 1
    assert len(_launches(runner)) == 2
    (stuck, fresh) = [shard["job_id"] for shard in entry["shards"]]
    assert stuck == runner.refused and entry["job_ids"] == [fresh]
    assert _shards(entry) == {stuck: "pending", fresh: "done"}
    # The queued-only verb was tried once; the manual cancel, which also
    # terminates a running instance, is never a substitute.
    assert len(runner.argvs_matching("cancel-queued", stuck)) == 1
    assert [argv for argv in runner.calls if argv[1:2] == ["cancel"]] == []
    err = capsys.readouterr().err
    assert (
        f"klt sim: notice: {path}: the fleet's provisioner does not support "
        f"cancel-queued (2AMLogic/klayout-tools#10053); re-submitting without "
        f"withdrawing {stuck}"
    ) in err
    # Issue #11029: the job the retry left behind is named as still live,
    # one stderr line per job id, with the command that clears it.
    (line,) = [line for line in err.splitlines() if "is still queued (pending)" in line]
    notice, command = line.split(" -- clear it with ")
    assert notice == (
        f"klt sim: notice: {path}: batch job {stuck} is still queued (pending) "
        "and may still hold a launch reservation"
    )
    assert "cancelled" not in err

    # Follow the printed command through the CLI, using the recording transport.
    argv = shlex.split(command)
    assert argv == ["klt", "sim", str(path), "--cancel", stuck]
    assert main(argv[1:]) == 0
    (cancel,) = [call for call in runner.calls if call[1:2] == ["cancel"]]
    assert cancel[2:] == [
        stuck,
        "--apply",
        "--profile",
        "fleet-west",
        "--region",
        "us-west-2",
    ]


def test_the_unknown_verb_is_its_own_error_code(tmp_path, monkeypatch):
    runner = _OldProvisioner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _fleet_job_store(tmp_path)

    with pytest.raises(sim.SimError) as raised:
        sim_set_member.cancel_stalled_job(str(path), "klt-sim-queued")

    assert raised.value.code == "batch_cancel_unsupported"
    assert UNKNOWN_VERB in str(raised.value)


class _UnsupportedCancel(_Cancel):
    """A ``cancel(path, job_id)`` answering like a provisioner without the verb."""

    def __call__(self, path: str, job_id: str) -> None:
        self.calls.append((path, job_id))
        raise sim.SimError(UNKNOWN_VERB, code="batch_cancel_unsupported")


def test_every_retry_pass_without_the_verb_re_submits_and_ignores_the_queued_job(
    tmp_path,
    capsys,
    queued_probe,  # noqa: F811
):
    paths = _write_set(tmp_path, 1)
    refused = threading.Event()
    refused.set()
    runs = _Runs(
        {
            paths[0]: [
                _Stall("job-one", refused, code="batch_concurrency_cap"),
                _Stall("job-two", refused),
                _Pass("job-fresh"),
            ]
        }
    )
    cancel = _UnsupportedCancel()

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        run=runs,
        capacity_retries=2,
        cancel=cancel,
        sleep=lambda seconds: None,
    )

    (entry,) = report["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == 2
    assert runs.calls == [paths[0]] * 3
    assert _shards(entry) == {
        "job-one": "pending",
        "job-two": "pending",
        "job-fresh": "done",
    }
    assert cancel.calls[0] == (paths[0], "job-one")
    err = capsys.readouterr().err
    assert "cancelled" not in err
    # One line per job left behind, in the order they were left.
    assert [
        line for line in err.splitlines() if "is still queued (pending)" in line
    ] == [
        f"klt sim: notice: {paths[0]}: batch job {job} is still queued (pending) "
        f"and may still hold a launch reservation -- clear it with "
        f"klt sim {paths[0]} --cancel {job}"
        for job in ("job-one", "job-two")
    ]


class _Reported:
    """One ``run`` whose queued job comes back as a capacity refusal in the
    report: the run returned, so nothing was raised."""

    def __init__(self, job_id: str, code: str, pending_s: float = 0.0) -> None:
        self.job_id = job_id
        self.code = code
        self.pending_s = pending_s

    def __call__(self) -> dict:
        observer = current_job_observer()
        observer.on_job(self.job_id)
        observer.on_state(self.job_id, "pending")
        time.sleep(self.pending_s)  # a poll timeout needs a job past its budget
        return {
            "status": "error",
            "environment": {"remote": {"job_id": self.job_id}},
            "corners": [{"diagnostics": [{"code": self.code}]}],
        }


@pytest.mark.parametrize(
    ("code", "pending_s"),
    [("batch_no_capacity", 0.0), ("batch_poll_timeout", 0.12)],
)
def test_a_returned_report_is_kept_and_its_job_left_queued_without_the_verb(
    tmp_path,
    monkeypatch,
    capsys,
    queued_probe,  # noqa: F811
    code,
    pending_s,
):
    """A report that carried a refusal was never retried before the stall
    retry: against a provisioner that cannot withdraw it, it is returned as
    before, with the queued job's ID for recovery and no failure of its own."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    paths = _write_set(tmp_path, 1)
    runs = _Runs(
        {paths[0]: [_Reported("job-queued", code, pending_s), _Pass("job-fresh")]}
    )
    cancel = _UnsupportedCancel()

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        run=runs,
        capacity_wait_s=0.05,
        capacity_retries=1,
        cancel=cancel,
        sleep=lambda seconds: None,
    )

    (entry,) = report["requests"]
    assert runs.calls == paths and cancel.calls == [(paths[0], "job-queued")]
    assert entry["status"] == "error" and entry["error"] is None
    assert entry["job_ids"] == ["job-queued"]
    assert "capacity_retries" not in entry
    err = capsys.readouterr().err
    assert "does not support cancel-queued" in err
    assert "not re-submitting job-queued" in err
    assert (
        f"klt sim: notice: {paths[0]}: batch job job-queued is still queued "
        "(pending) and may still hold a launch reservation -- clear it with "
        f"klt sim {paths[0]} --cancel job-queued"
    ) in err


def test_the_recovery_message_qualifies_the_automatic_retry():
    message = sim_set_runtime.not_launched_message("job-1", 600.0)
    assert "klt sim --cancel job-1" in message
    assert (
        "only when the fleet's provisioner supports queued-only withdrawal" in message
    )
    assert "attach" not in message.lower()


# --------------------------------------------------------------------------- #
# A paid launch consults the job's allocation evidence before every attempt.
# --------------------------------------------------------------------------- #


class _RefusedOnce(_FakeRunner):
    """No harness status for the job; its first launch is refused for capacity."""

    def __init__(self) -> None:
        super().__init__()
        self.refusals = 1

    def __call__(self, argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            self.calls.append(list(argv))
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if argv[1] == "launch" and "--apply" in argv:
            self.calls.append(list(argv))
            if self.refusals:
                self.refusals -= 1
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
            return fake_completed("")
        return super().__call__(argv, timeout_s)


def _attach_with_backoff(tmp_path: Path, *, sighted: bool):
    """Run the shared attachment path for a never-launched job whose first
    launch is refused; a sibling member's inventory lists the job's instance
    during the backoff when ``sighted``."""
    shared = FleetAllocations()
    config = _config(tmp_path, capacity_wait_s=15.0)
    job_id = "klt-sim-submitted"
    runner = _RefusedOnce()
    clock = _FakeClock()
    notes: list[str] = []

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if sighted:
            _ShardTracker(inventory=shared).on_inventory(config, {job_id})

    observer = _ShardTracker(inventory=shared).observer(
        "request.json", lambda _job: None, 1, None
    )
    with observe_batch_jobs(observer):
        outcome = sim_batch_reattach._launch_attached_if_unlaunched(
            config,
            job_id,
            runner=runner,
            now=lambda: "2026-12-20T00:00:00Z",
            notify=notes.append,
            record=(str(tmp_path / "batch-receipt.json"), None),
            launch_kwargs={"sleep": sleep, "monotonic": clock.monotonic},
        )
    return outcome, runner, notes, clock


def test_a_sibling_sighting_during_backoff_stops_the_next_paid_launch(tmp_path):
    outcome, runner, notes, clock = _attach_with_backoff(tmp_path, sighted=True)

    assert outcome == (None, None)
    assert len(_launches(runner)) == 1
    assert len(clock.sleeps) == 1
    # No second "launching": the original job is polled, never launched again.
    assert notes == ["launching", "launch_refused", "launched"]


def test_without_a_sighting_the_refused_launch_is_attempted_again(tmp_path):
    outcome, runner, notes, _ = _attach_with_backoff(tmp_path, sighted=False)

    launched_at, observed = outcome
    assert launched_at == "2026-12-20T00:00:00Z" and observed is not None
    assert len(_launches(runner)) == 2
    assert notes == ["launching", "launch_refused", "launching", "launched"]
