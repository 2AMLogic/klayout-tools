"""What follows a ``klt sim`` batch launch deadline (issue #12243): the error
path of a refused shard, a resumed job's whole admission check, a second reply
that conflicts with a 404, and the provider text a message may repeat.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_attach_probe as attach_probe
from klayout_tools import sim_batch_image, sim_batch_launch_record, sim_batch_transport
from klayout_tools import sim_batch_launch_bounds as bounds
from klayout_tools.sim_batch_launch_seen import lost_shard_error
from klayout_tools.sim_batch_runner_version import RecoveryPreflight
from klayout_tools.sim_errors import SimError
from test_sim_batch import (
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _fleet

# Taken at import: an autouse fixture stubs the pointer read in every test.
_READ_POINTER = sim_batch_image.read_batch_runner_pointer
_NOT_FOUND = (
    "fatal error: An error occurred (404) when calling the HeadObject operation"
)
_DENIED = "fatal error: An error occurred (AccessDenied) when calling GetObject"
_TRANSIENT = (
    "aws: [ERROR]: Error when retrieving credentials from Ec2InstanceMetadata: "
    "timed out"
)


def _is_status_read(argv: list[str]) -> bool:
    return " ".join(argv).endswith("/status.json -")


def test_a_refused_shard_returns_its_refusal_without_a_status_probe(
    tmp_path, monkeypatch
):
    """Refused at t=59 of a 60 s wait, with a store that then stops answering."""
    clock = _FakeClock()
    refused: list[str] = []
    probes: list[float] = []

    def stall_after_the_refusal(runner):
        def run(argv, timeout_s):
            if "--apply" in argv and not refused:
                refused.append(argv[argv.index("--job") + 1])
                clock.sleep(59)
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
            if refused and _is_status_read(argv) and refused[0] in argv[-2]:
                probes.append(timeout_s)
                clock.sleep(timeout_s)
                raise subprocess.TimeoutExpired(argv, timeout_s)
            return runner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", run)

    _, _, (corners, _, _) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=2,
        wait_s=60,
        clock=clock,
        setup=stall_after_the_refusal,
    )

    assert probes == []
    assert clock.now < 70
    [message] = [d["message"] for c in corners for d in c.get("diagnostics", ())]
    assert "batch_no_capacity" in message
    assert f"[remote job {refused[0]}: not launched]" in message


def test_the_probe_after_an_unknown_launch_is_short_under_a_wait(tmp_path, monkeypatch):
    reads: list[float] = []

    def run(argv, timeout_s):
        reads.append(timeout_s)
        return fake_completed(json.dumps({"state": "running"}))

    monkeypatch.setattr(sb, "_run_subprocess", run)
    config = _config(tmp_path, capacity_wait_s=60.0)
    lost = sb.BatchError("no answer", code="batch_launch_unknown")

    error = lost_shard_error(lost, config, "job-a", None, 0)

    assert reads and max(reads) <= 10.0
    assert "[remote job job-a: running]" in str(error)


def _resumed(tmp_path, config, runner, clock):
    """One retained shard job's admission, as ``--resume`` runs it."""
    job = attach_probe.UnlaunchedJob(
        config,
        "job-a",
        runner,
        confirm_queued=False,
        record=(
            str(tmp_path / "receipt.json"),
            (sb._ShardManifest(str(tmp_path / "shards.json"), "digest", 1), 0),
        ),
        notify=lambda state: None,
        client_abort=None,
    )
    kwargs = {"monotonic": clock.monotonic}
    return job, kwargs


def test_the_runner_pointer_reads_share_the_admission_deadline(tmp_path, monkeypatch):
    clock = _FakeClock()
    pointer_reads: list[float] = []

    def run(argv, timeout_s):
        if "get-object" in argv:
            pointer_reads.append(timeout_s)
            clock.sleep(timeout_s)
            raise subprocess.TimeoutExpired(argv, timeout_s)
        return fake_completed(returncode=1, stderr=_NOT_FOUND)

    monkeypatch.setattr(sb, "_run_subprocess", run)
    monkeypatch.setattr(sim_batch_image, "read_batch_runner_pointer", _READ_POINTER)
    config = _config(tmp_path, capacity_wait_s=1.0, image_pointer_timeout_s=30.0)
    preflight = RecoveryPreflight(_batch_request(tmp_path), config)
    job, kwargs = _resumed(tmp_path, config, run, clock)

    with pytest.raises(sb.BatchError) as err:
        job.admit(preflight.admit, kwargs)

    assert err.value.code == "batch_launch_budget_expired"
    assert pointer_reads == [1.0]  # no second read once the wait has run out
    assert clock.now == 1.0
    # A check cut short is not the fleet's answer: the next shard reads again.
    assert not preflight._checked


def test_waiting_for_the_shared_preflight_ends_at_the_deadline(tmp_path):
    config = _config(tmp_path, capacity_wait_s=0.05)
    preflight = RecoveryPreflight(_batch_request(tmp_path), config)
    job, kwargs = _resumed(
        tmp_path,
        config,
        lambda argv, timeout_s: fake_completed(returncode=1, stderr=_NOT_FOUND),
        _FakeClock(),
    )

    with preflight._lock:  # another shard's check is still running
        with pytest.raises(sb.BatchError) as err:
            job.admit(preflight.admit, kwargs)

    assert err.value.code == "batch_launch_budget_expired"


@pytest.mark.parametrize("entry", ["admit", "recheck"])
def test_a_credential_backoff_cannot_outlast_the_admission_deadline(
    tmp_path, monkeypatch, entry
):
    clock = _FakeClock()
    monkeypatch.setattr(sim_batch_transport, "sleep", clock.sleep)

    def run(argv, timeout_s):
        clock.sleep(0.04)
        return fake_completed(returncode=255, stderr=_TRANSIENT)

    config = _config(tmp_path, capacity_wait_s=0.05)
    job, kwargs = _resumed(tmp_path, config, run, clock)

    with pytest.raises(sb.BatchError) as err:
        if entry == "admit":
            job.admit(None, kwargs)
        else:  # the recheck ahead of a later launch command
            held = bounds.LaunchBounds(config, "job-a", clock.monotonic)
            with bounds.admitting(held):
                job.confirm_unstarted()

    assert err.value.code == "batch_launch_budget_expired"
    assert clock.now == pytest.approx(0.04)


@pytest.mark.parametrize("sharded", [False, True], ids=["job", "shard"])
def test_an_unreadable_admission_read_repeats_no_provider_text(tmp_path, sharded):
    stderr = (
        "fatal error: An error occurred (SlowDown) when calling the GetObject "
        "operation: https://example.invalid/x?X-Amz-Signature=SECRETMARKER"
    )

    with pytest.raises(sb.BatchError) as err:
        attach_probe._attached_job_started(
            _config(tmp_path),
            "job-a",
            lambda argv, timeout_s: fake_completed(returncode=1, stderr=stderr),
            confirm_queued=False,
            sharded=sharded,
            on_entry=True,
        )

    assert err.value.code == sim_batch_launch_record.STATUS_UNREADABLE_CODE
    message = str(err.value)
    assert "SECRETMARKER" not in message and "https://" not in message
    assert "job-a" in message and "(exit 1, AWS error SlowDown)" in message


_NOW = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
_OLD_JOB = json.dumps({"LastModified": "2026-11-11T10:00:00+00:00"})


def _status_of(tmp_path, monkeypatch, confirmation, head):
    runner = _FakeRunner()
    runner.queue("status.json", fake_completed(returncode=1, stderr=_NOT_FOUND))
    runner.queue("status.json", confirmation)
    runner.queue("head-object", head)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    return sba.read_job_status(_batch_request(tmp_path), "klt-sim-deadbeef", now=_NOW)


def test_a_head_404_beside_another_error_is_not_a_missing_job(tmp_path, monkeypatch):
    head = fake_completed(returncode=254, stderr=f"{_NOT_FOUND}\n{_DENIED}")

    with pytest.raises(SimError) as err:
        _status_of(tmp_path, monkeypatch, fake_completed("{}"), head)

    assert err.value.code != sba.BATCH_JOB_NOT_FOUND_CODE
    assert "AccessDenied" in str(err.value)


@pytest.mark.parametrize(
    "confirmation",
    [
        fake_completed(returncode=1, stderr=f"{_NOT_FOUND}\n{_DENIED}"),
        fake_completed('{"state": null}'),
        fake_completed('{"state": ""}'),
        fake_completed("{}"),
        fake_completed(returncode=255, stderr="Unable to locate credentials"),
    ],
    ids=["conflicting", "null-state", "empty-state", "no-state", "credentials"],
)
def test_an_inconclusive_confirmation_withholds_never_started(
    tmp_path, monkeypatch, confirmation
):
    status = _status_of(tmp_path, monkeypatch, confirmation, fake_completed(_OLD_JOB))

    assert status["state"] == "pending"
    assert "never_started" not in status
