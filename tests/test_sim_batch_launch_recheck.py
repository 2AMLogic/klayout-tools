"""Edges of the ``klt sim`` launch deadline and of ``--cancel`` (issue #12243):
a resumed job's admission reads, a subprocess-slot wait ahead of the paid
command, a launcher the deadline stopped before it started, and what provider
output may reach a message.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_cancel as sbc
from klayout_tools import sim_batch_launch_bounds as bounds
from klayout_tools import sim_batch_launch_record
from klayout_tools import sim_batch_oneshot as oneshot
from klayout_tools.sim_batch_attach_probe import UnlaunchedJob
from klayout_tools.sim_errors import SimError
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
)


def _launch(config, runner, clock, **kwargs):
    return sb.launch_job(
        config,
        "job-a",
        runner=runner,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 1.0,
        bounded=True,
        **kwargs,
    )


@pytest.mark.parametrize("confirm_queued", [False, True], ids=["resume", "queued"])
def test_a_resumed_jobs_recheck_is_held_to_the_deadline(
    tmp_path, monkeypatch, confirm_queued
):
    """A refusal, then a status read that never answers: the recheck ends at the
    deadline, nothing more is paid for and the job stays resumable."""
    clock = _FakeClock()
    paid: list[float] = []
    reads: list[float] = []
    phases: list[str] = []

    def runner(argv, timeout_s):
        if "--apply" in argv:
            paid.append(clock.now)
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        reads.append(timeout_s)
        clock.sleep(timeout_s)
        raise subprocess.TimeoutExpired(argv, timeout_s)

    config = _config(tmp_path, capacity_wait_s=60.0)
    job = UnlaunchedJob(
        config,
        "job-a",
        runner,
        confirm_queued=confirm_queued,
        record=(str(tmp_path / "receipt.json"), None),
        notify=phases.append,
        client_abort=None,
    )

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock, on_phase=job.on_phase)

    assert err.value.code == sim_batch_launch_record.STATUS_UNREADABLE_CODE
    assert phases == ["launching", "launch_refused"]  # nothing left in doubt
    assert len(paid) == 1
    assert reads and max(reads) <= 60.0
    assert clock.now <= 60.0


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_a_slot_wait_does_not_use_up_the_recovery_allowance(tmp_path, monkeypatch):
    clock = _FakeClock()
    reads: list[str] = []

    class SlowSlot:
        def acquire(self, *, timeout):
            clock.sleep(80)
            return True

        def release(self):
            pass

    def launcher(argv, timeout_s, env):
        clock.sleep(timeout_s)
        raise subprocess.TimeoutExpired(argv, timeout_s)

    monkeypatch.setattr(sb, "_SPAWN_SEMAPHORE", SlowSlot())
    monkeypatch.setattr(sb.launch_process, "_run_launcher", launcher)

    def runner(argv, timeout_s):
        if "--apply" in argv:
            return sb._run_subprocess(argv, timeout_s)
        reads.append(argv[1])
        return fake_completed(stdout='{"state": "running"}')

    config = _config(tmp_path, capacity_wait_s=600.0, launch_timeout_s=5.0)

    _launch(config, runner, clock)

    assert clock.now == 85
    assert reads, "recovery must still read the fleet"


_LAUNCHER = '#!/usr/bin/env bash\ntouch "$(dirname "$0")/entered"\nsleep 30\n'


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_a_launcher_the_deadline_stopped_unstarted_leaves_the_job_unlaunched(
    tmp_path,
):
    """The supervisor's ``not-started`` receipt settles it: no ``launch_unknown``
    and no reconciliation."""
    config = _config(tmp_path, capacity_wait_s=0.005)
    script = Path(config.provision_script)
    script.write_text(_LAUNCHER)
    script.chmod(0o755)
    phases: list[str] = []

    # A frozen clock passes every check ahead of the command, leaving it 5 ms:
    # too short for the supervisor's own interpreter to start the launcher.
    with pytest.raises(sb.BatchError) as err:
        sb.launch_job(
            config,
            "job-a",
            monotonic=lambda: 0.0,
            bounded=True,
            on_phase=phases.append,
        )

    assert err.value.code == "batch_launch_budget_expired"
    assert phases == ["launching", "launch_skipped"]
    assert not (script.parent / "entered").exists()


def test_only_recognized_codes_and_operations_are_repeated():
    found = bounds.safe_diagnostics(
        "pools that refused:\n  PRIVATEPOOL c7i.large/subnet-0abc\n",
        "An error occurred (PRIVATECODE) when calling the PRIVATEOP operation: x\n"
        "An error occurred (SlowDown) when calling the CreateFleet operation: x\n",
    )

    assert "PRIVATE" not in str(found)
    assert "AWS API error (unrecognized code)" in found
    assert "AWS API error SlowDown (CreateFleet)" in found


def test_a_timed_out_launch_report_keeps_its_cause(tmp_path):
    clock = _FakeClock()

    def runner(argv, timeout_s):
        assert "--apply" not in argv
        clock.sleep(timeout_s)
        said = "An error occurred (SlowDown) when calling the CreateFleet operation"
        raise subprocess.TimeoutExpired(argv, timeout_s, stderr=said.encode())

    config = _config(tmp_path, capacity_wait_s=60.0, max_launch_attempts=1)

    with pytest.raises(sb.BatchError) as err:
        _launch(config, runner, clock)

    assert err.value.code == "batch_launch_budget_expired"
    assert "AWS API error SlowDown (CreateFleet)" in str(err.value)


def test_an_undecodable_cancel_answer_is_unconfirmed_and_not_resent(tmp_path):
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )
    sent: list[list[str]] = []

    class Undecodable(_FakeRunner):
        def __call__(self, argv, timeout_s):
            if "cancel" in argv:
                sent.append(argv)
                raise UnicodeDecodeError("utf-8", b"\xffPRIVATE", 0, 1, "bad byte")
            return super().__call__(argv, timeout_s)

    with pytest.raises(SimError) as err:
        sbc.cancel_job_with_destination(
            _batch_request(tmp_path), "klt-sim-deadbeef", runner=Undecodable()
        )

    assert err.value.code == oneshot.BATCH_CANCEL_UNCONFIRMED_CODE
    assert "klt-sim-deadbeef" in str(err.value) and "PRIVATE" not in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert len(sent) == 1
