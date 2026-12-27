"""A timed-out or interrupted ``klt signoff`` command takes its whole process
group with it (issue #11165).

Every test here spawns real processes and checks which of them survive."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from klayout_tools import _engine_proc, signoff, signoff_attest_command

pytestmark = pytest.mark.skipif(not hasattr(os, "killpg"), reason="POSIX only")

_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

#: A grandchild whose SIGTERM handler needs a moment, and prints far more than
#: a pipe holds, before it can leave its marker.
_CLEANUP = """\
import os, pathlib, signal, sys, time

def on_term(signum, frame):
    time.sleep(0.5)
    sys.stdout.write("x" * 1_000_000)
    sys.stdout.flush()
    pathlib.Path("cleaned").write_text("ok")
    sys.exit(0)

signal.signal(signal.SIGTERM, on_term)
pathlib.Path("gc.pid").write_text(str(os.getpid()))
time.sleep(60)
"""


@pytest.fixture(autouse=True)
def _no_ledger_and_no_leftovers(monkeypatch, tmp_path):
    """No result is replayed from a ledger, and a failing test cannot leave a
    sleeper on the host."""
    monkeypatch.delenv("KLT_SIGNOFF_ATTEST_LEDGER", raising=False)
    yield
    for pidfile in tmp_path.rglob("*.pid"):
        try:
            os.kill(int(pidfile.read_text()), signal.SIGKILL)
        except (ValueError, OSError):
            pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers kill(0); treat it as gone
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def _pid(path: Path) -> int:
    return int(path.read_text())


def _wait_for_pids(*paths: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if all(p.exists() and p.read_text().strip() for p in paths):
            return
        time.sleep(0.05)
    raise AssertionError(f"the command never started: {paths}")


def _run(tmp_path: Path, script: str, timeout_s: float = 1):
    spec = {"argv": ["sh", "-c", script], "cwd": ".", "timeout_s": timeout_s}
    return signoff_attest_command._run_command(str(tmp_path), spec)


def test_timeout_stops_a_background_grandchild(tmp_path):
    before = [signal.getsignal(sig) for sig in _SIGNALS]
    outcome = _run(tmp_path, "sleep 60 & echo $! > gc.pid; wait")
    assert outcome == (None, "timeout")
    assert not _alive(_pid(tmp_path / "gc.pid"))
    assert [signal.getsignal(sig) for sig in _SIGNALS] == before


@pytest.mark.parametrize("redirect", ["", ">/dev/null 2>&1"])
def test_timeout_kills_a_grandchild_that_ignores_sigterm(
    tmp_path, monkeypatch, redirect
):
    """With the pipes held, and with them closed."""
    monkeypatch.setattr(_engine_proc, "TERM_GRACE_S", 0.5)
    script = f"(trap '' TERM; exec sleep 60 {redirect}) & echo $! > gc.pid; wait"
    started = time.monotonic()
    assert _run(tmp_path, script) == (None, "timeout")
    assert time.monotonic() - started >= 1.5  # the limit, then the whole grace
    assert not _alive(_pid(tmp_path / "gc.pid"))


@pytest.mark.parametrize("redirect", ["", ">/dev/null 2>&1"])
def test_sigterm_handler_runs_to_completion_before_any_sigkill(tmp_path, redirect):
    (tmp_path / "gc.py").write_text(_CLEANUP)
    script = f"{shlex.quote(sys.executable)} gc.py {redirect} & wait"
    started = time.monotonic()
    assert _run(tmp_path, script, timeout_s=3) == (None, "timeout")
    assert (tmp_path / "cleaned").read_text() == "ok"
    assert not _alive(_pid(tmp_path / "gc.pid"))
    # The wait ends when the group is empty, not when the grace runs out.
    assert time.monotonic() - started < 3 + _engine_proc.TERM_GRACE_S


def test_a_command_that_finishes_in_time_is_left_as_it_is(tmp_path):
    script = "sleep 60 >/dev/null 2>&1 & echo $! > gc.pid"
    assert _run(tmp_path, script, timeout_s=30) == (0, None)
    assert _alive(_pid(tmp_path / "gc.pid"))


def test_manifest_command_evidence_timeout_stops_the_group(tmp_path, monkeypatch):
    """The other declared command: ``klt signoff --manifest``. Its output is
    read as text, and here the stop leaves bytes that do not decode."""
    monkeypatch.setattr(signoff, "_COMMAND_EVIDENCE_TIMEOUT_S", 1)
    pidfile = tmp_path / "gc.pid"
    script = (
        "trap 'printf \"\\377\"; exit 1' TERM; "
        f"sleep 60 & echo $! > {shlex.quote(str(pidfile))}; wait"
    )
    report = signoff.build_tier_report(
        {"kind": "analog", "evidence": {"3": {"command": ["sh", "-c", script]}}}
    )
    item = next(item for item in report["items"] if item["id"] == 3)
    assert (item["status"], item["reason"]) == ("unmet", "command_timeout")
    assert not _alive(_pid(pidfile))


def _start_klt(tmp_path: Path, script: str, timeout_s: float) -> subprocess.Popen:
    """``klt signoff --attest`` on one declared command, in a group of its own
    that it shares with one unrelated ``sentinel`` process."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "README.md").write_text("x\n")
    command = {"name": "hang", "argv": ["sh", "-c", script], "timeout_s": timeout_s}
    inventory = {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 10,
        "hygiene": ["README.md"],
        "checks": [command],
    }
    (repo / "item10.json").write_text(json.dumps(inventory))
    code = (
        "import sys; from klayout_tools import _engine_proc; "
        "_engine_proc.TERM_GRACE_S = 0.5; "
        "from klayout_tools.cli import main; sys.exit(main(sys.argv[1:]))"
    )
    klt = [sys.executable, "-c", code, "signoff", "--attest", "10"]
    klt += ["--inventory", str(repo / "item10.json")]
    sentinel = shlex.quote(str(tmp_path / "sentinel.pid"))

    def default_signals() -> None:  # a backgrounded test run ignores SIGINT
        for sig in _SIGNALS:
            signal.signal(sig, signal.SIG_DFL)

    return subprocess.Popen(
        [
            "sh",
            "-c",
            f'sleep 60 >/dev/null 2>&1 & echo $! > {sentinel}; exec "$@"',
            "sh",
            *klt,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        preexec_fn=default_signals,
    )


def _hanging_script(tmp_path: Path) -> tuple[str, list[Path]]:
    """The command itself, a child, and a child that ignores SIGTERM."""
    cmd, child, stubborn = (
        tmp_path / f"{name}.pid" for name in ("cmd", "child", "stubborn")
    )
    q = {p: shlex.quote(str(p)) for p in (cmd, child, stubborn)}
    script = (
        f"echo $$ > {q[cmd]}; sleep 60 & echo $! > {q[child]}; "
        f"(trap '' TERM; exec sleep 60) & echo $! > {q[stubborn]}; wait"
    )
    return script, [cmd, child, stubborn]


@pytest.mark.parametrize("to_group", [False, True], ids=["process", "group"])
@pytest.mark.parametrize("sig", _SIGNALS, ids=lambda s: s.name)
def test_interrupting_klt_stops_the_commands_group(tmp_path, sig, to_group):
    script, pidfiles = _hanging_script(tmp_path)
    klt = _start_klt(tmp_path, script, timeout_s=50)
    try:
        _wait_for_pids(tmp_path / "sentinel.pid", *pidfiles)
        if to_group:
            os.killpg(klt.pid, sig)
        else:
            klt.send_signal(sig)
        returncode = klt.wait(timeout=30)
        assert returncode in (-sig, 128 + sig)
        assert [p.name for p in pidfiles if _alive(_pid(p))] == []
        if not to_group:
            assert _alive(_pid(tmp_path / "sentinel.pid"))
    finally:
        klt.kill()
        klt.wait()


#: Records which signal reached it first.
_RECORD = """\
import pathlib, signal, sys, time

def on_signal(signum, frame):
    pathlib.Path(sys.argv[1], "got").write_text(signal.Signals(signum).name)
    sys.exit(0)

signal.signal(signal.SIGINT, on_signal)
signal.signal(signal.SIGTERM, on_signal)
pathlib.Path(sys.argv[1], "recorder.pid").write_text(str(os.getpid()))
time.sleep(60)
"""


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=lambda s: s.name)
def test_the_command_gets_the_signal_that_interrupted_klt(tmp_path, sig):
    """A Python child unwinds on SIGINT only, so Ctrl-C must arrive as one."""
    recorder = tmp_path / "recorder.py"
    recorder.write_text("import os\n" + _RECORD)
    words = [sys.executable, str(recorder), str(tmp_path)]
    script = f"{shlex.join(words)} & wait"
    klt = _start_klt(tmp_path, script, timeout_s=50)
    try:
        _wait_for_pids(tmp_path / "recorder.pid")
        klt.send_signal(sig)
        assert klt.wait(timeout=30) in (-sig, 128 + sig)
        assert (tmp_path / "got").read_text() == sig.name
        assert not _alive(_pid(tmp_path / "recorder.pid"))
    finally:
        klt.kill()
        klt.wait()


def test_timeout_never_signals_klts_own_group(tmp_path):
    script, pidfiles = _hanging_script(tmp_path)
    klt = _start_klt(tmp_path, script, timeout_s=3)
    try:
        assert klt.wait(timeout=60) == 3  # a failed check, not a signalled klt
        assert [p.name for p in pidfiles if _alive(_pid(p))] == []
        assert _alive(_pid(tmp_path / "sentinel.pid"))
    finally:
        klt.kill()
        klt.wait()
