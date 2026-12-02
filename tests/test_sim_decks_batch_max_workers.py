"""Batch dispatch: ``options.max_workers`` rides the staged request (#5332),
and so does ``options.mem_per_worker_mb`` (#8373) -- the worker's own
``local-parallel`` pool then obeys the memory cap the client validated."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from klayout_tools import sim, sim_decks
from klayout_tools import sim_memory_cap as mc
from klayout_tools.cli import main
from klayout_tools.sim_decks_pool import POOL_DIAGNOSTIC_KEY
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    run_local,
    write_request,
    write_stub_engine,
)
from test_sim_decks_memory_cap import (
    CONSTRAINED_MB,
    GIB,
    _capped_width,
    _meminfo,
    _peak_overlap,
)


@pytest.mark.parametrize("max_workers", [None, 1, 8])
def test_max_workers_rides_the_staged_request_not_the_job_shape(
    tmp_path, monkeypatch, max_workers
):
    """An explicit options.max_workers changes only the staged request's
    options -- the job command and sizing are identical."""
    write_stub_engine(tmp_path)
    fleet = install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )
    request = batch_deck_request(tmp_path)
    if max_workers is not None:
        request.setdefault("options", {})["max_workers"] = max_workers
    run_local(tmp_path, request, outdir="batch-out")
    spec = fleet.spec
    staged = json.loads(
        next(i.content for i in spec.inputs if i.name == "request.json")
    )
    assert staged["options"].get("max_workers") == max_workers
    assert spec.cores_per_job == 8
    assert spec.timeout_seconds == 30 + 120 + 120
    assert 'klt sim "$EDA_INPUT_DIR/request.json"' in spec.cmd
    assert "--backend local-parallel --format json" in spec.cmd


@pytest.mark.parametrize(
    ("backend", "requested", "flag", "cap", "expected"),
    [
        ("local-parallel", 8, None, 8, 8),
        ("local-parallel", 8, 2, 8, 2),
        ("local-parallel", None, None, 8, 3),
        ("local-parallel", 8, None, 4, 4),
        ("local", 8, None, 8, 1),
    ],
)
def test_deck_cli_selects_the_actual_pool(
    tmp_path, monkeypatch, capsys, backend, requested, flag, cap, expected
):
    request = deck_request(tmp_path, backend=backend)
    request["decks"] = [{"id": f"u{i}", "deck": "deck.spice"} for i in range(8)]
    if requested is not None:
        request["options"]["max_workers"] = requested
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, str(cap))
    monkeypatch.setattr(sim, "_default_max_workers", lambda: 3)
    args = ["sim", str(write_request(tmp_path, request)), "--format", "json"]
    if flag is not None:
        args += ["--max-workers", str(flag)]
    with patch.object(
        sim_decks, "ThreadPoolExecutor", wraps=ThreadPoolExecutor
    ) as pool:
        assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] == 8
    assert report["environment"]["max_workers"] == expected
    if backend == "local":
        pool.assert_not_called()
    else:
        pool.assert_called_once_with(max_workers=expected)


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "4"])
def test_invalid_json_count_is_refused_before_running_a_deck(tmp_path, value):
    request = deck_request(tmp_path, backend="local-parallel")
    request["options"]["max_workers"] = value
    with patch.object(sim_decks, "run_deck_unit") as run_unit:
        with pytest.raises(
            sim.SimError, match=r"options\.max_workers must be a positive integer"
        ):
            run_local(tmp_path, request)
        run_unit.assert_not_called()


@pytest.mark.parametrize(("flag", "expected"), [(None, 8), (3, 3)])
def test_staged_worker_consumes_the_effective_count(
    tmp_path, monkeypatch, flag, expected
):
    fleet = install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )
    request = batch_deck_request(tmp_path)
    request["options"]["max_workers"] = 8
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "8")
    monkeypatch.setattr(sim, "_default_max_workers", lambda: 2)
    report = sim.run_sim(str(write_request(tmp_path, request)), max_workers=flag)
    staged = json.loads(
        next(item.content for item in fleet.spec.inputs if item.name == "request.json")
    )
    assert staged["options"]["max_workers"] == expected
    assert report["environment"]["max_workers"] == expected


def _sleeping_deck_batch(tmp_path, **options):
    """A batch deck list of twelve units whose stub deck holds 0.2 s, on a
    pool that would otherwise be the eight ``max_workers`` asks for."""
    request = batch_deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text("* stub-sleep: 0.2\n", encoding="utf-8")
    request["decks"] = [
        {"id": f"u{i}", "deck": "deck.spice", "outputs": []} for i in range(12)
    ]
    request["options"].update(max_workers=8, **options)
    return request


@pytest.mark.parametrize("mem_per_worker_mb", [None, 1024, 4616.5])
def test_mem_per_worker_mb_rides_the_staged_request_not_the_job_shape(
    tmp_path, monkeypatch, mem_per_worker_mb
):
    write_stub_engine(tmp_path)
    fleet = install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )
    request = batch_deck_request(tmp_path)
    if mem_per_worker_mb is not None:
        request.setdefault("options", {})["mem_per_worker_mb"] = mem_per_worker_mb
    run_local(tmp_path, request, outdir="batch-out")
    spec = fleet.spec
    staged = json.loads(
        next(i.content for i in spec.inputs if i.name == "request.json")
    )
    assert staged["options"].get("mem_per_worker_mb") == mem_per_worker_mb
    assert spec.cores_per_job == 8
    assert spec.timeout_seconds == 30 + 120 + 120
    assert 'klt sim "$EDA_INPUT_DIR/request.json"' in spec.cmd
    assert "--backend local-parallel --format json" in spec.cmd


def test_staged_worker_pool_obeys_the_forwarded_option(tmp_path, monkeypatch, capsys):
    """The fake fleet runs the staged request through the real worker: its
    ``local-parallel`` pool is the memory-capped width, that width is what
    the client's report carries, and it is not a pool *mismatch*."""
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    state = _peak_overlap(monkeypatch)
    install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    request = _sleeping_deck_batch(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    report = run_local(tmp_path, request, outdir="batch-out")
    expected = _capped_width()
    assert expected < 8
    assert report["passed"] == 12
    assert report["backend"] == "batch"
    environment = report["environment"]
    assert environment["max_workers"] == expected
    assert environment["mem_per_worker_mb"] == CONSTRAINED_MB
    assert environment["memory_cap"] == {
        "workers": expected,
        "available_bytes": 32 * GIB,
    }
    assert state["peak"] == expected
    assert POOL_DIAGNOSTIC_KEY not in environment["remote"]
    assert "options.max_workers asked for" not in capsys.readouterr().err


def test_host_clamp_below_the_memory_cap_is_still_a_pool_diagnostic(
    tmp_path, monkeypatch, capsys
):
    """The memory cap allowed six, the worker's ``KLT_SIM_MAX_WORKERS`` gave
    two: that narrower pool is not what the request asked for, so the
    #8243 diagnostic still names it."""
    monkeypatch.setenv(sim.MAX_WORKERS_ENV, "2")
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    request = _sleeping_deck_batch(tmp_path, mem_per_worker_mb=CONSTRAINED_MB)
    report = run_local(tmp_path, request, outdir="batch-out")
    environment = report["environment"]
    assert environment["max_workers"] == 2
    assert environment["memory_cap"]["workers"] == _capped_width() == 6
    diagnostic = environment["remote"][POOL_DIAGNOSTIC_KEY]
    assert (diagnostic["requested"], diagnostic["observed"]) == (8, 2)
    assert f"klt sim: warning: {diagnostic['message']}" in capsys.readouterr().err


@pytest.mark.parametrize("value", [0, -1, "x", True])
def test_invalid_option_is_refused_before_any_upload(tmp_path, monkeypatch, value):
    fleet = install_fake_batch(
        monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"})
    )
    request = batch_deck_request(tmp_path)
    request["options"]["mem_per_worker_mb"] = value
    with pytest.raises(
        sim.SimError, match="mem_per_worker_mb must be a positive number"
    ):
        run_local(tmp_path, request, outdir="batch-out")
    assert fleet.spec is None
