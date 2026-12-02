"""The deck-list path obeys ``options.mem_per_worker_mb`` (issue #8373).

The corner path applies the memory cap in ``sim._prepare_sim_request``; a
deck list sizes its own ``local-parallel`` pool, so it applies the same
:func:`sim_memory_cap.resolve_pool` where that pool is built
(:func:`sim_memory_cap.resolve_deck_pool`). Every memory reading here is a
synthetic ``/proc/meminfo``; the engine is the ``test_sim_decks`` stub, and
each deck holds ``* stub-sleep`` long enough to observe how many ``ngspice
-b`` processes are live at once (the #8367 method, taken at the deck path's
engine-spawn seam).
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import pytest

from klayout_tools import sim, sim_decks
from klayout_tools import sim_memory_cap as mc
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_decks import deck_request, run_local, write_request

GIB = 1024**3
#: The reporter's measured per-unit peak (4.84 GB, #8348) in the option's
#: MiB unit: on 32 GiB that is a pool of 6, where eight ran before.
CONSTRAINED_MB = 4.84e9 / mc.MB
#: The deck report's ``environment`` keys before #8373 (origin/main), for
#: the unset-option control.
ORIGIN_MAIN_ENVIRONMENT = {
    "engine",
    "engine_host",
    "engine_version",
    "klt_version",
    "max_workers",
    "ngspice_binary",
}


def _meminfo(tmp_path, *, available=32 * GIB):
    path = tmp_path / "meminfo"
    path.write_text(
        f"MemTotal: {32 * GIB // 1024} kB\nMemAvailable: {available // 1024} kB\n",
        encoding="utf-8",
    )
    return str(path)


def _twelve_decks(tmp_path, backend="local-parallel", **options):
    """Twelve units of a deck that holds 0.2 s, on a pool that would
    otherwise be the eight ``max_workers`` asks for."""
    request = deck_request(tmp_path, backend=backend)
    (tmp_path / "deck.spice").write_text("* stub-sleep: 0.2\n", encoding="utf-8")
    request["decks"] = [
        {"id": f"u{i}", "deck": "deck.spice", "outputs": []} for i in range(12)
    ]
    request["options"].update(max_workers=8, **options)
    return request


def _peak_overlap(monkeypatch):
    """How many ``ngspice -b`` processes are live at once: the engine spawn
    is synchronous, so the overlap of :func:`sim_decks._spawn_engine` calls
    across the worker threads is the overlap of the engine processes."""
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}
    real_spawn = sim_decks._spawn_engine

    def spawn(*args, **kwargs):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        try:
            return real_spawn(*args, **kwargs)
        finally:
            with lock:
                state["now"] -= 1

    monkeypatch.setattr(sim_decks, "_spawn_engine", spawn)
    return state


@pytest.fixture(autouse=True)
def _uncapped_host(monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)


def _capped_width(available=32 * GIB, per_worker_mb=CONSTRAINED_MB):
    """The pool the merged formula gives, asserted against the headroom
    constant rather than a hand-computed width."""
    return int((available - mc.HEADROOM_BYTES) // (per_worker_mb * mc.MB))


def test_capped_pool_is_the_reported_width_and_the_one_that_ran(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    report = run_local(
        tmp_path, _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    )
    expected = _capped_width()
    assert expected < 8
    assert report["passed"] == 12
    environment = report["environment"]
    assert environment["max_workers"] == expected
    assert environment["mem_per_worker_mb"] == CONSTRAINED_MB
    assert environment["memory_cap"] == {
        "workers": expected,
        "available_bytes": 32 * GIB,
    }
    assert state["peak"] == expected
    err = capsys.readouterr().err
    assert err.count("capping the local-parallel worker pool") == 1
    assert "max_workers=8" in err and f"to {expected}." in err


def test_roomy_memory_leaves_the_pool_alone(tmp_path, monkeypatch, capsys):
    """Same request, a footprint the host has room for eight of: the cap
    is reported, and narrows nothing."""
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    report = run_local(tmp_path, _twelve_decks(tmp_path, mem_per_worker_mb=64))
    environment = report["environment"]
    assert environment["max_workers"] == 8
    assert environment["memory_cap"]["workers"] == _capped_width(per_worker_mb=64) > 8
    assert state["peak"] == 8
    assert "capping" not in capsys.readouterr().err


def test_unset_option_is_the_origin_main_report(tmp_path, monkeypatch, capsys):
    state = _peak_overlap(monkeypatch)
    report = run_local(tmp_path, _twelve_decks(tmp_path))
    environment = report["environment"]
    assert set(environment) == ORIGIN_MAIN_ENVIRONMENT
    assert environment["max_workers"] == 8
    assert state["peak"] == 8
    assert capsys.readouterr().err == ""


def test_cpu_default_is_capped_too(tmp_path, monkeypatch):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    monkeypatch.setattr(sim, "_default_max_workers", lambda: 8)
    state = _peak_overlap(monkeypatch)
    request = _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    del request["options"]["max_workers"]
    environment = run_local(tmp_path, request)["environment"]
    assert environment["max_workers"] == _capped_width()
    assert state["peak"] == _capped_width()


def test_local_backend_stays_serial_without_the_cap_fields(tmp_path, monkeypatch):
    """``1`` on ``local``, and -- as on the corner path -- no cap fields: a
    serial run has no pool for the option to bound."""
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    request = _twelve_decks(tmp_path, backend="local", mem_per_worker_mb=CONSTRAINED_MB)
    (tmp_path / "deck.spice").write_text("* caller-composed deck\n", encoding="utf-8")
    with patch.object(
        sim_decks, "ThreadPoolExecutor", wraps=ThreadPoolExecutor
    ) as pool:
        environment = run_local(tmp_path, request)["environment"]
    assert environment["max_workers"] == 1
    assert "mem_per_worker_mb" not in environment and "memory_cap" not in environment
    pool.assert_not_called()


def test_host_cap_below_memory_cap_wins(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    request = _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    environment = run_local(tmp_path, request)["environment"]
    assert environment["max_workers"] == 2
    assert environment["memory_cap"]["workers"] == _capped_width() == 6
    assert state["peak"] == 2
    err = capsys.readouterr().err
    assert err.count(sim.MAX_WORKERS_ENV) == 1
    assert "capping the local-parallel worker pool" not in err


def test_unreadable_meminfo_leaves_the_pool_and_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mc, "MEMINFO_PATH", str(tmp_path / "absent"))
    state = _peak_overlap(monkeypatch)
    request = _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    environment = run_local(tmp_path, request)["environment"]
    assert environment["max_workers"] == 8
    assert environment["mem_per_worker_mb"] == CONSTRAINED_MB
    assert "memory_cap" not in environment
    assert state["peak"] == 8
    err = capsys.readouterr().err
    assert err.count("klt: notice:") == 1 and "unreadable" in err


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize("value", [0, -1, "x", True, float("inf"), float("nan")])
def test_invalid_option_is_refused_before_any_deck_runs(
    tmp_path, monkeypatch, backend, value
):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    spawn = Mock()
    monkeypatch.setattr(sim_decks, "_spawn_engine", spawn)
    request = _twelve_decks(tmp_path, backend=backend, mem_per_worker_mb=value)
    with pytest.raises(SimError, match="mem_per_worker_mb must be a positive number"):
        run_local(tmp_path, request)
    spawn.assert_not_called()


def test_cli_flag_pool_is_capped_and_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    request = _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    del request["options"]["max_workers"]
    path = write_request(tmp_path, request)
    argv = ["sim", str(path), "--backend", "local-parallel", "--format", "json"]
    assert main([*argv, "--max-workers", "8"]) == 0
    out, err = capsys.readouterr()
    environment = json.loads(out)["environment"]
    assert environment["max_workers"] == _capped_width()
    assert state["peak"] == _capped_width()
    assert err.count("capping the local-parallel worker pool") == 1


def test_worker_max_workers_argument_is_capped_by_the_staged_option(
    tmp_path, monkeypatch
):
    """The worker's own ``--max-workers`` (``$EDA_PHYSICAL_CORES``, or the
    staged ``options.max_workers``) is a pool the forwarded option bounds."""
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    request = _twelve_decks(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    del request["options"]["max_workers"]
    path = write_request(tmp_path, request)
    report = sim_decks.run_deck_request(
        json.loads(path.read_text(encoding="utf-8")),
        request_dir=str(tmp_path),
        backend="local-parallel",
        max_workers=8,
        artifacts_dir=str(tmp_path / "out"),
    )
    environment = report["environment"]
    assert environment["max_workers"] == _capped_width()
    assert environment["memory_cap"]["workers"] == _capped_width()
    assert state["peak"] == _capped_width()


def test_cap_notice_is_per_run_not_per_process(tmp_path, monkeypatch, capsys):
    """Two deck runs in one process are told about the clamp once each (the
    corner path's ``run_sim`` resets the dedupe the same way)."""
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    request = deck_request(tmp_path, backend="local-parallel")
    request["options"].update(max_workers=8, mem_per_worker_mb=CONSTRAINED_MB)
    for _ in range(2):
        assert run_local(tmp_path, request)["passed"] == 2
        err = capsys.readouterr().err
        assert err.count("capping the local-parallel worker pool") == 1
