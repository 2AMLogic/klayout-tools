"""A direct job-ID attach must account for every returned corner row (#11633)."""

import hashlib
import json
import shutil

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_input_bytes
from klayout_tools import sim, sim_batch
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_shard_job_attach import (
    _fleet,
    _jobs,
    _request,
    _spell_units,
    _submit,
)

_BIAS_LIBRARY = (
    ".lib high\n.param bias=1.8\n.endl high\n.lib low\n.param bias=0.8\n.endl low\n"
)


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
        (
            "Vbias out 0 {bias}\nRload out 0 1k\n",
            {"name": "output", "expr": "v(out)", "limits": {"max": 1}},
            {"process": [{"name": "nominal", "sections": ["high"]}]},
            {"process": [{"name": "nominal", "sections": ["low"]}]},
        ),
    ],
    ids=[
        "different-parameter",
        "same-id-different-rail",
        "same-name-different-sections",
    ],
)
def test_attach_cannot_grade_a_passing_report_for_a_different_circuit(
    tmp_path, monkeypatch, netlist, measurement, requested, other
):
    (tmp_path / "body.spice").write_text(netlist)
    models = {}
    if "process" in requested:
        models["lib"] = "device.lib"
        (tmp_path / "device.lib").write_text(_BIAS_LIBRARY)
    request = _batch_request(
        tmp_path,
        models=models,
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
    for corners in (other, requested):
        runner.queue(
            "job-1/inputs/request.json -",
            fake_completed(json.dumps({**request, "corners": corners})),
        )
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


@pytest.mark.parametrize(
    "temperatures", [[0, 1], [0, 1, 2, 3]], ids=["reduced", "full"]
)
def test_map_display_ids_do_not_prove_the_supply_rail(
    tmp_path, monkeypatch, temperatures
):
    runner = _fleet(monkeypatch, echo=True)
    out = str(tmp_path / "submit")
    (tmp_path / "body.spice").write_text(
        "Vdd dd 0 0.8\nVref ref 0 0.8\nRload dd ref 1k\n"
    )

    def rail_request(rail, temps):
        return str(
            _write_request(
                tmp_path,
                _batch_request(
                    tmp_path,
                    corners={"supply_v": {rail: [1.8]}, "temperature_c": temps},
                ),
            )
        )

    original = rail_request("vref", [0, 1, 2, 3])
    submitted = sim.run_sim(original, submit_only=True, hosts=2, artifacts_dir=out)
    job = _jobs(submitted["manifest_path"])[0]
    _spell_units(runner, job, ["worker-0", "worker-1"])

    wrong = rail_request("vdd", temperatures)
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(wrong, attach_job_id=job, artifacts_dir=out)
    assert error.value.code == "batch_report_invalid"

    matching = rail_request("vref", temperatures)
    collected = sim.run_sim(matching, attach_job_id=job, artifacts_dir=out)
    assert [corner["temperature_c"] for corner in collected["corners"]] == [0, 1]
    assert len(runner.argvs_matching("launch")) == 2


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice required")
def test_attach_compares_applied_monte_carlo_injections(tmp_path, monkeypatch):
    (tmp_path / "body.spice").write_text(
        "Vbias in 0 1\nRtop in out 1k\nRload out 0 {1000*mc_inj_rload_m}\n"
    )
    mc = {
        "n": 1,
        "seed": 11,
        "vary": "mismatch",
        "injected": [{"instance": "rload", "parameter": "m", "relative_sigma": 0.2}],
    }
    request = _batch_request(
        tmp_path,
        models={},
        analysis={"kind": "op", "args": ""},
        measurements=[{"name": "bias", "expr": "v(out)", "limits": {"min": 0.49}}],
    )

    def local(scale):
        path = _write_request(
            tmp_path, {**request, "monte_carlo": {**mc, "injected_scale": scale}}
        )
        return str(path), sim.run_sim(str(path), backend="local")

    _, other = local(0)
    path, expected = local(1)
    assert (other["status"], expected["status"]) == ("pass", "fail")
    row = other["corners"][0]
    assert row["corner_id"] == expected["corners"][0]["corner_id"]
    assert (
        row["monte_carlo"]["injected"]
        != expected["corners"][0]["monte_carlo"]["injected"]
    )
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": json.dumps(other)}
    with open(path, encoding="utf-8") as handle:
        runner.queue("job/inputs/request.json -", fake_completed(handle.read()))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    attach = {"attach_job_id": "job", "artifacts_dir": str(tmp_path / "fresh")}
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(path, **attach)
    assert error.value.code == "batch_report_invalid"
    runner.outputs["report.json"] = json.dumps(expected)
    collected = sim.run_sim(path, **attach)
    assert (
        collected["corners"][0]["monte_carlo"] == expected["corners"][0]["monte_carlo"]
    )
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize("wire_format", ["axis", "units", "explicit"])
def test_attach_verifies_named_model_sections_in_the_submitted_job(
    tmp_path, monkeypatch, wire_format
):
    _write_body(tmp_path)
    (tmp_path / "corner.lib").write_text(_BIAS_LIBRARY)

    def corners(section):
        entry = {"name": "nominal", "sections": [section]}
        return (
            {"units": [{"process": entry}]}
            if wire_format == "units"
            else {"process": [entry]}
        )

    request = _batch_request(
        tmp_path, models={"lib": "corner.lib"}, corners=corners("high")
    )
    path = str(_write_request(tmp_path, request))
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    point = sim.expand_corners(corners("high"), [])[0]
    runner.outputs = {"report.json": _sim_report(points=[point])}
    _install_fake_batch_transport(monkeypatch, runner=runner)

    def attach(section):
        submitted = {**request, "corners": corners(section)}
        if wire_format == "explicit":
            submitted["_explicit_points"] = sim._corner_points_to_wire(
                sim.expand_corners(submitted.pop("corners"), [])
            )
        runner.queue("job/inputs/request.json -", fake_completed(json.dumps(submitted)))
        return sim.run_sim(
            path, attach_job_id="job", artifacts_dir=str(tmp_path / "fresh")
        )

    with pytest.raises(sim.SimError) as error:
        attach("low")
    assert error.value.code == "batch_report_invalid"
    assert attach("high")["corners"][0]["corner_id"] == point.corner_id
    assert not runner.argvs_matching("launch")


def test_staged_bundle_checks_the_library_behind_the_job_relative_name(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    unused = tmp_path / "excluded.lib"
    unused.write_text(".lib tt\n.param bias=2.0\n.endl tt\n")
    excluded = {"name": "unused", "sections": [{"lib": str(unused), "section": "tt"}]}

    def request(directory, bias):
        lib = tmp_path / directory / "device.lib"
        lib.parent.mkdir()
        lib.write_text(f".lib tt\n.param bias={bias}\n.endl tt\n")
        bundle = {"name": "nominal", "sections": [{"lib": str(lib), "section": "tt"}]}
        return str(
            _write_request(
                tmp_path,
                _batch_request(
                    tmp_path,
                    models={},
                    options={"stage_model_inputs": True},
                    corners={"process": [bundle, excluded]},
                    exclude=[{"process": "unused"}],
                ),
            )
        )

    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    inputs = {}

    def capture(argv, timeout_s):
        inputs.update(uploaded_input_bytes(argv) or {})
        return runner(argv, timeout_s)

    monkeypatch.setattr(sim_batch, "_run_subprocess", capture)
    path = request("original", 1.8)
    submitted = sim.run_sim(
        path, submit_only=True, artifacts_dir=str(tmp_path / "submit")
    )
    job = submitted["job_id"]
    saved = (tmp_path / "request.json").read_bytes()
    expected = sim.CornerPoint("nominal", {}, 27)
    runner.outputs = {"report.json": _sim_report(points=[expected])}
    worker_request = inputs["request.json"].decode()
    assert (
        json.loads(worker_request)["corners"]["process"][0]["sections"][0]["lib"]
        == "device.lib"
    )
    libraries = {
        name: hashlib.sha256(inputs[name]).hexdigest()
        for name in ("device.lib", "excluded.lib")
    }
    capture_doc = {
        "model_inputs": [
            {"name": name, "sha256": digest} for name, digest in libraries.items()
        ],
        "model_inputs_closure": {
            "count": len(libraries),
            "sha256": sim_batch.model_inputs_closure_digest(libraries.items()),
        },
    }

    def attach():
        runner.queue(f"{job}/inputs/request.json -", fake_completed(worker_request))
        runner.queue(
            f"{job}/outputs/worker_environment.json -",
            fake_completed(json.dumps(capture_doc)),
        )
        return sim.run_sim(
            path, attach_job_id=job, artifacts_dir=str(tmp_path / "fresh")
        )

    request("unrelated", 0.8)
    with pytest.raises(sim.SimError) as error:
        attach()
    assert error.value.code == "batch_report_invalid"
    (tmp_path / "request.json").write_bytes(saved)
    assert attach()["corners"][0]["corner_id"] == expected.corner_id
    assert len(runner.argvs_matching("launch", "--apply")) == 1
