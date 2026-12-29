"""A job-ID attach checks what the job ran for the matched units only (#11633)."""

import hashlib
import json
from pathlib import Path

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

        def transport(argv, timeout_s):
            inputs.update(uploaded_input_bytes(argv) or {})
            if "cp" in argv:
                source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
                name = source.rpartition("/inputs/")[2]
                if source.startswith("s3://") and name in inputs and destination != "-":
                    Path(destination).write_bytes(inputs[name])
            return self.runner(argv, timeout_s)

        monkeypatch.setattr(sim_batch, "_run_subprocess", transport)
        _write_body(tmp_path)
        self.job_id = sim.run_sim(
            str(_write_request(tmp_path, request)),
            submit_only=True,
            artifacts_dir=str(tmp_path / "submit"),
        )["job_id"]
        self.inputs = inputs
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

    def attach(self, request, points, where="fresh", **environment):
        report = sim_report(points=points, **environment)
        self.runner.outputs = {"report.json": report}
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

    def refuses(self, request, points, where="fresh", **environment):
        with pytest.raises(sim.SimError) as error:
            self.attach(request, points, where, **environment)
        assert error.value.code == "batch_report_invalid"
        assert len(self.runner.argvs_matching("launch", "--apply")) == 1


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


@pytest.mark.parametrize("where", ["submit", "fresh"])
def test_attach_refuses_an_unstaged_parameter_file_the_worker_did_not_read(
    tmp_path, monkeypatch, where
):
    params, other = tmp_path / "bias.spice", tmp_path / "other.spice"
    params.write_text(".param bias=1\n")
    other.write_text(".param bias=2\n")
    _library(tmp_path / "nominal.lib", 1.0)

    def request(**param_file):
        models = {"lib": "nominal.lib", **param_file}
        return _batch_request(tmp_path, models=models, corners={"process": ["tt"]})

    ran = request(param_file=params.name)
    points = sim.expand_corners(ran["corners"], [])
    job = _Job(tmp_path, monkeypatch, ran)
    read = {"models_param_file_sha256": hashlib.sha256(params.read_bytes()).hexdigest()}

    assert job.attach(ran, points, where, **read) == [points[0].corner_id]
    # Another selection, or none, for a job that read this file.
    job.refuses(request(param_file=other.name), points, **read)
    job.refuses(request(), points, **read)
    # A worker that recorded no parameter file read none.
    job.refuses(ran, points, where)
    params.write_text(".param bias=2\n")
    job.refuses(ran, points, where, **read)


def test_attach_follows_a_dependency_the_job_staged_under_another_name(
    tmp_path, monkeypatch
):
    use = tmp_path / "use"
    use.mkdir()
    dependency, nominal = use / "params.spice", use / "nominal.lib"
    dependency.write_text(".param bias=1\n")
    body = '.lib tt\n.include "params.spice"\n.endl tt\n'
    nominal.write_text(body)
    selected = _bundle("tt", str(nominal))
    # Declared first, so the excluded library takes the dependency's file name.
    excluded = _bundle("ff", _library(tmp_path / "skip" / "params.spice", 3.0))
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
    staged = {entry["name"] for entry in job.capture["model_inputs"]}
    assert "inc1_params.spice" in staged
    attaches = [(original, "submit"), (reduced, "fresh")]

    for request, where in attaches:
        assert job.attach(request, points, where) == [points[0].corner_id]
    dependency.write_text(".param bias=2\n")
    for request, where in attaches:
        job.refuses(request, points, where)
    dependency.write_text(".param bias=1\n")
    nominal.write_text(body + "* changed\n")
    for request, where in attaches:
        job.refuses(request, points, where)


@pytest.mark.parametrize("where", ["submit", "fresh"])
def test_attach_follows_a_dependency_behind_a_byte_order_mark(
    tmp_path, monkeypatch, where
):
    child, wrapper = tmp_path / "bias.spice", tmp_path / "wrapper.spice"
    child.write_text(".param bias=1\n")
    wrapper.write_text('\ufeff.include "bias.spice"\n', encoding="utf-8")
    request = _batch_request(
        tmp_path,
        models={"param_file": wrapper.name},
        options=_STAGED,
        corners={"temperature_c": [27]},
    )
    points = sim.expand_corners(request["corners"], [])
    job = _Job(tmp_path, monkeypatch, request)

    child.write_text(".param bias=2\n")
    job.refuses(request, points, where)
    child.write_text(".param bias=1\n")
    assert job.attach(request, points, where) == [points[0].corner_id]


@pytest.mark.parametrize(
    "directive",
    [
        '.include "bias.spice"',
        "\ufeff.inc bias.spice $ comment",
        '.lib "bias.spice" tt',
    ],
    ids=["include", "bom-inc", "lib"],
)
def test_attach_refuses_an_unstaged_parameter_file_with_a_relative_dependency(
    tmp_path, monkeypatch, directive
):
    params = tmp_path / "params.spice"
    params.write_text(f"{directive}\n", encoding="utf-8")
    _library(tmp_path / "bias.spice", 1.0)
    _library(tmp_path / "nominal.lib", 1.0)
    models = {"lib": "nominal.lib", "param_file": params.name}
    request = _batch_request(tmp_path, models=models, corners={"process": ["tt"]})
    points = sim.expand_corners(request["corners"], [])
    job = _Job(tmp_path, monkeypatch, request)
    read = {"models_param_file_sha256": hashlib.sha256(params.read_bytes()).hexdigest()}

    # The worker hashed the wrapper alone, so even an unchanged tree is unproven.
    for where in ("submit", "fresh"):
        job.refuses(request, points, where, **read)


def test_attach_refuses_an_identical_parameter_file_the_job_was_not_sent(
    tmp_path, monkeypatch
):
    body = "* .include bias.spice\n.lib tt\n.include /image/bias.spice\n.endl tt\n"
    for name in ("run.spice", "alternate.spice"):
        (tmp_path / name).write_text(body)
    _library(tmp_path / "nominal.lib", 1.0)

    def request(param_file):
        models = {"lib": "nominal.lib", "param_file": param_file}
        return _batch_request(tmp_path, models=models, corners={"process": ["tt"]})

    ran = request("run.spice")
    points = sim.expand_corners(ran["corners"], [])
    job = _Job(tmp_path, monkeypatch, ran)
    digest = hashlib.sha256(body.encode()).hexdigest()
    read = {"models_param_file_sha256": digest}

    assert job.attach(ran, points, **read) == [points[0].corner_id]
    job.refuses(request("alternate.spice"), points, **read)


@pytest.mark.parametrize("staged", [False, True], ids=["unstaged", "staged"])
def test_attach_refuses_a_runner_preload_the_job_was_not_sent(
    tmp_path, monkeypatch, staged
):
    _library(tmp_path / "nominal.lib", 1.0)

    def request(*preloads):
        options = {"osdi_preload": [f"$PDK_ROOT/{p}/device.osdi" for p in preloads]}
        return _batch_request(
            tmp_path,
            models={"lib": "nominal.lib"},
            options={**options, **(_STAGED if staged else {})},
            corners={"process": ["tt"]},
        )

    ran = request("old")
    points = sim.expand_corners(ran["corners"], [])
    job = _Job(tmp_path, monkeypatch, ran)

    assert job.attach(ran, points) == [points[0].corner_id]
    job.refuses(request("new"), points)
    job.refuses(request("old", "new"), points)


@pytest.mark.parametrize("where", ["fresh", "submit"])
def test_a_parameter_file_also_used_as_a_dependency_must_match_both_uses(
    tmp_path, monkeypatch, where
):
    child = tmp_path / "child.spice"
    child.write_text(".param bias=1\n")
    other = tmp_path / "other.spice"
    other.write_text(".param bias=2\n")
    (tmp_path / "top.lib").write_text('.lib tt\n.include "child.spice"\n.endl tt\n')
    monkeypatch.setenv("BIAS_FILE", str(other))
    request = _batch_request(
        tmp_path,
        models={"param_file": "$BIAS_FILE", "lib": "top.lib"},
        options=_STAGED,
        corners={"process": ["tt"]},
    )
    points = sim.expand_corners(request["corners"], [])
    job = _Job(tmp_path, monkeypatch, request)
    assert job.attach(request, points, where) == [points[0].corner_id]

    child.write_bytes(other.read_bytes())
    monkeypatch.setenv("BIAS_FILE", str(child))
    job.refuses(request, points, where)


def test_repeated_renamed_dependencies_follow_the_uploaded_library(
    tmp_path, monkeypatch
):
    selected_dir = tmp_path / "selected"
    selected_dir.mkdir()
    params = selected_dir / "params.spice"
    params.write_text(".param bias=1\n")
    library = selected_dir / "top.lib"
    sections = [f"s{i}" for i in range(7)]
    library.write_bytes(
        "".join(
            f'.lib {section}\r\n.include "params.spice"\r\n.endl {section}\r\n'
            for section in sections
        ).encode()
    )
    selected = {
        "name": "tt",
        "sections": [{"lib": str(library), "section": s} for s in sections],
    }
    excluded = tmp_path / "excluded"
    excluded.mkdir()
    copy = excluded / "aaa.spice"
    copy.write_bytes(params.read_bytes())
    reserved = _library(excluded / "params.spice", 3.0)
    original = _batch_request(
        tmp_path,
        models={},
        options=_STAGED,
        corners={
            "process": [_bundle("ff", reserved), _bundle("ss", str(copy)), selected]
        },
        exclude=[{"process": "ff"}, {"process": "ss"}],
    )
    reduced = {**original, "corners": {"units": [{"process": selected}]}, "exclude": []}
    points = sim.expand_corners(reduced["corners"], [])
    job = _Job(tmp_path, monkeypatch, original)
    assert job.inputs["top.lib"].count(b'"inc1_params.spice"') == 7
    assert job.inputs["aaa.spice"] == job.inputs["inc1_params.spice"]

    for request, where in [(original, "submit"), (reduced, "fresh")]:
        assert job.attach(request, points, where) == [points[0].corner_id]

    assert len(job.runner.argvs_matching("/inputs/top.lib ")) == 2

    # The uploaded parent also has to agree with what the worker hashed.
    job.inputs["top.lib"] = job.inputs["top.lib"].replace(
        b"inc1_params.spice", b"aaa.spice"
    )
    job.refuses(reduced, points)


@pytest.mark.parametrize("staged", [False, True], ids=["unstaged", "staged"])
@pytest.mark.parametrize("literal", ["$PDK_ROOT/", "${PDK_ROOT}/"])
def test_a_literal_preload_depends_on_the_workers_root_pin(
    tmp_path, monkeypatch, staged, literal
):
    def request(pin):
        return _batch_request(
            tmp_path,
            models={"pdk_root": pin},
            options={
                "osdi_preload": [literal + "osdi/device.osdi"],
                "stage_model_inputs": staged,
            },
        )

    ran = request("/runner/v1")
    points = sim.expand_corners({}, [])
    job = _Job(tmp_path, monkeypatch, ran)
    assert job.attach(ran, points) == [points[0].corner_id]
    job.refuses(request("/runner/v2"), points)


def test_unstaged_variant_preload_depends_on_both_pdk_pins(tmp_path, monkeypatch):
    def request(variant, root):
        return _batch_request(
            tmp_path,
            models={"pdk": variant, "pdk_root": root},
            options={"osdi_preload": [{"pdk_relative": "osdi/device.osdi"}]},
        )

    ran = request("sky130A", "/runner/v1")
    points = sim.expand_corners({}, [])
    job = _Job(tmp_path, monkeypatch, ran)
    assert job.attach(ran, points) == [points[0].corner_id]
    job.refuses(request("sky130A", "/runner/v2"), points)
    job.refuses(request("sg13g2", "/runner/v1"), points)


def test_global_library_fallback_can_match_an_explicit_section(tmp_path, monkeypatch):
    path = _library(tmp_path / "device.lib", 1)
    original = _batch_request(
        tmp_path,
        models={},
        options=_STAGED,
        corners={"process": [_bundle("tt", path)]},
    )
    reduced = {**original, "models": {"lib": path}, "corners": {"process": ["tt"]}}
    points = sim.expand_corners(reduced["corners"], [])
    job = _Job(tmp_path, monkeypatch, original)
    assert job.attach(reduced, points) == [points[0].corner_id]
    _library(tmp_path / "device.lib", 2)
    job.refuses(reduced, points)
