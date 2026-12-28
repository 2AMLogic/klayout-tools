"""Bounded waiting in ``run_openroad`` (issue #9715).

CPython runs a Python-level signal handler only from the eval loop, so a
termination signal tripped just before the driver's wait blocks is not acted
on until that wait returns. The driver now waits one interval at a time and
re-enters the wait. These tests hold the race still at the ``communicate``
seam and otherwise drive what production runs: a real engine child in its
own session, real termination signals, the real group kill and the retained
log directory.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import pytest

import test_openroad_container_lifetime as lifetime
from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_process as process

pytestmark = [
    pytest.mark.usefixtures("real_build_identity_git"),
    pytest.mark.skipif(
        os.name != "posix", reason="process groups and POSIX termination signals"
    ),
]

#: Seconds the stub engine runs when a test expects the driver to kill it
#: first: far longer than an interval plus the unwind.
_ENGINE_OUTLIVES_CLEANUP_S = 20

_EARLY, _LATE = "early line\n", "late line\n"

_SIGNALS = [signal.SIGTERM, signal.SIGHUP, signal.SIGINT]


@pytest.fixture
def default_dispositions():
    """The default SIGTERM/SIGHUP/SIGINT dispositions, the only ones
    ``_termination_signals`` takes over; restored afterwards."""
    defaults = {
        signal.SIGTERM: signal.SIG_DFL,
        signal.SIGHUP: signal.SIG_DFL,
        signal.SIGINT: signal.default_int_handler,
    }
    saved = {sig: signal.signal(sig, handler) for sig, handler in defaults.items()}
    yield defaults
    for sig, previous in saved.items():
        signal.signal(sig, previous)


@pytest.fixture
def replayed(monkeypatch):
    """Capture the signal ``_termination_signals`` replays once the previous
    dispositions are back, so the test process is never terminated."""
    sent: list[int] = []
    monkeypatch.setattr(signal, "raise_signal", sent.append)
    return sent


@pytest.fixture
def cleanup(monkeypatch):
    """What the engine's cleanup finds when it starts. The child is kept at
    hand so a failing test still reaps it."""
    seen: dict[str, object] = {}
    real_kill = engine._kill_openroad_run

    def watch(proc, container_id, invocation_id):
        seen["engine_running"] = proc.poll() is None
        seen["container_id"] = container_id
        seen["proc"] = proc
        return real_kill(proc, container_id, invocation_id)

    monkeypatch.setattr(engine, "_kill_openroad_run", watch)
    yield seen
    proc = seen.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()
        proc.wait()


@pytest.fixture
def docker_kills(tmp_path, monkeypatch):
    """The container-lifetime suite's docker recorder, with the group kill
    left real so the stub engine is really terminated."""
    return lifetime._record_kill_paths(
        monkeypatch, tmp_path, recorded_container=True, real_group=True
    )[1]


@pytest.fixture
def interrupt(tmp_path, default_dispositions, replayed, cleanup, docker_kills):
    """Run one stage and assert ``signum`` interrupted it: cleanup began while
    the engine ran, hit the group and the recorded container, retained the
    invocation, and the signal's own behavior reached the caller."""

    def run(signum: int) -> None:
        script = tmp_path / "run.tcl"
        script.write_text("# invoked script\n", encoding="utf-8")
        unwinds_as = KeyboardInterrupt if signum == signal.SIGINT else SystemExit
        with pytest.raises(unwinds_as) as exc:
            engine.run_openroad(
                str(script),
                str(tmp_path / "metrics.json"),
                error_cls=RuntimeError,
                container_id_wait_s=10.0,
            )
        assert cleanup["engine_running"] is True
        assert cleanup["container_id"] == lifetime.STUB_CID
        assert cleanup["proc"].returncode == -signal.SIGTERM
        assert docker_kills == [["docker", "kill", lifetime.STUB_CID]]
        records = list((tmp_path / "openroad-logs").glob("*/invocation.json"))
        assert len(records) == 1
        record = json.loads(records[0].read_text())
        assert record["outcome"] == "interrupted"
        assert record["returncode"] is None
        assert record["container_id"] == lifetime.STUB_CID
        for stream in ("stdout", "stderr"):
            assert records[0].with_name(f"{stream}.log").read_text() == _EARLY
        assert signal.getsignal(signum) == default_dispositions[signum]
        if signum == signal.SIGINT:
            # A Ctrl-C stays a KeyboardInterrupt and needs no replay.
            assert str(exc.value).startswith("openroad interrupted -- ")
            assert replayed == []
        else:
            # The termination exit status reaches the caller unchanged; the
            # signal itself is replayed once the disposition is back.
            assert exc.value.args == (128 + signum,)
            assert replayed == [signum]

    return run


def _install_stub_engine(tmp_path, monkeypatch, *, sleep_s, exit_code, release=None):
    """Put an ``openroad`` on PATH: it writes a line to each stream, records
    the stub container and its owner, runs for ``sleep_s`` seconds or until
    the ``release`` file appears, writes a closing line to each stream and
    exits with ``exit_code``."""
    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    stub = stub_dir / "openroad"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "for stream in (sys.stdout, sys.stderr):\n"
        "    print('early line', file=stream, flush=True)\n"
        f"Path(os.environ['KLT_OPENROAD_CIDFILE']).write_text({lifetime.STUB_CID!r})\n"
        "Path(os.environ['KLT_STUB_OWNER']).write_text("
        "os.environ['KLT_OPENROAD_INVOCATION_ID'])\n"
        f"release = {release and str(release)!r}\n"
        f"ends = time.monotonic() + {sleep_s!r}\n"
        "while time.monotonic() < ends and not (release and os.path.exists(release)):\n"
        "    time.sleep(0.01)\n"
        "for stream in (sys.stdout, sys.stderr):\n"
        "    print('late line', file=stream, flush=True)\n"
        f"raise SystemExit({exit_code!r})\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | 0o111)
    monkeypatch.setenv("PATH", f"{stub_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("KLT_STUB_OWNER", str(tmp_path / "docker-owner"))
    monkeypatch.delenv("KLAYOUT_TOOLS_OPENROAD_BINARY", raising=False)


def _tripped_before_block(signum: int) -> type[subprocess.Popen]:
    """An engine child that holds the race of issue #9715 still.

    ``communicate`` is where the driver blocks. Its signal is raised for the
    main thread while blocked, so it stays pending for the whole wait and is
    delivered only as the wait returns; CPython then runs the Python-level
    handler at once. That is what the race looks like from the engine: the C
    handler consumed the signal before the syscall blocked, and nothing
    dispatches the Python-level handler until the syscall returns. Without an
    interval the wait ends only when the engine exits.
    """

    class _TrippedBeforeBlock(subprocess.Popen):
        def communicate(self, input=None, timeout=None):
            signal.pthread_sigmask(signal.SIG_BLOCK, {signum})
            try:
                signal.pthread_kill(threading.main_thread().ident, signum)
                if timeout is None:
                    self.wait()
                else:
                    time.sleep(timeout)
            finally:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signum})
            raise AssertionError("the wait returned before the signal was handled")

    return _TrippedBeforeBlock


def _reporting_waits(waits: list, expiries: list, waiting_again: threading.Event):
    """A real engine child that reports each bounded wait the driver enters
    and each one that runs to its expiry."""

    class _ReportingWaits(subprocess.Popen):
        def communicate(self, input=None, timeout=None):
            waits.append(timeout)
            if len(waits) == 2:
                waiting_again.set()
            try:
                return super().communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                expiries.append(timeout)
                raise

    return _ReportingWaits


def _signal_main_thread_when(waiting_again: threading.Event, signum: int):
    main_thread = threading.main_thread().ident

    def signal_driver():
        if waiting_again.wait(timeout=_ENGINE_OUTLIVES_CLEANUP_S + 10):
            signal.pthread_kill(main_thread, signum)

    return signal_driver


@pytest.mark.parametrize("signum", _SIGNALS, ids=lambda sig: sig.name)
def test_signal_tripped_before_the_wait_blocks_cleans_up_while_the_engine_runs(
    tmp_path, monkeypatch, interrupt, signum
):
    """The production interval, no acceleration: the signal lands right
    before the wait blocks, and cleanup starts one interval later with the
    engine still running."""
    _install_stub_engine(
        tmp_path, monkeypatch, sleep_s=_ENGINE_OUTLIVES_CLEANUP_S, exit_code=0
    )
    monkeypatch.setattr(engine, "Popen", _tripped_before_block(signum))

    interrupt(signum)


@pytest.mark.parametrize("signum", _SIGNALS, ids=lambda sig: sig.name)
def test_signal_during_a_re_entered_wait_interrupts_before_that_wait_expires(
    tmp_path, monkeypatch, interrupt, signum
):
    """Once an interval has expired the driver waits again, and a signal that
    arrives in that wait interrupts the stage as it arrives."""
    interval = 0.5
    monkeypatch.setattr(process, "_WAIT_INTERVAL_S", interval)
    _install_stub_engine(
        tmp_path, monkeypatch, sleep_s=_ENGINE_OUTLIVES_CLEANUP_S, exit_code=0
    )
    waits: list[float | None] = []
    expiries: list[float | None] = []
    waiting_again = threading.Event()
    monkeypatch.setattr(
        engine, "Popen", _reporting_waits(waits, expiries, waiting_again)
    )
    sender = threading.Thread(
        target=_signal_main_thread_when(waiting_again, signum), daemon=True
    )
    sender.start()
    try:
        interrupt(signum)
    finally:
        sender.join()

    assert waits == [interval, interval]
    assert expiries == [interval]


def _refuse_log_files(monkeypatch, streams: tuple[str, ...]) -> None:
    """Make the retained log of each stream unopenable, so the engine
    captures that stream through a pipe instead."""
    real_open = Path.open

    def refuse(path, *args, **kwargs):
        if path.name in {f"{stream}.log" for stream in streams} and args[:1] == ("xb",):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)


def _reporting_expiries(expiries: list, release: Path, release_after: int):
    """A real engine child that reports each interval expiry the driver
    retries, and is released to finish after ``release_after`` of them."""

    class _ReportingExpiries(subprocess.Popen):
        def communicate(self, input=None, timeout=None):
            try:
                return super().communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                expiries.append(timeout)
                if len(expiries) == release_after:
                    release.touch()
                raise

    return _ReportingExpiries


@pytest.mark.parametrize(
    "pipes",
    [(), ("stdout",), ("stderr",), ("stdout", "stderr")],
    ids=["files", "stdout-pipe", "stderr-pipe", "both-pipes"],
)
def test_stage_outliving_several_intervals_completes_with_complete_streams(
    tmp_path, monkeypatch, pipes
):
    """No stage deadline: a stage that outlives many intervals keeps its own
    exit status and both complete streams, whichever are pipe-backed."""
    interval = 0.05
    monkeypatch.setattr(process, "_WAIT_INTERVAL_S", interval)
    # The engine finishes only once three intervals have expired, however long
    # a busy machine takes to reach the first wait.
    release = tmp_path / "release-engine"
    _install_stub_engine(
        tmp_path,
        monkeypatch,
        sleep_s=_ENGINE_OUTLIVES_CLEANUP_S,
        exit_code=17,
        release=release,
    )
    _refuse_log_files(monkeypatch, pipes)
    expiries: list[float | None] = []
    monkeypatch.setattr(engine, "Popen", _reporting_expiries(expiries, release, 3))
    script = tmp_path / "run.tcl"
    script.write_text("# invoked script\n", encoding="utf-8")

    result = engine.run_openroad(
        str(script),
        str(tmp_path / "metrics.json"),
        error_cls=RuntimeError,
        container_id_wait_s=0.0,
    )

    assert len(expiries) >= 3
    assert set(expiries) == {interval}
    assert result.returncode == 17
    assert result.stdout == result.stderr == _EARLY + _LATE
    record = result.engine_log
    assert record["outcome"] == "exited"
    assert record["returncode"] == 17
    assert record["container_id"] == lifetime.STUB_CID
    directory = tmp_path / "openroad-logs" / record["invocation_id"]
    for stream in ("stdout", "stderr"):
        log = directory / f"{stream}.log"
        if stream in pipes:
            assert not log.exists()
        else:
            assert log.read_text() == _EARLY + _LATE
    assert record["retention_errors"] == [
        {"artifact": f"{stream}.log", "error": "PermissionError: Permission denied"}
        for stream in pipes
    ]


@pytest.mark.parametrize(
    "share_of_interval", [1.0, 0.99999], ids=["the interval", "the time left in it"]
)
def test_an_expiry_of_the_wait_interval_is_retried(share_of_interval):
    """CPython tags an expiry with the interval itself, or -- for a
    file-backed wait on 3.10-3.12 -- with the time left in the call."""
    reported = process._WAIT_INTERVAL_S * share_of_interval
    waits: list[float | None] = []

    class _Outliving:
        def communicate(self, input=None, timeout=None):
            waits.append(timeout)
            if len(waits) <= 3:
                raise subprocess.TimeoutExpired("openroad", reported)
            return b"out", b"err"

    assert process._communicate(_Outliving()) == (b"out", b"err")
    assert waits == [process._WAIT_INTERVAL_S] * 4


def test_deadline_shortens_the_last_wait_and_preserves_partial_output(monkeypatch):
    now = 10.0
    waits = []

    class Busy:
        def communicate(self, timeout):
            nonlocal now
            waits.append(timeout)
            assert len(waits) <= 3
            now += timeout
            raise subprocess.TimeoutExpired("openroad", timeout, output=b"working")

    monkeypatch.setattr(process.time, "monotonic", lambda: now)
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        process._communicate(Busy(), deadline=12.25)
    assert waits == [1.0, 1.0, 0.25]
    assert exc.value.stdout == b"working"


def test_completed_wait_can_return_at_the_deadline(monkeypatch):
    now = 10.0

    class Completed:
        pid = 424242
        args = ["openroad"]

        def communicate(self, timeout):
            nonlocal now
            assert timeout == 0.25
            # The engine has exited, but the driver's wait wakes at its deadline.
            now = 10.25
            return b"out", b"err"

    monkeypatch.setattr(process.time, "monotonic", lambda: now)
    monkeypatch.setattr(process, "_group_has_live_members", lambda pgid: False)
    assert process._communicate(Completed(), deadline=10.25) == (b"out", b"err")


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux child subreaping")
def test_short_lived_child_awaiting_reap_does_not_timeout(tmp_path, monkeypatch):
    """Keep an exited wrapper's child as a zombie until the stage returns."""
    stub = tmp_path / "openroad"
    stub.write_text(
        "#!/bin/sh\n"
        "(sleep 0.1; echo 'child finished') &\n"
        'echo "$!" > "$KLT_TEST_CHILD_PID"\n'
        "exit 0\n"
    )
    stub.chmod(0o755)
    pidfile = tmp_path / "child.pid"
    monkeypatch.setenv("KLT_TEST_CHILD_PID", str(pidfile))
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    script = tmp_path / "run.tcl"
    script.write_text("# invoked script\n")

    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    get_child_subreaper, set_child_subreaper = 37, 36
    assert libc.prctl(get_child_subreaper, ctypes.byref(previous), 0, 0, 0) == 0
    assert libc.prctl(set_child_subreaper, 1, 0, 0, 0) == 0
    try:
        result = engine.run_openroad(
            str(script),
            str(tmp_path / "metrics.json"),
            error_cls=RuntimeError,
            timeout_s=2.0,
        )
        pid = int(pidfile.read_text())
        assert os.waitpid(pid, os.WNOHANG) == (pid, 0)
    finally:
        try:
            if pidfile.exists():
                with suppress(ChildProcessError):
                    os.waitpid(int(pidfile.read_text()), 0)
        finally:
            assert libc.prctl(set_child_subreaper, previous.value, 0, 0, 0) == 0

    assert result.returncode == 0
    assert result.stdout == "child finished\n"
    assert result.engine_log["outcome"] == "exited"
