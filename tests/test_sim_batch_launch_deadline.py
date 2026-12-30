"""The capacity wait is a deadline over a ``klt sim`` batch launch (issue
#12243): it covers the launch gate, the launch report, every paid attempt and
the backoff between them, and an in-flight launcher is reported as it goes.

The budget cases run the injectable runner on a fake clock. The progress and
cleanup cases run a real fake provisioner and a fake ``aws``, both local shell
scripts.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from helpers.batch_launch_harness import _is_gone, _wait_for
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch
from klayout_tools import sim_batch_launch_bounds as bounds
from klayout_tools import sim_batch_launch_process as launch_process
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    FAKE_BUCKET,
    _config,
    _FakeClock,
    _FakeRunner,
)

_EXPIRED = "batch_launch_budget_expired"


class _ClockedRunner(_FakeRunner):
    """A fake fleet on the test's clock. A ``hang`` command takes its whole
    timeout and raises; a ``takes`` one answers after that many seconds."""

    def __init__(self, clock: _FakeClock) -> None:
        super().__init__()
        self.clock = clock
        self.hang: set[str] = set()
        self.takes: dict[str, float] = {}
        self.timeouts: list[tuple[str, float]] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        kind = _kind(argv)
        self.timeouts.append((kind, timeout_s))
        if kind in self.hang:
            self.calls.append(list(argv))
            self.clock.now += timeout_s
            raise subprocess.TimeoutExpired(argv, timeout_s)
        self.clock.now += self.takes.get(kind, 0.0)
        return super().__call__(argv, timeout_s)

    def of(self, kind: str) -> list[float]:
        return [timeout for seen, timeout in self.timeouts if seen == kind]


def _kind(argv: list[str]) -> str:
    if "--apply" in argv:
        return "apply"
    if argv[1:2] == ["launch"]:
        return "report"
    if argv[1:3] == ["status", "--json"]:
        return "inventory"
    return "status.json" if "status.json" in " ".join(argv) else "other"


def _launch(config, runner, clock, *, bounded=True, **kwargs):
    return sb.launch_job(
        config,
        "job-a",
        runner=runner,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 1.0,
        bounded=bounded,
        **kwargs,
    )


def test_a_stuck_first_attempt_stops_at_the_capacity_wait(tmp_path, capsys):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.hang = {"apply", "inventory", "status.json"}
    config = _config(tmp_path, capacity_wait_s=600.0, launch_timeout_s=900.0)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock)

    assert runner.of("apply") == [600.0]
    assert err.value.code == "batch_launch_unknown"
    assert "job-a" in str(err.value)
    assert "The launcher reported no cause" in str(err.value)
    assert "600s capacity wait budget ended this attempt" in str(err.value)
    assert "--wait-for-capacity" in err.value.recovery_hint
    # Recovery has its own small bound, shared by its two reads.
    reads = runner.of("inventory") + runner.of("status.json")
    assert len(reads) == 2 and sum(reads) <= bounds.RECOVERY_BOUND_S
    assert clock.now <= 600.0 + 60.0
    assert "checking whether the fleet launched the job" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("wait_s", "limit_s", "bounded", "expected"),
    [
        (600.0, 100.0, True, 100.0),
        (0.0, 900.0, True, 900.0),
        (600.0, 900.0, False, 900.0),
    ],
    ids=["shorter-limit", "no-wait", "other-callers"],
)
def test_the_per_launch_limit_applies_where_the_deadline_does_not(
    tmp_path, wait_s, limit_s, bounded, expected
):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.hang = {"apply"}
    config = _config(tmp_path, capacity_wait_s=wait_s, launch_timeout_s=limit_s)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock, bounded=bounded)

    assert err.value.code == "batch_launch_unknown"
    assert runner.of("apply") == [expected]
    assert "capacity wait budget ended" not in str(err.value)


def test_a_refusal_keeps_its_code_when_no_later_attempt_could_answer(tmp_path):
    """The refused attempt took 400 s of 600, so another could not finish."""
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.takes = {"apply": 400.0}
    runner.queue("launch", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))

    with pytest.raises(sb.BatchError) as err:
        _launch(_config(tmp_path, capacity_wait_s=600.0), runner, clock)

    assert err.value.code == "batch_no_capacity"
    assert "exhausted after 1 launch attempt" in str(err.value)
    assert len(runner.of("apply")) == 1


def test_every_attempt_is_cut_off_at_the_one_deadline(tmp_path):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    for _ in range(20):
        runner.queue("launch", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))

    with pytest.raises(sb.BatchError) as err:
        _launch(_config(tmp_path, capacity_wait_s=600.0), runner, clock)

    assert err.value.code == "batch_no_capacity"
    timeouts = runner.of("apply")
    assert len(timeouts) > 2 and timeouts == sorted(timeouts, reverse=True)
    # The last one is still sent with time to answer, and nothing outruns 600 s.
    assert timeouts[-1] == pytest.approx(bounds.MIN_PAID_WINDOW_S)
    assert clock.now <= 600.0


def test_a_spent_run_wide_budget_sends_no_paid_command(tmp_path):
    """A shard of an uncapped fan-out starting after the shared deadline."""
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    clock.now = 601.0
    config = _config(tmp_path, capacity_wait_s=600.0)
    phases: list[str] = []

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock, deadline=600.0, on_phase=phases.append)

    assert err.value.code == _EXPIRED
    assert "budget of 600s exhausted" in str(err.value)
    assert "was not launched" in str(err.value)
    assert runner.calls == []
    assert phases == ["launching", "launch_skipped"]  # recorded as not sent


@pytest.mark.parametrize(
    ("budget_s", "now", "sent"),
    [(1.2, 0.9, True), (40.0, 38.8, False)],
    ids=["nothing-waited-for", "waited"],
)
def test_a_command_needs_time_to_answer_only_after_a_wait(
    tmp_path, budget_s, now, sent
):
    """Both have less left than is reserved; only the second has waited."""
    clock = _FakeClock()
    config = _config(tmp_path, capacity_wait_s=budget_s)
    limits = bounds.LaunchBounds(config, "job-a", clock.monotonic)
    clock.now = now

    refused = contextlib.nullcontext() if sent else pytest.raises(sb.BatchError)
    with refused:
        limits.checked_remaining("queued at the launch gate")


def _slow_record(clock, seconds):
    """An ``on_phase`` whose launch record takes ``seconds`` to write."""

    def on_phase(phase):
        if phase == "launching":
            clock.now += seconds

    return on_phase


@pytest.mark.parametrize("report", [None, 2], ids=["apply-only", "with-report"])
def test_record_write_that_outlasts_a_short_wait_skips_the_first_launch(
    tmp_path, report
):
    """A loaded host spends a tiny wait before anything is sent (PR #12275 CI)."""
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    if report:
        runner.queue("launch", fake_completed(f"launch attempts: 1 of {report}"))
        runner.queue("launch", fake_completed())
    config = _config(tmp_path, capacity_wait_s=0.05, max_launch_attempts=report)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock, on_phase=_slow_record(clock, 0.5))

    assert err.value.code == _EXPIRED
    assert runner.of("apply") == []
    assert len(runner.of("report")) == bool(report)


def test_a_short_wait_only_sends_the_time_remaining(tmp_path):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    config = _config(tmp_path, capacity_wait_s=0.05)
    _launch(config, runner, clock, on_phase=_slow_record(clock, 0.03))
    assert runner.of("apply") == pytest.approx([0.02])


def test_minimum_paid_window_respects_the_per_call_limit(tmp_path):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.takes["report"] = 35
    runner.queue("launch", fake_completed("launch attempts: 0 of 2"))
    config = _config(
        tmp_path, capacity_wait_s=60, max_launch_attempts=2, launch_timeout_s=2
    )
    _launch(config, runner, clock)
    assert runner.of("apply") == [2]


def test_report_credential_backoff_stops_at_deadline(tmp_path, monkeypatch):
    clock = _FakeClock()
    # A timed out IMDS lookup is eligible for a replay of the read-only report.
    runner = _ClockedRunner(clock)
    runner.takes["report"] = 0.04
    runner.queue(
        "launch",
        fake_completed(
            returncode=1,
            stderr='Connect timeout on endpoint URL: "http://169.254.169.254/latest/api/token"',
        ),
    )
    monkeypatch.setattr(sim_batch_launch.sim_batch_transport, "sleep", clock.sleep)
    with pytest.raises(sb.BatchError) as err:
        _launch(
            _config(tmp_path, capacity_wait_s=0.05, max_launch_attempts=2),
            runner,
            clock,
        )
    assert err.value.code == _EXPIRED
    assert runner.of("report") == [0.05] and runner.of("apply") == []
    assert clock.now == pytest.approx(0.05)


def test_reporting_a_refusal_cannot_add_backoff_after_expiry(tmp_path):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.queue("launch", fake_completed(returncode=1, stderr=_CAPACITY_REFUSAL))
    with pytest.raises(sb.BatchError) as err:
        _launch(
            _config(tmp_path, capacity_wait_s=60),
            runner,
            clock,
            on_refusal=lambda *_: clock.sleep(60),
        )
    assert err.value.code == "batch_no_capacity"
    assert runner.of("apply") == [60] and clock.now == 60


def test_a_short_wait_spent_on_a_command_is_not_set_up(tmp_path):
    """The set-up allowance ends once a command has used the budget."""
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.hang = {"report"}
    config = _config(tmp_path, capacity_wait_s=0.05, max_launch_attempts=2)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock)

    assert err.value.code == _EXPIRED
    assert runner.of("report") == [0.05] and runner.of("apply") == []


def test_a_hung_launch_report_leaves_the_job_unlaunched(tmp_path):
    clock = _FakeClock()
    runner = _ClockedRunner(clock)
    runner.hang = {"report"}
    config = _config(tmp_path, capacity_wait_s=40.0, max_launch_attempts=2)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock)

    assert err.value.code == _EXPIRED
    assert runner.of("report") == [40.0] and runner.of("apply") == []


def test_a_launch_queued_at_the_gate_leaves_at_its_deadline(tmp_path, monkeypatch):
    gate = sim_batch_launch.LaunchGate(poll_s=30.0, limit=1)
    monkeypatch.setattr(sim_batch_launch, "_launch_gate", gate)
    runner = _FakeRunner()

    with gate.hold(), pytest.raises(sb.BatchError) as err:
        sb.launch_job(
            _config(tmp_path, capacity_wait_s=0.2),
            "job-a",
            runner=runner,
            bounded=True,
        )

    assert err.value.code == _EXPIRED
    assert "queued at the launch gate" in str(err.value)
    assert runner.calls == []


def test_spawn_slot_wait_expires_before_dispatch(tmp_path, monkeypatch):
    slot = threading.BoundedSemaphore(1)
    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", slot)
    monkeypatch.setattr(launch_process, "run", lambda *_: pytest.fail("launched"))
    config = _config(tmp_path, capacity_wait_s=0.15)
    phases = []
    # A watchdog releases the slot even if the acquisition regresses to unbounded.
    slot.acquire()
    watchdog = threading.Timer(2.0, slot.release)
    watchdog.start()
    try:
        start = time.monotonic()
        with pytest.raises(sb.BatchError) as err:
            sb.launch_job(config, "job-a", bounded=True, on_phase=phases.append)
        assert time.monotonic() - start < 1.5
    finally:
        watchdog.cancel()
        watchdog.join()
    assert err.value.code == _EXPIRED and "subprocess slot" in str(err.value)
    assert phases == ["launching", "launch_skipped"]


def test_recovery_reads_include_the_wait_for_a_slot(tmp_path, monkeypatch):
    clock = _FakeClock()
    slot_waits = []

    class BusySlot:
        def acquire(self, *, timeout):
            slot_waits.append(timeout)
            clock.sleep(timeout)
            return False

    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", BusySlot())
    monkeypatch.setattr(launch_process, "run", lambda *_: pytest.fail("spawned"))

    def runner(argv, timeout):
        if "--apply" in argv:
            clock.sleep(timeout)
            raise subprocess.TimeoutExpired(argv, timeout)
        return sb._run_subprocess(argv, timeout)

    with pytest.raises(sb.BatchError) as err:
        _launch(_config(tmp_path, capacity_wait_s=60), runner, clock)
    assert err.value.code == "batch_launch_unknown"
    assert slot_waits == [bounds.RECOVERY_BOUND_S - 10, 10]
    assert clock.now == 60 + bounds.RECOVERY_BOUND_S


def test_diagnostics_repeat_codes_and_never_raw_output():
    found = bounds.safe_diagnostics(
        "",
        f"upload s3://{FAKE_BUCKET}/secret-key AKIAEXAMPLE\n"
        "An error occurred (RequestLimitExceeded) when calling the CreateFleet "
        f"operation: s3://{FAKE_BUCKET} throttled\n"
        "waiting for the shared vCPU budget\n",
    )

    assert "waiting for the shared vCPU budget" in found
    assert any("RequestLimitExceeded" in item for item in found)
    assert FAKE_BUCKET not in str(found) and "AKIA" not in str(found)


# --------------------------------------------------------------------------- #
# A real launcher process: live progress, then cleanup
# --------------------------------------------------------------------------- #

_PROVISIONER = """#!/usr/bin/env bash
[ "$1" = status ] && exit 1
[ -n "${SAY:-}" ] && echo "$SAY" >&2
sleep 300 &
echo "$$ $!" > "$(dirname "$0")/pids"
wait
"""

_AWS = """#!/usr/bin/env bash
echo "An error occurred (404) when calling the HeadObject operation: Not Found" >&2
exit 1
"""


def _script(path: Path, text: str) -> str:
    path.write_text(text)
    path.chmod(0o755)
    return str(path)


@pytest.mark.skipif(os.name != "posix", reason="process groups")
@pytest.mark.parametrize(
    ("said", "progress", "retained"),
    [
        (
            "waiting for the shared vCPU budget",
            "the provisioner reports: waiting for the shared vCPU budget",
            "reported before it was stopped: waiting for the shared vCPU budget",
        ),
        (
            "",
            "the launcher has not answered and the cause is unknown",
            "The launcher reported no cause",
        ),
    ],
    ids=["diagnostic", "silent"],
)
def test_a_hung_launcher_is_reported_while_it_runs_and_then_ended(
    tmp_path, monkeypatch, capsys, said, progress, retained
):
    assert bounds.PROGRESS_INTERVAL_S < 30
    monkeypatch.setattr(bounds, "PROGRESS_INTERVAL_S", 1.0)
    monkeypatch.setattr(launch_process, "TERM_GRACE_S", 1.0)
    monkeypatch.setenv("SAY", said)
    config = _config(tmp_path, capacity_wait_s=5.0)
    _script(Path(config.provision_script), _PROVISIONER)
    config = replace(config, aws_binary=_script(tmp_path / "aws", _AWS))
    live: list[str] = []
    emit = bounds._emit
    monkeypatch.setattr(bounds, "_emit", lambda line: (live.append(line), emit(line)))

    with pytest.raises(sb.BatchError) as err:
        sb.launch_job(config, "job-a", bounded=True)

    assert err.value.code == "batch_launch_unknown"
    assert retained in str(err.value)
    during = [line for line in live if "launch attempt 1 in flight" in line]
    assert progress in during[0]
    assert "job job-a" in during[0] and "elapsed" in during[0]
    assert "5s capacity wait budget left" in during[0]
    assert any("ran out of time; stopping the launcher" in line for line in live)
    output = capsys.readouterr()
    assert output.out == "" and progress in output.err
    pids = [int(pid) for pid in (tmp_path / "pids").read_text().split()]
    _wait_for(lambda: all(_is_gone(pid) for pid in pids), "the launcher's group")
