"""Per-corner bisection history, including the offline batch path (#12570)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim, sim_search_progress
from klayout_tools.sim_reassess import reassess_report
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
)
from test_sim_search import _request

pytestmark = [pytest.mark.usefixtures("real_build_identity_git"), SKIP_NO_NGSPICE]

_BODY = ".param drive=0 rload=1\nIb 0 x {drive}\nR1 x 0 {rload}\n"
_SEARCH = {
    "lo": 0,
    "hi": 1,
    "tol": 0.125,
    "max_iter": 3,
    "analysis": {"kind": "op"},
    "predicate": {"expr": "v(x) > 0.3"},
}
_TRIP = {"name": "trip", "search": {**_SEARCH, "param": "drive"}}
_FALLING = {
    "name": "falling",
    "search": {
        **_SEARCH,
        "source": "Ib",
        "predicate": {"expr": "v(x) < 0.3"},
        "direction": "falling",
    },
}


def _replay(search):
    low, high, *midpoints = search["probes"]
    assert low["round"] == high["round"] == 0
    assert low["predicate"] is not high["predicate"]
    for i, probe in enumerate(midpoints, 1):
        assert probe["round"] == i
        assert probe["input"] == (low["input"] + high["input"]) / 2
        if probe["predicate"] is low["predicate"]:
            low = probe
        else:
            high = probe
    assert len(midpoints) == search["iterations"] == 3
    assert (low["input"], high["input"]) == (search["lo"], search["hi"])


def test_real_ngspice_replay_per_corner_and_search(tmp_path, monkeypatch):
    request = _request(
        tmp_path,
        [_TRIP, {"name": "initial", "expr": "v(x)"}, _FALLING],
        body=_BODY,
        corners={"params": {"rload": [1, 2]}},
    )
    launches = []
    run = sim.subprocess.run

    def count_runs(cmd, *args, **kwargs):
        if "-b" in cmd and "-o" in cmd:
            launches.append(cmd[cmd.index("-b") + 1])
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", count_runs)
    local = sim.run_sim(str(request))
    assert len(launches) == 2
    parallel = sim.run_sim(str(request), backend="local-parallel", max_workers=2)
    assert len(launches) == 4
    assert [c["measurements"] for c in local["corners"]] == [
        c["measurements"] for c in parallel["corners"]
    ]

    assert [c["params"]["rload"] for c in local["corners"]] == [1, 2]
    for corner in local["corners"]:
        assert corner["status"] == "pass", corner["diagnostics"]
        assert corner["artifacts"]["log"] is None
        trip, initial, falling = corner["measurements"]
        assert "search" not in initial
        first = corner["params"]["rload"] == 1
        expected = [
            (0, False),
            (1, True),
            (0.5, True),
            (0.25, not first),
            (0.375, True) if first else (0.125, False),
        ]
        for measurement in (trip, falling):
            search = measurement["search"]
            _replay(search)
            assert measurement["value"] == (0.3125 if first else 0.1875)
            for probe, (x, result) in zip(search["probes"], expected, strict=True):
                assert probe["input"] == x
                assert probe["predicate"] is (
                    result if measurement is trip else not result
                )


def test_matching_init_output_is_not_a_probe(tmp_path):
    options = {
        "keep_artifacts": True,
        "ngspice_init": ["echo klt_s0_probe 42 0.875 1"],
    }
    request = _request(tmp_path, [_TRIP], body=_BODY, options=options)

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "out"))

    (corner,) = report["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    log = Path(corner["artifacts"]["log"]).read_text()
    assert log.index("klt_s0_probe 42 0.875 1") < log.index("klt_s0_begin")
    (trip,) = corner["measurements"]
    assert trip["value"] == 0.3125
    _replay(trip["search"])


_TRAN = {"kind": "tran", "args": "1n 10n"}


@pytest.mark.parametrize("probe", [{"kind": "op"}, _TRAN], ids=["op", "tran"])
@pytest.mark.parametrize("target", [{"param": "drive"}, {"source": "Ib"}])
@pytest.mark.parametrize("name", ["const.klt_s0_x", "bias"])
def test_search_output_cannot_replace_a_measurement(tmp_path, name, target, probe):
    bias = {
        "name": name,
        "spice": f".meas tran {name} find v(x) at=5n",
        "limits": {"min": 0.1},
    }
    trip = {"name": "trip", "search": {**_SEARCH, **target, "analysis": probe}}
    request = _request(tmp_path, [bias, trip], body=_BODY, analysis=_TRAN)

    (corner,) = sim.run_sim(str(request))["corners"]

    bias, trip = corner["measurements"]
    assert bias["value"] == 0
    assert bias["status"] == corner["status"] == "fail"
    assert trip["value"] == 0.3125 and trip["status"] == "pass"
    _replay(trip["search"])


_RAMP = ".param top=1\nV1 x 0 PWL(0 0 10n {top})\nR1 x 0 1\n"
_HALF = {"name": "half", "spice": ".meas tran half when v(x)=0.5 rise=1"}
_TOP = {
    "name": "top",
    "search": {
        **_SEARCH,
        "param": "top",
        "analysis": _TRAN,
        "predicate": {"expr": "v(x) > 0.3"},
    },
}


def test_probe_miss_is_not_a_measurement_miss(tmp_path, monkeypatch):
    options = {"keep_artifacts": True}
    request = _request(
        tmp_path, [_HALF, _TOP], body=_RAMP, analysis=_TRAN, options=options
    )

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    assert corner["status"] == "pass", corner["diagnostics"]
    half, top = corner["measurements"]
    assert half["value"] == pytest.approx(5e-9)
    _replay(top["search"])
    log = Path(corner["artifacts"]["log"]).read_text()
    assert "measure  half  when(WHEN) : out of interval" in log

    # Older reports lost this value to a probe's miss. The retained log does not
    # show that the main analysis missed its target.
    with monkeypatch.context() as patch:
        patch.setattr(sim_search_progress, "log_before_searches", lambda _, log: log)
        report = sim.run_sim(str(request))
    assert report["corners"][0]["measurements"][0]["value"] is None
    archive = tmp_path / "report.json"
    archive.write_text(json.dumps(report))
    (row,) = reassess_report(str(request), str(archive), ["half"])["reassess"][
        "candidates"
    ]
    assert (row["outcome"], row["reason"]) == ("retained", "not_a_window_miss")


def test_oversized_begin_marker_is_ordinary_output(tmp_path):
    options = {"ngspice_init": ["echo klt_s" + "1" * 4301 + "_begin"]}
    request = _request(tmp_path, [_TRIP], body=_BODY, options=options)

    (corner,) = sim.run_sim(str(request))["corners"]

    assert corner["status"] == "pass", corner["diagnostics"]
    (trip,) = corner["measurements"]
    assert trip["value"] == 0.3125
    _replay(trip["search"])


@pytest.mark.parametrize(
    "target, name, valid",
    [("param", "missing", _TRIP), ("source", "Imissing", _FALLING)],
)
def test_rejected_target_does_not_hide_another_search(tmp_path, target, name, valid):
    missing = {"name": "bad", "search": {**_SEARCH, target: name}}
    request = _request(tmp_path, [missing, valid], body=_BODY)

    (corner,) = sim.run_sim(str(request))["corners"]

    failed, trip = corner["measurements"]
    assert failed["status"] == "error" and failed["value"] is None
    assert "search" not in failed  # Neither input reached the circuit.
    assert any(
        d["message"].startswith("[search_probe_failed]") and name in d["message"]
        for d in corner["diagnostics"]
    )
    assert trip["status"] == "pass"
    assert trip["value"] == 0.3125
    _replay(trip["search"])


def test_batch_returns_worker_history_in_one_job(tmp_path, monkeypatch):
    request = _request(tmp_path, [_TRIP], body=_BODY)
    worker = sim.run_sim(str(request), backend="local-parallel")
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": json.dumps(worker)}
    _install_fake_batch_transport(monkeypatch, runner=runner)

    batch = _batch_request(tmp_path)["batch"]
    request = _request(tmp_path, [_TRIP], body=_BODY, backend="batch", batch=batch)
    report = sim.run_sim(str(request))

    assert len(runner.argvs_matching("launch", "--apply")) == 1
    (trip,) = report["corners"][0]["measurements"]
    _replay(trip["search"])


@pytest.mark.parametrize(
    "expr, reason, results",
    [
        ("v(x) > 3", "search_bracket_invalid", [False, False]),
        ("v(nope) > 0.3", "search_probe_failed", [None]),
    ],
)
def test_failed_search_only_reports_attempted_probes(tmp_path, expr, reason, results):
    search = {**_TRIP["search"], "predicate": {"expr": expr}}
    request = _request(tmp_path, [{**_TRIP, "search": search}], body=_BODY)

    (corner,) = sim.run_sim(str(request))["corners"]

    (trip,) = corner["measurements"]
    assert trip["value"] is None and trip["status"] == corner["status"] == "error"
    assert any(d["message"].startswith(f"[{reason}]") for d in corner["diagnostics"])
    assert trip["search"]["iterations"] == 0
    assert trip["search"]["converged"] is False
    assert trip["search"]["probes"] == [
        {"round": 0, "input": i, "predicate": result}
        for i, result in enumerate(results)
    ]
