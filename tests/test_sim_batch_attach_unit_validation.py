"""A direct job-ID attach must account for every returned corner row (#11633)."""

import json
import shutil

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_shard_job_attach import _jobs, _request, _submit


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice required")
@pytest.mark.parametrize(
    ("netlist", "measurement", "requested", "other"),
    [
        (
            ".param rload=500\nVbias out 0 1\nRload out 0 {rload}\n",
            {"name": "load", "expr": "i(vbias)", "limits": {"min": -0.001}},
            {},
            {"params": {"rload": [2000]}},
        ),
        (
            ".param vdd=0.8 vref=0.8\n"
            "Vdd out 0 {vdd}\nVref ref 0 {vref}\nRload out ref 1k\n",
            {"name": "output", "expr": "v(out)", "limits": {"max": 1}},
            {"supply_v": {"vdd": [1.8]}},
            {"supply_v": {"vref": [1.8]}},
        ),
    ],
    ids=["different-parameter", "same-id-different-rail"],
)
def test_attach_cannot_grade_a_passing_report_for_a_different_circuit(
    tmp_path, monkeypatch, netlist, measurement, requested, other
):
    (tmp_path / "body.spice").write_text(netlist)
    request = _batch_request(
        tmp_path,
        models={},
        analysis={"kind": "op", "args": ""},
        measurements=[measurement],
    )
    path = _write_request(tmp_path, {**request, "corners": other})
    passing = sim.run_sim(str(path), backend="local")
    path = _write_request(tmp_path, {**request, "corners": requested})
    failing = sim.run_sim(str(path), backend="local")
    assert (passing["status"], failing["status"]) == ("pass", "fail")
    if requested:
        assert passing["corners"][0]["corner_id"] == failing["corners"][0]["corner_id"]

    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": json.dumps(passing)}
    _install_fake_batch_transport(monkeypatch, runner=runner)

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(
            str(path), attach_job_id="job-1", artifacts_dir=str(tmp_path / "fresh")
        )

    assert error.value.code == "batch_report_invalid"
    runner.outputs = {"report.json": json.dumps(failing)}
    correct = sim.run_sim(
        str(path), attach_job_id="job-1", artifacts_dir=str(tmp_path / "fresh")
    )
    assert correct["status"] == "fail"
    assert runner.argvs_matching("launch") == []


@pytest.mark.parametrize(
    ("label", "additional_fields"),
    [
        ("worker", {"options": {"reltol": 0.01}}),
        ("worker", {"variant": "alternate"}),
        ("default/novdd/27C", {"monte_carlo": {"sample_index": 0, "seed": 42}}),
    ],
    ids=["options", "variant", "sample"],
)
def test_attach_rejects_other_unit_coordinates(
    tmp_path, monkeypatch, label, additional_fields
):
    report = json.loads(_sim_report(corner_ids=(label,)))
    report["corners"][0].update(process=None, supply_v={}, **additional_fields)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": json.dumps(report)}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(
            str(path), attach_job_id="job-1", artifacts_dir=str(tmp_path / "fresh")
        )

    assert error.value.code == "batch_report_invalid"
    assert runner.argvs_matching("launch") == []


@pytest.mark.parametrize("first_label", ["default/novdd/0C", "worker-0"])
def test_attach_matches_respelled_units_in_worker_order(
    tmp_path, monkeypatch, first_label
):
    runner, _, payload, _ = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    report = json.loads(runner.outputs_by_job[job]["report.json"])
    first, second = report["corners"]
    report["corners"] = [
        dict(second, corner_id="worker-1"),
        dict(first, corner_id=first_label),
    ]
    runner.outputs_by_job[job]["report.json"] = json.dumps(report)
    path = _request(tmp_path, corners={"temperature_c": [0, 1]})

    collected = sim.run_sim(
        path, attach_job_id=job, artifacts_dir=str(tmp_path / "fresh")
    )

    assert [row["corner_id"] for row in collected["corners"]] == [
        "worker-1",
        first_label,
    ]
    assert [row["temperature_c"] for row in collected["corners"]] == [1, 0]
    assert len(runner.argvs_matching("launch")) == 2


@pytest.mark.parametrize("case", ["surplus", "short", "duplicates"])
def test_attach_requires_exactly_one_row_per_scoped_unit(tmp_path, monkeypatch, case):
    runner, path, payload, out = _submit(tmp_path, monkeypatch, echo=True)
    job = _jobs(payload["manifest_path"])[0]
    report = json.loads(runner.outputs_by_job[job]["report.json"])
    first, second = report["corners"]
    if case == "surplus":
        path = _request(tmp_path, corners={"temperature_c": [1]})
        out = str(tmp_path / "fresh")
    elif case == "short":
        report["corners"] = [dict(first, corner_id="worker-0")]
    else:
        report["corners"] = [dict(row, corner_id="worker-0") for row in (first, second)]
    runner.outputs_by_job[job]["report.json"] = json.dumps(report)

    with pytest.raises(sim.SimError) as error:
        sim.run_sim(path, attach_job_id=job, artifacts_dir=out)

    assert error.value.code == "batch_report_invalid"
    assert len(runner.argvs_matching("launch")) == 2
