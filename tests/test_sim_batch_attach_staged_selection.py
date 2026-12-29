"""A job-ID attach checks what the job ran for the matched units only (#11633)."""

import hashlib
import json

import pytest

from helpers.sim_reports import sim_report
from helpers.subprocess_fakes import fake_completed, uploaded_input_bytes
from klayout_tools import sim, sim_batch
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)

_STAGED = {"stage_model_inputs": True}


class _Job:
    """One submitted job whose worker hashes exactly the files uploaded to it."""

    def __init__(self, tmp_path, monkeypatch, request):
        self.tmp_path = tmp_path
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        inputs = {}

        def upload(argv, timeout_s):
            inputs.update(uploaded_input_bytes(argv) or {})
            return self.runner(argv, timeout_s)

        monkeypatch.setattr(sim_batch, "_run_subprocess", upload)
        _write_body(tmp_path)
        self.job_id = sim.run_sim(
            str(_write_request(tmp_path, request)),
            submit_only=True,
            artifacts_dir=str(tmp_path / "submit"),
        )["job_id"]
        self.worker_request = inputs["request.json"].decode()
        files = {
            name: hashlib.sha256(body).hexdigest()
            for name, body in inputs.items()
            if name.endswith((".lib", ".spice"))
            and name not in ("body.spice", "netlist.cir")
        }
        self.capture = {
            "model_inputs": [{"name": n, "sha256": d} for n, d in files.items()],
            "model_inputs_closure": {
                "count": len(files),
                "sha256": sim_batch.model_inputs_closure_digest(files.items()),
            },
        }

    def attach(self, request, points, where="fresh"):
        self.runner.outputs = {"report.json": sim_report(points=points)}
        self.runner._queue.clear()
        self.runner.queue(
            f"{self.job_id}/inputs/request.json -",
            fake_completed(self.worker_request),
        )
        self.runner.queue(
            f"{self.job_id}/outputs/worker_environment.json -",
            fake_completed(json.dumps(self.capture)),
        )
        result = sim.run_sim(
            str(_write_request(self.tmp_path, request)),
            attach_job_id=self.job_id,
            artifacts_dir=str(self.tmp_path / where),
        )
        assert len(self.runner.argvs_matching("launch", "--apply")) == 1
        return [row["corner_id"] for row in result["corners"]]

    def refuses(self, request, points, where="fresh"):
        with pytest.raises(sim.SimError) as error:
            self.attach(request, points, where)
        assert error.value.code == "batch_report_invalid"


def _library(path, bias, section="tt"):
    path.parent.mkdir(exist_ok=True)
    path.write_text(f".lib {section}\n.param bias={bias}\n.endl {section}\n")
    return str(path)


def _bundle(name, lib):
    return {"name": name, "sections": [{"lib": lib, "section": "tt"}]}


@pytest.mark.parametrize("where", ["submit", "fresh"])
def test_attach_refuses_a_staged_library_changed_since_submit(
    tmp_path, monkeypatch, where
):
    library = tmp_path / "nominal.lib"
    request = _batch_request(
        tmp_path,
        models={},
        options=_STAGED,
        corners={"process": [_bundle("tt", _library(library, 1.0))]},
    )
    points = sim.expand_corners(request["corners"], [])
    job = _Job(tmp_path, monkeypatch, request)

    _library(library, 2.0)
    job.refuses(request, points, where)
    _library(library, 1.0)
    assert job.attach(request, points, where) == [points[0].corner_id]


@pytest.mark.parametrize(
    "extras", ["extras.lib", "other/nominal.lib"], ids=["own-name", "same-name"]
)
def test_attach_checks_only_the_libraries_of_the_requested_units(
    tmp_path, monkeypatch, extras
):
    nominal, unused = tmp_path / "nominal.lib", tmp_path / extras
    selected = _bundle("tt", _library(nominal, 1.0))
    excluded = _bundle("ff", _library(unused, 3.0))
    # The excluded library is listed first, so a shared file name goes to it.
    original = _batch_request(
        tmp_path,
        models={},
        options=_STAGED,
        corners={"process": [excluded, selected]},
        exclude=[{"process": "ff"}],
    )
    reduced = _batch_request(
        tmp_path,
        models={},
        options=_STAGED,
        corners={"units": [{"process": selected}]},
    )
    points = sim.expand_corners(reduced["corners"], [])
    job = _Job(tmp_path, monkeypatch, original)

    assert job.attach(reduced, points) == [points[0].corner_id]
    _library(unused, 4.0)
    assert job.attach(reduced, points) == [points[0].corner_id]
    _library(nominal, 2.0)
    job.refuses(reduced, points)


def test_attach_refuses_a_run_wide_parameter_file_it_did_not_request(
    tmp_path, monkeypatch
):
    params = tmp_path / "params.spice"
    params.write_text(".param extra=1\n")
    corners = {"process": [_bundle("tt", _library(tmp_path / "nominal.lib", 1.0))]}

    def request(models):
        return _batch_request(tmp_path, models=models, options=_STAGED, corners=corners)

    ran = request({"param_file": str(params)})
    points = sim.expand_corners(corners, [])
    job = _Job(tmp_path, monkeypatch, ran)

    assert job.attach(ran, points) == [points[0].corner_id]
    job.refuses(request({}), points)


@pytest.mark.parametrize("where", ["submit", "fresh"])
def test_attach_resolves_sections_for_the_units_that_survived_exclusion(
    tmp_path, monkeypatch, where
):
    _library(tmp_path / "device.lib", 1.0, section="default")
    corners = {"process": [None, "default"], "temperature_c": [0, 85]}
    exclude = [
        {"process": None, "temperature_c": 85},
        {"process": "default", "temperature_c": 0},
    ]
    request = _batch_request(
        tmp_path, models={"lib": "device.lib"}, corners=corners, exclude=exclude
    )
    points = sim.expand_corners(corners, exclude)
    assert [(p.process, p.temperature_c) for p in points] == [
        (None, 0),
        ("default", 85),
    ]
    job = _Job(tmp_path, monkeypatch, request)

    assert job.attach(request, points, where) == [p.corner_id for p in points]
