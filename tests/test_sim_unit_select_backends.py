"""Backends of a ``klt sim --corner`` selection (issue #12548).

Split out of ``tests/test_sim_unit_select.py`` (per-file size ratchet): the
one-unit probe's backend resolution, local sharding and resume of a selected
run, and the fake-transport proof that a ``batch`` worker receives the
selection (the request's own ``_regrade`` document) and returns exactly those
units. Unit tests stub ``subprocess.run``; the batch test uses the
recorded-argv fake-runner discipline of ``tests/test_sim_batch.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import (
    fake_completed,
    inputs_upload_of,
    uploaded_request_of,
)
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_resume_harvest_run import _must_not_dispatch
from test_sim_regrade_batch import FAKE_BUCKET, _FakeBatchRunner
from test_sim_resume_include_closure import _interrupt_after_first_record, _Interrupted
from test_sim_unit_select import _FIRST, _SECOND, _request, _stub_engine

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


# --------------------------------------------------------------------------- #
# Backends: the one-unit probe
# --------------------------------------------------------------------------- #


def test_one_unit_probe_under_the_batch_host_default_stays_local(tmp_path, monkeypatch):
    """One selected unit of a multi-unit grid is a probe (2am#1004): under
    ``$KLT_SIM_BACKEND=batch`` with no explicit backend it resolves to
    ``local`` and never reaches the fleet."""
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    monkeypatch.setitem(sim._BACKENDS, "batch", _must_not_dispatch("batch"))
    runs: list[tuple[float, int]] = []
    _stub_engine(monkeypatch, runs)
    path = _request(tmp_path)

    report = sim.run_sim(
        str(path), select_corner_ids=[_FIRST], artifacts_dir=str(tmp_path / "probe")
    )

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert runs == [(1.62, -40)]
    assert [c["corner_id"] for c in report["corners"]] == [_FIRST]
    assert report["environment"]["unit_selection"]["expanded_unit_count"] == 8


def test_two_unit_probe_under_the_batch_host_default_is_not_local(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    monkeypatch.setitem(sim._BACKENDS, "batch", _must_not_dispatch("batch"))
    _stub_engine(monkeypatch)
    path = _request(tmp_path)
    with pytest.raises(AssertionError, match="the batch backend must not be reached"):
        sim.run_sim(
            str(path),
            select_corner_ids=[_FIRST, _SECOND],
            artifacts_dir=str(tmp_path / "probe"),
        )


def test_backend_resolution_of_a_probe_is_planned_as_it_would_run(
    tmp_path, monkeypatch, capsys
):
    """The dry run plans the backend the real run would use: an explicit
    ``--backend batch`` is honoured for one unit (the yield back to ``local``
    is a host-default courtesy and never overrides a choice), the ``batch``
    host default keeps two units off-host and yields a one-unit probe to
    ``local``."""
    monkeypatch.setitem(sim._BACKENDS, "batch", _must_not_dispatch("batch"))
    path = _request(tmp_path)

    def planned(*flags: str) -> str:
        code = main(["sim", str(path), "--dry-run", "--format", "json", *flags])
        assert code == 0
        return json.loads(capsys.readouterr().out)["backend"]

    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    assert planned("--backend", "batch", "--corner", _FIRST) == "batch"
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    assert planned("--corner", _FIRST) == "local"
    assert planned("--corner", _FIRST, "--corner", _SECOND) == "batch"
    assert planned("--backend", "local", "--corner", _FIRST) == "local"


def test_local_sharding_splits_the_selected_units(tmp_path, monkeypatch):
    runs: list[tuple[float, int]] = []
    _stub_engine(monkeypatch, runs)
    path = _request(tmp_path)

    report = sim.run_sim(
        str(path),
        backend="local",
        hosts=2,
        artifacts_dir=str(tmp_path / "sharded"),
        select_corner_ids=[_FIRST, _SECOND],
    )

    assert sorted(runs) == [(1.62, -40), (1.98, 125)]
    assert sorted(c["corner_id"] for c in report["corners"]) == sorted(
        [_FIRST, _SECOND]
    )
    assert report["corner_count"] == 2
    assert report["environment"]["unit_selection"]["expanded_unit_count"] == 8


def test_resume_of_a_selection_reuses_its_checkpoint_and_refuses_the_grid(
    tmp_path, monkeypatch, stub_sim_build
):
    """A selected run is its own run: an interrupted selection resumes just
    its unfinished units, and the unrestricted sweep -- or another selection
    -- is refused against that checkpoint, as any edited request is."""
    runs: list[tuple[float, int]] = []
    _stub_engine(monkeypatch, runs)
    path = _request(tmp_path)
    artifacts = str(tmp_path / "probe")
    pair = [_FIRST, _SECOND]

    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(
                str(path),
                backend="local",
                artifacts_dir=artifacts,
                resume=True,
                select_corner_ids=pair,
            )
    assert runs == [(1.62, -40)]
    runs.clear()

    resumed = sim.run_sim(
        str(path),
        backend="local",
        artifacts_dir=artifacts,
        resume=True,
        select_corner_ids=pair,
    )
    assert runs == [(1.98, 125)]
    assert resumed["environment"]["resume"]["resumed_corners"] == 1
    assert [c["corner_id"] for c in resumed["corners"]] == pair
    assert resumed["environment"]["unit_selection"]["expanded_unit_count"] == 8


def test_resume_of_another_unit_list_reuses_nothing_from_the_checkpoint(
    tmp_path, monkeypatch, stub_sim_build
):
    """The local checkpoint is keyed by the selected units: the unrestricted
    sweep, or another selection, finds nothing to reuse and re-runs, as for
    any edited request -- a probe's rows are never passed off as another
    run's."""
    runs: list[tuple[float, int]] = []
    _stub_engine(monkeypatch, runs)
    path = _request(tmp_path)
    artifacts = str(tmp_path / "probe")
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(
                str(path),
                backend="local",
                artifacts_dir=artifacts,
                resume=True,
                select_corner_ids=[_FIRST, _SECOND],
            )
    runs.clear()

    whole = sim.run_sim(
        str(path), backend="local", artifacts_dir=artifacts, resume=True
    )

    assert len(runs) == 8
    assert whole["corner_count"] == 8
    assert whole["environment"]["resume"]["resumed_corners"] == 0
    assert "unit_selection" not in whole["environment"]


# --------------------------------------------------------------------------- #
# Off-host: the worker receives the selection and returns just those units
# --------------------------------------------------------------------------- #


def _worker_report(units: list[dict]) -> str:
    """The job instance's own report: exactly the selected units, as the
    unrestricted sweep would have graded them."""
    return json.dumps(
        {
            "schema_version": 3,
            "status": "pass",
            "corner_count": len(units),
            "passed": len(units),
            "failed": 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "47"},
            "corners": [
                {
                    "corner_id": unit["corner_id"],
                    "process": None,
                    "supply_v": {"vdd": float(unit["corner_id"].split("/")[1][:-1])},
                    "temperature_c": 27,
                    "status": "pass",
                    "runtime_s": 2.0,
                    "measurements": [
                        {
                            "name": "vout",
                            "value": 1.5,
                            "unit": "V",
                            "status": "pass",
                            "margin": 0.5,
                        }
                    ],
                    "diagnostics": [],
                    "artifacts": {},
                    "monte_carlo": None,
                }
                for unit in units
            ],
        }
    )


def test_batch_worker_receives_the_selection_and_returns_those_units(
    tmp_path, monkeypatch
):
    """A two-unit selection leaves for the fleet as the request's own
    ``_regrade`` document (the wire field the worker already applies) and
    comes back as exactly those units; nothing is tightened."""
    monkeypatch.setattr(sb.time, "sleep", lambda _s: None)
    (tmp_path / "body.spice").write_text(
        "Vdd vdd 0 DC 1.8\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    provision = tmp_path / "batch-fleet-provision.sh"
    provision.write_text("#!/usr/bin/env bash\nexit 0\n")
    provision.chmod(0o755)
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "corners": {"supply_v": {"vdd": [1.8, 1.62, 1.98]}},
        "models": {"pdk": "sky130A"},
        "batch": {
            "bucket": FAKE_BUCKET,
            "region": "us-east-1",
            "provision_script_path": str(provision),
            "poll_interval_s": 0.0,
        },
        "measurements": [
            {"name": "vout", "expr": "v(out)", "unit": "V", "limits": {"min": 1.0}}
        ],
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    baseline = sim.run_sim(str(request_path), backend="local", dry_run=True)
    units = {unit["corner_id"]: unit for unit in baseline["units"]}
    selected = ["default/1.980V/27C", "default/1.800V/27C"]  # not expansion order
    runner = _FakeBatchRunner(
        {"report.json": _worker_report([units[cid] for cid in selected])}
    )
    uploaded: dict = {}

    def capturing(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            uploaded["request"] = captured[0]
            stage, _ = inputs_upload_of(argv)
            uploaded["units"] = sim.run_sim(
                str(Path(stage) / "request.json"), dry_run=True
            )["units"]
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", capturing)

    report = sim.run_sim(
        str(request_path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        select_corner_ids=selected,
    )

    assert uploaded["request"]["_regrade"] == {"select_corner_ids": selected}
    assert "_explicit_points" not in uploaded["request"]
    assert [u["corner_id"] for u in uploaded["units"]] == selected
    assert report["environment"]["backend"]["resolved"] == "batch"
    assert len(runner.argvs_matching("launch", "--apply")) == 1
    assert report["status"] == "pass"
    assert report["corner_count"] == 2
    assert {c["corner_id"] for c in report["corners"]} == set(selected)
    assert report["environment"]["unit_selection"] == {
        "selected_corner_ids": selected,
        "expanded_unit_count": 3,
    }
    assert "regrade" not in report["environment"]


def test_submit_only_then_attach_of_the_same_selection(tmp_path, monkeypatch):
    """``--submit-only`` of a selection submits just those units (its receipt
    says so), and re-attaching with the same ``--corner`` flags collects
    exactly them without launching anything."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    selected = ["default/1.800V/27C", "default/1.620V/27C"]
    runner.outputs = {
        "report.json": _worker_report([{"corner_id": c} for c in selected])
    }
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        _batch_request(tmp_path, corners={"supply_v": {"vdd": [1.8, 1.62, 1.98]}}),
    )
    artifacts = str(tmp_path / "out")

    receipt = sim.run_sim(
        str(path), artifacts_dir=artifacts, submit_only=True, select_corner_ids=selected
    )

    assert receipt["status"] == "submitted"
    assert receipt["unit_count"] == 2
    launches = len(runner.argvs_matching("launch", "--apply"))

    report = sim.run_sim(
        str(path),
        artifacts_dir=artifacts,
        attach_job_id=receipt["job_id"],
        select_corner_ids=selected,
    )

    assert len(runner.argvs_matching("launch", "--apply")) == launches
    assert report["corner_count"] == 2
    assert sorted(c["corner_id"] for c in report["corners"]) == sorted(selected)
    assert report["environment"]["unit_selection"] == {
        "selected_corner_ids": selected,
        "expanded_unit_count": 3,
    }
    assert report["environment"]["remote"]["job_id"] == receipt["job_id"]


def test_attach_one_shard_reports_only_its_selected_units(tmp_path, monkeypatch):
    """Attaching by job id collects one shard. Its siblings still belong to
    the selection submitted through the shard map."""
    runner, sizes = _split_runner(monkeypatch)
    _write_body(tmp_path)
    path = _write_request(
        tmp_path,
        _batch_request(tmp_path, corners={"supply_v": {"vdd": [1.8, 1.62, 1.98]}}),
    )
    selected = ["default/1.980V/27C", "default/1.620V/27C"]
    args = {"artifacts_dir": str(tmp_path / "out"), "select_corner_ids": selected}
    receipt = sim.run_sim(str(path), hosts=2, submit_only=True, **args)
    assert sizes == [1, 1]
    manifest = receipt["manifest_path"]
    jobs = json.loads(Path(manifest).read_text())["shards"]
    for job, cid in zip(jobs, selected, strict=True):
        runner.outputs_by_job[job["job_id"]]["report.json"] = _worker_report(
            [{"corner_id": cid}]
        )

    for target, expected in [(jobs[1]["job_id"], selected[1:]), (manifest, selected)]:
        report = sim.run_sim(str(path), attach_job_id=target, **args)
        assert [c["corner_id"] for c in report["corners"]] == expected
        assert report["environment"]["unit_selection"] == {
            "selected_corner_ids": expected,
            "expanded_unit_count": 3,
        }
    assert len(runner.argvs_matching("launch", "--apply")) == 2
