"""Issue #12541: a deck unit whose engine a signal ended says which signal,
in what pool and on how much host memory, carries ``memory_kill`` on the
corner path's evidence, and reports the engine's own peak memory.

The engine is a stand-in that allocates, waits for a sibling and ends itself
as its deck says. Every cgroup counter and ``/proc/meminfo`` the in-process
tests read is synthetic, under ``tmp_path``; nothing is submitted anywhere.

A child's kernel peak starts at the peak of the process that launched it, so
under pytest (hundreds of MiB) a small stand-in has no figure of its own. The
concurrent-units test therefore runs a fresh ``klt sim``; the others that need
a figure lower the runner's floor to zero (``raw_peaks``)."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from pathlib import Path

import pytest

from klayout_tools import sim, sim_decks_engine, sim_decks_kill
from klayout_tools import sim_decks as sd
from klayout_tools import sim_memory_cap as mc
from test_sim_decks import run_local
from test_sim_memory_kill import (
    DECLARED,
    HOST,
    KERNEL,
    OVERSIZED_MB,
    POOL_1,
    TODAY,
    _events,
    _install_cgroup,
    _meminfo,
)

MIB = 1024**2
LINUX = sys.platform == "linux"
linux_only = pytest.mark.skipif(not LINUX, reason="per-child peak RSS is Linux's")

_KILL_ENGINE = r"""#!/usr/bin/env python3
# Engine stand-in for kill evidence: performs the `* kill-<directive>:` lines
# of the deck it is handed, in order. Never touches a network.
import os
import sys
import time


def quiet_death():
    # A signal that dumps core must not hand this stand-in to a crash handler.
    try:
        import ctypes
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE
    except (ImportError, OSError, ValueError, AttributeError):
        pass


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("ngspice-46 stub banner")
        return 0
    print("engine started", flush=True)
    held = []
    with open(argv[1], encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    for line in lines:
        if not line.startswith("* kill-"):
            continue
        directive, _, rest = line[len("* kill-") :].partition(":")
        rest = rest.strip()
        if directive == "alloc":
            block = bytearray(int(rest) * 1024 * 1024)
            block[::4096] = b"x" * len(block[::4096])  # resident, not just mapped
            held.append(block)
        elif directive == "meet":
            shared, mine, other = rest.split()
            open(os.path.join(shared, mine), "wb").close()
            deadline = time.monotonic() + 30
            while not os.path.exists(os.path.join(shared, other)):
                if time.monotonic() > deadline:
                    return 7
                time.sleep(0.01)
        elif directive == "signal":
            quiet_death()
            os.kill(os.getpid(), int(rest))
        elif directive == "sleep":
            time.sleep(float(rest))
        elif directive == "exit":
            return int(rest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def _request(tmp_path: Path, decks: dict[str, str], *, backend="local", **options):
    """One unit per ``decks`` entry (id -> the deck's directive lines), run
    by the stand-in engine."""
    engine = tmp_path / "kill-ngspice"
    engine.write_text(_KILL_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    units = []
    for unit_id, directives in decks.items():
        (tmp_path / f"{unit_id}.spice").write_text(
            f"* caller deck\n{directives}\n", encoding="utf-8"
        )
        units.append({"id": unit_id, "deck": f"{unit_id}.spice", "timeout_s": 30})
    return {
        "backend": backend,
        "engine": "ngspice",
        "options": {"ngspice_binary": str(engine), **options},
        "decks": units,
    }


def _fake_host(tmp_path: Path, monkeypatch) -> Path:
    """A 32 GiB host whose own cgroup has counted three OOM kills so far;
    returns the counter file."""
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    return _install_cgroup(tmp_path, monkeypatch, oom_kill=3)


def _no_runner_floor(monkeypatch) -> None:
    """Treat every engine as launched at no memory, so its kernel figure
    counts as its own (under pytest it is pytest's)."""
    monkeypatch.setattr(sim_decks_engine, "_launch_peak_kib", lambda reported: 0)


@pytest.fixture
def events(tmp_path, monkeypatch):
    return _fake_host(tmp_path, monkeypatch)


@pytest.fixture
def raw_peaks(monkeypatch):
    _no_runner_floor(monkeypatch)


def _oom_kills_during_engine(monkeypatch, events: Path, rise: int = 2) -> None:
    """The host counts ``rise`` more OOM kills (three so far) while each
    engine runs -- after the runner's first reading and before its second."""
    real_spawn = sd._spawn_engine
    lock = threading.Lock()
    counted = [3]

    def spawn(*args, **kwargs):
        with lock:
            counted[0] += rise
            # Replaced whole, as the kernel serves it: a shard of the same host
            # reads this file at any moment, and must never find it empty.
            staged = events.with_name(events.name + ".next")
            staged.write_text(_events(counted[0]))
            os.replace(staged, events)
        return real_spawn(*args, **kwargs)

    monkeypatch.setattr(sd, "_spawn_engine", spawn)


def _codes(unit: dict) -> list[str]:
    return [d["code"] for d in unit["diagnostics"]]


def _killed(unit: dict) -> dict:
    (diagnostic,) = [d for d in unit["diagnostics"] if d["code"] == "engine_killed"]
    return diagnostic


def _record(tmp_path: Path, unit_id: str, outdir: str = "out") -> dict:
    return json.loads((tmp_path / outdir / unit_id / "unit.json").read_text())


# -- the signal, the pool and the host memory -------------------------------- #


def test_sigkill_with_a_rising_counter_is_a_reported_memory_kill(
    tmp_path, monkeypatch, events
):
    _oom_kills_during_engine(monkeypatch, events)
    report = run_local(tmp_path, _request(tmp_path, {"u0": "* kill-signal: 9"}))

    (unit,) = report["units"]
    # What a consumer already reads is what it was.
    assert report["status"] == "error" and report["errored"] == 1
    assert unit["status"] == "error" and unit["exit_code"] == -signal.SIGKILL
    assert unit["timed_out"] is False
    assert _codes(unit)[:2] == ["engine_exit", "engine_killed"]
    assert unit["diagnostics"][0]["message"] == "ngspice exited with code -9"
    # The corner record's object: same keys, same basis value.
    assert unit["memory_kill"] == {
        "basis": KERNEL,
        "workers": 1,
        "host_memory_bytes": HOST,
        "oom_kill_delta": 2,
    }
    message = _killed(unit)["message"]
    assert message.startswith("ngspice was killed by SIGKILL (not by the harness")
    assert "reported memory kill" in message and "rose by 2" in message
    assert message.endswith(POOL_1)
    assert _record(tmp_path, "u0")["result"]["memory_kill"] == unit["memory_kill"]


def test_sigkill_with_a_flat_counter_and_an_oversized_footprint_is_inferred(
    tmp_path, events
):
    request = _request(
        tmp_path, {"u0": "* kill-signal: 9"}, mem_per_worker_mb=OVERSIZED_MB
    )
    (unit,) = run_local(tmp_path, request)["units"]

    assert unit["memory_kill"] == {
        "basis": DECLARED,
        "workers": 1,
        "host_memory_bytes": HOST,
        "mem_per_worker_mb": OVERSIZED_MB,
    }
    message = _killed(unit)["message"]
    assert "probable memory kill (inferred, no kernel evidence)" in message
    assert "1 x 40960 MiB = 40.0 GiB, exceeds the host's 32.0 GiB" in message
    assert message.endswith(POOL_1)


def test_sigkill_with_neither_basis_claims_no_memory_kill(tmp_path, events):
    (unit,) = run_local(tmp_path, _request(tmp_path, {"u0": "* kill-signal: 9"}))[
        "units"
    ]

    assert "memory_kill" not in unit
    assert "memory_kill" not in _record(tmp_path, "u0")["result"]
    # The corner path's generic text, with the pool and the host memory.
    assert _killed(unit)["message"] == TODAY + POOL_1
    assert "memory kill" not in _killed(unit)["message"]
    assert unit["exit_code"] == -signal.SIGKILL and unit["status"] == "error"
    assert _codes(unit) == ["engine_exit", "engine_killed", "engine_output_tail"]


def test_a_kill_counted_after_the_engine_is_reaped_is_not_evidence(
    tmp_path, monkeypatch, events
):
    """A sibling OOM-killed while this unit's transcript is read back: the
    counter rose, but not during this unit's run."""
    real_read = sd._read_stream
    reads = []

    def read(stream_dir, name):
        reads.append(name)
        events.write_text(_events(3 + len(reads)))
        return real_read(stream_dir, name)

    monkeypatch.setattr(sd, "_read_stream", read)
    (unit,) = run_local(tmp_path, _request(tmp_path, {"u0": "* kill-signal: 9"}))[
        "units"
    ]

    assert len(reads) == 2 and unit["exit_code"] == -signal.SIGKILL
    assert "memory_kill" not in unit
    assert _killed(unit)["message"] == TODAY + POOL_1


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_the_message_names_the_pool_the_unit_ran_in(tmp_path, events, backend):
    decks = {"u0": "* kill-signal: 9", "u1": "* kill-exit: 0"}
    report = run_local(
        tmp_path, _request(tmp_path, decks, backend=backend, max_workers=2)
    )

    width = report["environment"]["max_workers"]
    assert width == (2 if backend == "local-parallel" else 1)
    killed, passed = report["units"]
    assert (
        f"; pool width {width}, host memory 32.0 GiB available of 32.0 GiB"
        in (_killed(killed)["message"])
    )
    assert passed["status"] == "pass" and passed["exit_code"] == 0
    assert "engine_killed" not in _codes(passed) and "memory_kill" not in passed


# -- what is never a memory kill --------------------------------------------- #


def test_sigsegv_names_the_signal_and_is_never_a_memory_kill(
    tmp_path, monkeypatch, events
):
    """A crash, even beside a sibling's OOM kill and an oversized footprint."""
    _oom_kills_during_engine(monkeypatch, events)
    request = _request(
        tmp_path, {"u0": "* kill-signal: 11"}, mem_per_worker_mb=OVERSIZED_MB
    )
    (unit,) = run_local(tmp_path, request)["units"]

    assert unit["exit_code"] == -signal.SIGSEGV and unit["status"] == "error"
    assert "memory_kill" not in unit
    message = _killed(unit)["message"]
    assert message.startswith("ngspice was killed by SIGSEGV (not by the harness")
    assert "memory kill" not in message and message.endswith(POOL_1)


@pytest.mark.parametrize(
    ("deck", "timeout_s", "status", "exit_code", "first_code"),
    [
        ("* kill-exit: 3", 30, "error", 3, "engine_exit"),
        ("* kill-sleep: 600", 1, "timeout", None, "timeout"),
    ],
    ids=["exit-3", "unit-timeout"],
)
def test_an_exit_code_and_a_unit_timeout_carry_no_kill_evidence(
    tmp_path,
    monkeypatch,
    events,
    raw_peaks,
    deck,
    timeout_s,
    status,
    exit_code,
    first_code,
):
    _oom_kills_during_engine(monkeypatch, events)
    request = _request(tmp_path, {"u0": deck}, mem_per_worker_mb=OVERSIZED_MB)
    request["decks"][0]["timeout_s"] = timeout_s
    (unit,) = run_local(tmp_path, request)["units"]

    assert (unit["status"], unit["exit_code"]) == (status, exit_code)
    assert _codes(unit)[0] == first_code
    assert "engine_killed" not in _codes(unit)
    assert "memory_kill" not in unit
    # klt's own kill at the timeout still leaves the engine's peak (Linux).
    assert ("peak_rss_bytes" in unit) == LINUX


def test_a_launch_failure_carries_no_kill_evidence_and_no_peak(
    tmp_path, monkeypatch, events, raw_peaks
):
    _oom_kills_during_engine(monkeypatch, events)
    request = _request(tmp_path, {"u0": ""}, mem_per_worker_mb=OVERSIZED_MB)
    # Runnable as far as klt can tell; the launch itself fails.
    engine = Path(request["options"]["ngspice_binary"])
    engine.write_text(f"#!{tmp_path / 'missing-interpreter'}\n", encoding="utf-8")
    (unit,) = run_local(tmp_path, request)["units"]

    assert unit["status"] == "error" and unit["exit_code"] is None
    assert _codes(unit) == ["engine_not_found"]
    assert "memory_kill" not in unit and "peak_rss_bytes" not in unit


def test_a_signal_without_a_bound_pool_is_still_named(tmp_path):
    """A caller of the unit runner that binds no pool gets the signal alone."""
    spawn = sim_decks_engine.EngineSpawn(
        stdout=b"", stderr=b"", exit_code=-signal.SIGKILL, timed_out=False
    )
    watch = sim_decks_kill.Watch(None)

    assert watch.stop(spawn) == {
        "severity": "error",
        "code": "engine_killed",
        "message": TODAY,
    }
    assert watch.fields() == {}
    unnamed = sim_decks_engine.EngineSpawn(
        stdout=b"", stderr=b"", exit_code=-200, timed_out=False
    )
    assert sim_decks_kill.killed_by_signal(unnamed) == "SIG200"
