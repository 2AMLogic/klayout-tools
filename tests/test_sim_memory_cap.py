"""Memory-aware ``local-parallel`` pool cap and ``environment.max_workers``
(issue #8348, Part B).

Every memory reading here is a synthetic ``/proc/meminfo`` written to
``tmp_path``; no test depends on this host's memory, and no engine runs
(``subprocess.run`` is the fake from ``test_sim.py``).
"""

from __future__ import annotations

import subprocess
import sys
from unittest.mock import Mock

import pytest

from helpers.subprocess_fakes import fake_completed, measure_pool_overlap
from klayout_tools import sim, sim_batch
from klayout_tools import sim_memory_cap as mc
from klayout_tools.sim_errors import SimError
from test_sim import _STUB_VERSION_BANNER, _threads_request

GIB = 1024**3
#: The reporter's measured per-unit peak, 4.84 GB, in the option's MiB unit.
PER_WORKER_MB = 4.84e9 / mc.MB


def test_default_max_workers_derives_from_cpu_count(monkeypatch):
    # Pinned to "no host cap" (issue #2286) so the derived-default contract is
    # asserted on its own terms even when the box running pytest exports
    # `KLT_SIM_MAX_WORKERS` -- which is exactly what that feature asks a
    # shared box to do.
    monkeypatch.delenv(mc.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc.os, "cpu_count", lambda: 32)
    assert mc._default_max_workers() == 4

    monkeypatch.setattr(mc.os, "cpu_count", lambda: 1)
    assert mc._default_max_workers() == 1

    monkeypatch.setattr(mc.os, "cpu_count", lambda: None)
    assert mc._default_max_workers() == 1


def test_pool_helpers_run_without_importing_sim(monkeypatch):
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    probe = """
import sys
from klayout_tools import sim_memory_cap as mc

assert mc.resolve_pool("local-parallel", None, {}, None, resolve=lambda _: 3,
                       notice=print) == (None, {"max_workers": 3})
assert "klayout_tools.sim" not in sys.modules
assert mc.resolve_pool("local-parallel", 4, {}, None) == (4, {"max_workers": 2})
assert mc.resolve_deck_pool("local-parallel", 4, {}) == (2, {"max_workers": 2})
assert "klayout_tools.sim" not in sys.modules
"""
    subprocess.run([sys.executable, "-c", probe], check=True)


def _meminfo(tmp_path, *, total_kib, available_kib=None):
    lines = [f"MemTotal:       {total_kib} kB", "MemFree:         1024 kB"]
    if available_kib is not None:
        lines.append(f"MemAvailable:   {available_kib} kB")
    path = tmp_path / "meminfo"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def _resolve_pool(tmp_path, max_workers, options, *, hosts=1, available=32 * GIB):
    notices: list[str] = []
    meminfo = _meminfo(
        tmp_path, total_kib=32 * GIB // 1024, available_kib=available // 1024
    )
    result = mc.resolve_pool(
        "local-parallel",
        max_workers,
        options,
        hosts,
        resolve=lambda requested: 8 if requested is None else requested,
        notice=notices.append,
        meminfo_path=meminfo,
    )
    return result, notices


# -- reading memory ---------------------------------------------------------- #


def test_reads_mem_available_in_bytes(tmp_path):
    path = _meminfo(tmp_path, total_kib=33554432, available_kib=30000000)
    assert mc.read_available_bytes(path) == 30000000 * 1024


def test_falls_back_to_mem_total(tmp_path):
    path = _meminfo(tmp_path, total_kib=33554432)
    assert mc.read_available_bytes(path) == 33554432 * 1024


def test_unreadable_meminfo_is_none(tmp_path):
    assert mc.read_available_bytes(str(tmp_path / "absent")) is None


@pytest.mark.parametrize("parallel", [False, True], ids=["local", "local-parallel"])
@pytest.mark.parametrize(
    "probe_abort",
    [None, {"code": "timeout_budget_unreachable", "message": "probe cancelled sweep"}],
    ids=["dispatch", "cancel"],
)
def test_local_backend_memory_setup(tmp_path, monkeypatch, parallel, probe_abort):
    monkeypatch.setenv(mc.MAX_WORKERS_ENV, "1")
    resolve = Mock(wraps=mc.resolve_max_workers)
    read_memory = Mock(wraps=mc.read_meminfo_bytes)
    monkeypatch.setattr(mc, "resolve_max_workers", resolve)
    monkeypatch.setattr(mc, "read_meminfo_bytes", read_memory)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path, total_kib=33554432))
    run_corner = Mock(return_value=({}, None))
    monkeypatch.setattr(sim, "_run_corner_with_retry", run_corner)
    points = [sim.CornerPoint(None, {}, t) for t in (10, 20, 30)]

    sim._run_local(
        parallel=parallel,
        corner_points=points,
        probe_abort=probe_abort,
        netlist_path="body.spice",
        models_lib=None,
        analysis={"kind": "op"},
        measurements_spec=[],
        timeout_s=10,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path),
        max_workers=3,
        request={},
    )

    assert resolve.call_count == (1 if parallel else 0)
    assert read_memory.call_count == (1 if probe_abort is None else 0)
    assert run_corner.call_count == (len(points) if probe_abort is None else 0)


# -- the formula ------------------------------------------------------------ #


def test_reported_instance_is_capped_by_the_formula(tmp_path):
    """32 GiB, 4.84 GB per worker, 8 requested -- asserted against the
    headroom constant, not a hand-computed width."""
    (workers, env), notices = _resolve_pool(
        tmp_path, 8, {"mem_per_worker_mb": PER_WORKER_MB}
    )
    expected = int((32 * GIB - mc.HEADROOM_BYTES) // (PER_WORKER_MB * mc.MB))
    assert expected < 8
    assert workers == expected
    assert env == {
        "max_workers": expected,
        "mem_per_worker_mb": PER_WORKER_MB,
        "memory_cap": {"workers": expected, "available_bytes": 32 * GIB},
    }
    assert len(notices) == 1
    assert "max_workers=8" in notices[0] and f"to {expected}." in notices[0]
    assert str(32 * GIB) in notices[0]


def test_never_raises_an_explicit_pool(tmp_path):
    (workers, env), notices = _resolve_pool(tmp_path, 2, {"mem_per_worker_mb": 100})
    assert workers == 2
    assert env["max_workers"] == 2 and env["memory_cap"]["workers"] > 2
    assert notices == []


def test_caps_the_cpu_default_too(tmp_path):
    (workers, env), _ = _resolve_pool(
        tmp_path, None, {"mem_per_worker_mb": 8 * 1024}, available=20 * GIB
    )
    assert workers == env["max_workers"] == 2  # (20 - 2) GiB / 8 GiB


def test_floor_of_one_worker(tmp_path):
    (workers, _), notices = _resolve_pool(
        tmp_path, 8, {"mem_per_worker_mb": 64 * 1024}, available=GIB
    )
    assert workers == 1 and len(notices) == 1


def test_concurrent_local_shards_share_the_memory(tmp_path):
    (workers, env), _ = _resolve_pool(
        tmp_path, 8, {"mem_per_worker_mb": 1024}, hosts=2, available=10 * GIB
    )
    assert workers == env["memory_cap"]["workers"] == 4  # (10 - 2) GiB / 1 / 2


def test_unset_option_leaves_the_pool_alone(tmp_path):
    (workers, env), notices = _resolve_pool(tmp_path, None, {})
    assert workers is None
    assert env == {"max_workers": 8}
    assert notices == []


def test_unreadable_meminfo_leaves_the_pool_and_says_so(tmp_path):
    notices: list[str] = []
    workers, env = mc.resolve_pool(
        "local-parallel",
        6,
        {"mem_per_worker_mb": 100},
        1,
        resolve=lambda requested: requested,
        notice=notices.append,
        meminfo_path=str(tmp_path / "absent"),
    )
    assert workers == 6
    assert env == {"max_workers": 6, "mem_per_worker_mb": 100}
    assert len(notices) == 1 and "unreadable" in notices[0]


@pytest.mark.parametrize("backend", ["remote", "batch"])
def test_offhost_backends_report_nothing_client_side(backend):
    assert mc.resolve_pool(backend, 5, {"mem_per_worker_mb": 100}, 1) == (5, {})


def test_local_backend_reports_one_worker():
    assert mc.resolve_pool("local", None, {}, 1) == (None, {"max_workers": 1})


@pytest.mark.parametrize("value", [0, -1, "x", True, float("inf"), float("nan")])
def test_invalid_option_is_an_application_error(value):
    with pytest.raises(SimError, match="mem_per_worker_mb"):
        mc.resolve_pool("batch", None, {"mem_per_worker_mb": value}, 1)


# -- wired into run_sim ------------------------------------------------------ #


def _peak_overlap(monkeypatch, width):
    """Fake engine that records how many corners run at once."""
    state, running = measure_pool_overlap(monkeypatch, sim, width)
    real_run = sim.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "-o" not in cmd and "--version" not in cmd:  # provenance (git), not ngspice
            return real_run(cmd, *args, **kwargs)
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        with running():
            with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
                handle.write("")
            return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return state


def _six_corner_request(tmp_path, backend, options):
    path = _threads_request(tmp_path, backend, options)
    text = path.read_text().replace("[1.0, 1.5, 1.8]", "[1.0, 1.1, 1.2, 1.3, 1.4, 1.5]")
    path.write_text(text)
    return path


def test_run_sim_pool_obeys_the_memory_cap(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(
        mc, "MEMINFO_PATH", _meminfo(tmp_path, total_kib=6 * GIB // 1024)
    )
    state = _peak_overlap(monkeypatch, 4)
    request = _six_corner_request(
        tmp_path, "local-parallel", {"max_workers": 6, "mem_per_worker_mb": 1024}
    )
    report = sim.run_sim(str(request))
    environment = report["environment"]
    assert environment["max_workers"] == 4  # (6 - 2) GiB / 1 GiB
    assert environment["memory_cap"] == {"workers": 4, "available_bytes": 6 * GIB}
    assert environment["mem_per_worker_mb"] == 1024
    assert state["peak"] == 4
    assert capsys.readouterr().err.count("capping the local-parallel worker pool") == 1


def test_run_sim_reports_the_pool_without_the_option(tmp_path, monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    state = _peak_overlap(monkeypatch, 3)
    request = _six_corner_request(tmp_path, "local-parallel", {"max_workers": 3})
    environment = sim.run_sim(str(request))["environment"]
    assert environment["max_workers"] == 3
    assert "memory_cap" not in environment and "mem_per_worker_mb" not in environment
    assert state["peak"] == 3


def test_run_sim_local_reports_one_worker(tmp_path, monkeypatch):
    _peak_overlap(monkeypatch, 1)
    request = _six_corner_request(tmp_path, "local", {})
    assert sim.run_sim(str(request))["environment"]["max_workers"] == 1


def test_host_cap_below_memory_cap_wins(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    monkeypatch.setattr(
        mc, "MEMINFO_PATH", _meminfo(tmp_path, total_kib=6 * GIB // 1024)
    )
    state = _peak_overlap(monkeypatch, 2)
    request = _six_corner_request(
        tmp_path, "local-parallel", {"max_workers": 6, "mem_per_worker_mb": 1024}
    )
    environment = sim.run_sim(str(request))["environment"]
    assert environment["max_workers"] == 2
    assert environment["memory_cap"]["workers"] == 4
    assert state["peak"] == 2
    err = capsys.readouterr().err
    assert err.count(sim.MAX_WORKERS_ENV) == 1
    assert "capping the local-parallel worker pool" not in err


# -- runner-feature registry -------------------------------------------------- #


def test_mem_per_worker_mb_is_an_untagged_registry_row():
    """#8445: the option (#8348 / PR #8367, d04612718) has no runner release
    yet, so its row is a None placeholder that gates nothing. Pinning a
    version here also needs a _RELEASED_FEATURE_DETECTORS row and a decision
    on _MANDATORY_RUNNER_FEATURES membership."""
    assert (
        sim_batch.REQUEST_FEATURE_MIN_RUNNER_VERSION["options.mem_per_worker_mb"]
        is None
    )


def test_mem_per_worker_mb_row_gates_nothing_until_pinned():
    request = {"options": {"mem_per_worker_mb": 1024}}
    assert sim_batch._request_features(request) == []
