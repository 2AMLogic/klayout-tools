"""Edges of the ``klt sim`` launch deadline and of ``--cancel`` (issue #12243):
a resumed job's admission reads, a subprocess-slot wait ahead of the paid
command, a launcher the deadline stopped before it started, and what provider
output may reach a message.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_cancel as sbc
from klayout_tools import sim_batch_launch_bounds as bounds
from klayout_tools import sim_batch_launch_record, sim_batch_reattach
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


_NOT_FOUND = (
    "fatal error: An error occurred (404) when calling the HeadObject operation"
)
_DENIED = "fatal error: An error occurred (AccessDenied) when calling GetObject"


def _resume(tmp_path, config, runner, clock, *, sharded):
    """The ``--resume`` entry point for a retained, never-launched job."""
    shard = None
    if sharded:
        shard = (sb._ShardManifest(str(tmp_path / "shards.json"), "digest", 1), 0)
    return sim_batch_reattach._launch_attached_if_unlaunched(
        config,
        "job-a",
        runner=runner,
        now=lambda: "now",
        notify=lambda state: None,
        record=(str(tmp_path / "receipt.json"), shard),
        launch_kwargs={
            "sleep": clock.sleep,
            "monotonic": clock.monotonic,
            "jitter": lambda: 1.0,
        },
    )


@pytest.mark.parametrize("sharded", [False, True], ids=["job", "shard"])
@pytest.mark.parametrize("answers", [True, False], ids=["late-404", "no-answer"])
def test_the_first_admission_read_of_a_resumed_job_is_held_to_the_deadline(
    tmp_path, answers, sharded
):
    clock = _FakeClock()
    paid: list[float] = []
    reads: list[float] = []

    def runner(argv, timeout_s):
        if "--apply" in argv:
            paid.append(clock.now)
            return fake_completed()
        reads.append(timeout_s)
        if answers:  # a 404 that arrives after the wait has run out
            clock.sleep(80)
            return fake_completed(returncode=1, stderr=_NOT_FOUND)
        clock.sleep(timeout_s)
        raise subprocess.TimeoutExpired(argv, timeout_s)

    config = _config(tmp_path, capacity_wait_s=60.0)

    with pytest.raises(sb.BatchError) as err:
        _resume(tmp_path, config, runner, clock, sharded=sharded)

    assert err.value.code == (
        "batch_launch_budget_expired"
        if answers
        else sim_batch_launch_record.STATUS_UNREADABLE_CODE
    )
    assert paid == []
    assert reads and max(reads) <= 60.0
    assert answers or clock.now <= 60.0


@pytest.mark.parametrize("sharded", [False, True], ids=["job", "shard"])
@pytest.mark.parametrize(
    "stderr", [_DENIED, f"{_NOT_FOUND}\n{_DENIED}"], ids=["denied", "conflicting"]
)
def test_an_unreadable_recheck_does_not_pay_for_a_second_launch(
    tmp_path, sharded, stderr
):
    clock = _FakeClock()
    paid: list[float] = []

    def runner(argv, timeout_s):
        if "--apply" in argv:
            paid.append(clock.now)
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        return fake_completed(returncode=1, stderr=stderr if paid else _NOT_FOUND)

    config = _config(tmp_path, capacity_wait_s=600.0)

    with pytest.raises(sb.BatchError) as err:
        _resume(tmp_path, config, runner, clock, sharded=sharded)

    assert err.value.code == sim_batch_launch_record.STATUS_UNREADABLE_CODE
    assert "AccessDenied" in str(err.value)
    assert len(paid) == 1


_ROLE_KEY = "0123456789abcdef0123456789abcdef01234567"


def test_a_role_cache_diagnosis_does_not_interrupt_a_launcher_in_flight(
    tmp_path, monkeypatch, capsys
):
    """The classifier answers with its own wording for an empty cache file, which
    the progress line repeats while the launcher carries on."""
    cache = tmp_path / ".aws" / "cli" / "cache"
    cache.mkdir(parents=True)
    (cache / f"{_ROLE_KEY}.json").touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(bounds, "PROGRESS_POLL_S", 0.05)
    script = (
        "import sys, time\n"
        f"print(\"aws: [ERROR]: '{_ROLE_KEY}'\", file=sys.stderr, flush=True)\n"
        "time.sleep(1)\n"
        "print('done')\n"
    )
    launch = bounds.LaunchBounds(_config(tmp_path), "job-a", _FakeClock().monotonic)
    pipe = subprocess.PIPE

    with (
        launch.watching("launch attempt 1", 30.0, paid=True),
        subprocess.Popen(
            [sys.executable, "-c", script], stdout=pipe, stderr=pipe, text=True
        ) as process,
    ):
        stdout, _ = bounds.communicate(process, 30.0)

    assert stdout == "done\n"
    assert "role cache file" in capsys.readouterr().err
