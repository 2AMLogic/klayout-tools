"""``request.batch.capacity`` (issue #10198): the purchase model of a ``klt
sim`` batch job -- Spot, the fleet's default, or on-demand, the capacity Spot
cannot reclaim -- from the request knob through the uploaded ``job.json``,
the memory preflight's admission and the collected report.

Offline throughout: every fleet call goes to the fake transports of
``test_sim_batch``, ``test_sim_decks_batch_split`` and the memory fakes, so
nothing is uploaded, launched or billed. The upload tests read the
``job.json`` bytes the real ``submit_job`` writes, never the spec a fake
stored.
"""

import json
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest

from helpers import batch_memory_fakes as fakes
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_memory as memory
from klayout_tools.cli import main
from klayout_tools.sim_batch_plan import plan_batch_job
from test_sim_batch import (
    _batch_request,
    _ceiling_request,
    _config,
    _FakeRunner,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_commands import (
    _write,
    fake,  # noqa: F401  (pytest fixture)
    no_local_run,  # noqa: F401  (pytest fixture)
)
from test_sim_decks import batch_deck_request, write_stub_engine
from test_sim_decks_batch_split import (
    _install,
    _install_and_fleet,
    _MultiFleet,
    _request,
    _run,
)
from test_sim_dry_run_batch_knobs import _configless_batch_request

ON_DEMAND = "on-demand"
SPOT = "spot"
CODE = "batch_capacity_invalid"
INVALID = [
    "ondemand",
    "on_demand",
    "On-Demand",
    " on-demand",
    "on-demand ",
    "SPOT",
    "",
    None,
    1,
    1.0,
    True,
    False,
    [],
    {},
    ["on-demand"],
]
SCHEMA = json.loads(
    (Path(__file__).parents[1] / "docs/schemas/batch-job-spec.schema.json").read_text()
)


@pytest.fixture(autouse=True)
def offline_transport(monkeypatch):
    monkeypatch.setattr(sb, "_run_subprocess", _FakeRunner())
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


@pytest.fixture(autouse=True)
def _fresh_read_cache():
    memory._ADMISSION_CACHE.clear()
    yield
    memory._ADMISSION_CACHE.clear()


def resolve(tmp_path, **knobs):
    return sb.resolve_batch_config(
        _ceiling_request(tmp_path, **knobs),
        corner_count=1,
        timeout_s=60,
        check_runner=False,
    )


def dry_run_json(request_path, capsys, monkeypatch):
    with monkeypatch.context() as dry:
        dry.setattr(
            sb, "_run_subprocess", lambda *_: pytest.fail("unexpected transport")
        )
        assert main(["sim", str(request_path), "--dry-run", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "valid"
    return report


def no_transport(monkeypatch):
    monkeypatch.setattr(
        sb, "_run_subprocess", lambda *_: pytest.fail("unexpected transport")
    )


# --------------------------------------------------------------------------- #
# The request knob: refused before any S3 write, dry run included
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", INVALID, ids=repr)
@pytest.mark.parametrize(
    "make_request", [_ceiling_request, _request], ids=["corners", "decks"]
)
def test_invalid_capacity_stops_before_transport(
    tmp_path, monkeypatch, value, make_request, capsys
):
    request = make_request(tmp_path, capacity=value)
    _write_body(tmp_path)
    no_transport(monkeypatch)
    path = str(_write_request(tmp_path, request))
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 1
    code = json.loads(capsys.readouterr().err)["error"]["code"]
    with pytest.raises(sim.SimError) as exc:
        sim.run_sim(path)
    assert exc.value.code == code == CODE
    assert "request.batch.capacity must be one of spot, on-demand" in str(exc.value)


@pytest.mark.parametrize("value", INVALID, ids=repr)
def test_configless_host_still_refuses_an_invalid_capacity(
    tmp_path, monkeypatch, value
):
    # A request property, not host config: it refuses with its own code and
    # message, ahead of the provision script and bucket a bare host lacks.
    for var in (sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(var, raising=False)
    corners = _configless_batch_request(tmp_path, {"capacity": value})
    decks = batch_deck_request(tmp_path)
    write_stub_engine(tmp_path)
    decks["batch"] = {"capacity": value}
    for path in (corners, str(_write_request(tmp_path, decks))):
        with pytest.raises(sim.SimError) as refused:
            sim.run_sim(path, backend="batch", dry_run=True)
        assert refused.value.code == CODE
        assert repr(value) in str(refused.value)


def test_resolver_and_request_validator_refuse_alike(tmp_path):
    request = _ceiling_request(tmp_path, capacity="ondemand")
    with pytest.raises(sim.SimError) as resolved:
        sb.resolve_batch_config(
            request, corner_count=1, timeout_s=60, check_runner=False
        )
    with pytest.raises(sim.SimError) as validated:
        sb._validate_batch_request_knobs(request["batch"])
    assert resolved.value.code == validated.value.code == CODE
    assert str(resolved.value) == str(validated.value)


@pytest.mark.parametrize("value", [SPOT, ON_DEMAND])
def test_valid_values_resolve_and_the_default_is_spot(tmp_path, value):
    assert resolve(tmp_path).capacity == SPOT
    assert resolve(tmp_path, capacity=value).capacity == value


# --------------------------------------------------------------------------- #
# The dry run reports the resolved choice
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "make_request", [_ceiling_request, _request], ids=["corners", "decks"]
)
@pytest.mark.parametrize(
    "selection, expected",
    [({}, SPOT), ({"capacity": SPOT}, SPOT), ({"capacity": ON_DEMAND}, ON_DEMAND)],
)
def test_dry_run_reports_the_resolved_capacity(
    tmp_path, monkeypatch, make_request, selection, expected, capsys
):
    request = make_request(tmp_path, **selection)
    _write_body(tmp_path)
    report = dry_run_json(_write_request(tmp_path, request), capsys, monkeypatch)
    assert report["batch"] == {"capacity": expected}


def test_dry_run_keeps_the_launch_limit_beside_the_capacity(
    tmp_path, monkeypatch, capsys
):
    request = _ceiling_request(tmp_path, capacity=ON_DEMAND, max_launch_attempts=2)
    _write_body(tmp_path)
    report = dry_run_json(_write_request(tmp_path, request), capsys, monkeypatch)
    assert report["batch"] == {"capacity": ON_DEMAND, "max_launch_attempts": 2}


def test_a_configless_valid_request_stays_valid_and_reports_capacity(
    tmp_path, monkeypatch
):
    for var in (sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(var, raising=False)
    path = _configless_batch_request(tmp_path, {"capacity": ON_DEMAND})
    report = sim.run_sim(path, backend="batch", dry_run=True)
    assert report["status"] == "valid"
    assert report["batch"]["capacity"] == ON_DEMAND
    local = sim.run_sim(path, backend="local", dry_run=True)
    assert local["status"] == "valid"
    assert "capacity" not in local.get("batch", {})


# --------------------------------------------------------------------------- #
# The uploaded job.json
# --------------------------------------------------------------------------- #


def test_job_schema_capacity():
    validator = jsonschema.Draft202012Validator(SCHEMA)
    assert validator.is_valid({"cmd": "true"})
    for value in (SPOT, ON_DEMAND):
        assert validator.is_valid({"cmd": "true", "capacity": value})
    for invalid in INVALID:
        assert not validator.is_valid({"cmd": "true", "capacity": invalid})


def test_to_job_json_stages_only_a_set_capacity():
    assert "capacity" not in sb.BatchJobSpec(cmd="true").to_job_json()
    assert sb.BatchJobSpec(cmd="true", capacity=ON_DEMAND).to_job_json() == {
        "cmd": "true",
        "capacity": ON_DEMAND,
    }


def uploaded_job(argv):
    """``(job id, local job.json)`` when ``argv`` uploads a job contract."""
    if "cp" not in argv:
        return None
    source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
    if not destination.endswith("/job.json"):
        return None
    return destination.split("/")[-2], Path(source)


def test_other_batch_verbs_do_not_select_a_capacity(tmp_path):
    config = sb.resolve_batch_config(
        _ceiling_request(tmp_path, capacity=ON_DEMAND),
        corner_count=1,
        timeout_s=60,
        check_runner=False,
        image_profiles=None,
    )
    assert config.capacity is None
    uploads = []

    def capture(argv, timeout_s):
        if (uploaded := uploaded_job(argv)) is not None:
            uploads.append(uploaded[1].read_bytes())
        return fake_completed()

    sb.submit_job(
        config, "fixture", sb.BatchJobSpec(cmd="true"), runner=capture, progress=False
    )
    (document,) = uploads
    assert "capacity" not in json.loads(document)
    assert "capacity" not in sb.batch_environment(config, "fixture", {})


def uploaded_job_documents(run):
    """Wrap ``run`` so every ``job.json`` upload is read back as a document,
    keyed by the job id its destination key names."""
    documents = {}

    def capture(argv, timeout_s):
        if (uploaded := uploaded_job(argv)) is not None:
            documents[uploaded[0]] = json.loads(uploaded[1].read_text())
        return run(argv, timeout_s)

    return documents, capture


@pytest.mark.parametrize("hosts", [1, 2])
@pytest.mark.parametrize("selection", [{}, {"capacity": SPOT}, {"capacity": ON_DEMAND}])
def test_corner_upload_and_report(tmp_path, monkeypatch, hosts, selection, capsys):
    request = _batch_request(tmp_path)
    request["batch"].update(selection)
    if hosts == 1:
        run = _FakeRunner()
        run.default = fake_completed(_status("done"))
        run.outputs = {"report.json": _sim_report()}
    else:
        _split_runner(monkeypatch)
        run = sb._run_subprocess
        request.update(
            remote={"hosts": hosts},
            corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1]},
        )
    documents, capture = uploaded_job_documents(run)
    monkeypatch.setattr(sb, "_run_subprocess", capture)
    _write_body(tmp_path)
    report = sim.run_sim(str(_write_request(tmp_path, request)))
    remote = report["environment"]["remote"]
    jobs = remote.get("fleet", [remote])
    expected = selection.get("capacity", SPOT)
    assert len(documents) == len(jobs) == hosts
    for document in documents.values():
        assert document.get("capacity") == (
            ON_DEMAND if expected == ON_DEMAND else None
        )
        jsonschema.validate(document, SCHEMA)
    assert remote["capacity"] == expected
    for entry in jobs:
        assert entry["capacity"] == expected


@pytest.mark.parametrize("shard_size", [1, 3])
@pytest.mark.parametrize("selection", [{}, {"capacity": ON_DEMAND}])
def test_deck_upload_and_report(tmp_path, monkeypatch, shard_size, selection, capsys):
    request = _request(tmp_path, count=3, max_units_per_job=shard_size, **selection)
    dry = dry_run_json(_write_request(tmp_path, request), capsys, monkeypatch)
    assert dry["batch"]["capacity"] == selection.get("capacity", SPOT)
    fleet, documents = _uploading_fleet(monkeypatch)
    report = _run(tmp_path, request)
    expected = selection.get("capacity", SPOT)
    assert len(fleet.specs) == len(documents) == 3 // shard_size
    for document in documents.values():
        assert document.get("capacity") == (
            ON_DEMAND if expected == ON_DEMAND else None
        )
        jsonschema.validate(document, SCHEMA)
    remote = report["environment"]["remote"]
    assert remote["capacity"] == expected
    for shard in remote.get("shards", []):
        assert shard["capacity"] == expected


def _uploading_fleet(monkeypatch):
    """A deck fleet whose ``submit`` runs the real ``submit_job`` against a
    capturing runner before the fake stores the spec, so a test reads the
    ``job.json`` bytes klt would upload."""
    fleet = _MultiFleet()
    real_submit = sb.submit_job
    documents = {}

    def submit(config, job_id, spec, **kwargs):
        def capture(argv, timeout_s):
            if (uploaded := uploaded_job(argv)) is not None:
                documents[uploaded[0]] = json.loads(uploaded[1].read_text())
            return fake_completed()

        real_submit(config, job_id, spec, runner=capture, progress=False)
        fleet.submit(config, job_id, spec, **kwargs)

    _install(monkeypatch, fleet)
    # The submit-only leg binds ``submit_job`` and ``launch_job`` by name at import.
    from klayout_tools import sim_batch_async as sba

    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sba, "submit_job", submit)
    monkeypatch.setattr(sba, "launch_job", fleet.launch)
    return fleet, documents


@pytest.mark.parametrize("hosts", [1, 2])
def test_corner_submit_only_uploads_the_capacity(tmp_path, monkeypatch, hosts):
    request = _ceiling_request(tmp_path, capacity=ON_DEMAND)
    if hosts == 1:
        run = _FakeRunner()
        run.default = fake_completed(_status("done"))
    else:
        _split_runner(monkeypatch)
        run = sb._run_subprocess
        request.update(
            remote={"hosts": hosts},
            corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [0, 1]},
        )
    documents, capture = uploaded_job_documents(run)
    monkeypatch.setattr(sb, "_run_subprocess", capture)
    _write_body(tmp_path)
    submitted = sim.run_sim(
        str(_write_request(tmp_path, request)),
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert submitted["status"] == "submitted"
    assert len(documents) == hosts
    assert all(d["capacity"] == ON_DEMAND for d in documents.values())


def test_deck_submit_only_uploads_the_capacity(tmp_path, monkeypatch):
    write_stub_engine(tmp_path)
    _fleet, documents = _uploading_fleet(monkeypatch)
    request = batch_deck_request(tmp_path)
    request["batch"]["capacity"] = ON_DEMAND
    submitted = _run(tmp_path, request, submit_only=True)
    assert submitted["status"] == "submitted"
    assert documents[submitted["job_id"]]["capacity"] == ON_DEMAND


# --------------------------------------------------------------------------- #
# Collecting a previously submitted job: the stored job spec decides
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "stored, local, expected",
    [
        ({"capacity": ON_DEMAND}, SPOT, ON_DEMAND),
        ({}, ON_DEMAND, SPOT),
        ({"capacity": ON_DEMAND}, ON_DEMAND, ON_DEMAND),
    ],
)
def test_corner_attach_reports_the_stored_capacity(
    tmp_path, monkeypatch, stored, local, expected
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    runner.queue(
        "/job.json -", fake_completed(json.dumps({"cmd": "klt sim", **stored}))
    )
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    request = _ceiling_request(tmp_path, capacity=local)
    _write_body(tmp_path)
    report = sim.run_sim(
        str(_write_request(tmp_path, request)), attach_job_id="old-job"
    )
    remote = report["environment"]["remote"]
    assert remote["job_id"] == "old-job"
    assert remote["capacity"] == expected
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize(
    "stored, expected_top",
    [
        ([{"capacity": ON_DEMAND}] * 2, ON_DEMAND),
        ([{}, {}], SPOT),
        ([{"capacity": ON_DEMAND}, {}], None),
    ],
)
def test_corner_shard_attach_reports_stored_capacities(
    tmp_path, monkeypatch, stored, expected_top
):
    runner, _ = _split_runner(monkeypatch)
    request = _ceiling_request(tmp_path, max_units_per_job=1)
    request["corners"] = {"temperature_c": [0, 1]}
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, request))
    submitted = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "out"))
    for shard, fields in zip(submitted["shards"], stored, strict=True):
        runner.queue(
            f"/{shard['job_id']}/job.json -",
            fake_completed(json.dumps({"cmd": "true", **fields})),
        )
    runner.calls.clear()
    report = sim.run_sim(path, attach_job_id=submitted["manifest_path"])
    remote = report["environment"]["remote"]
    assert [entry["capacity"] for entry in remote["fleet"]] == [
        s.get("capacity", SPOT) for s in stored
    ]
    assert remote.get("capacity") == expected_top
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize(
    "size, stored, expected_top",
    [
        (3, [{"capacity": ON_DEMAND}], ON_DEMAND),
        (3, [{}], SPOT),
        (1, [{"capacity": ON_DEMAND}] * 3, ON_DEMAND),
        (1, [{}] * 3, SPOT),
        (1, [{"capacity": ON_DEMAND}, {}, {}], None),
    ],
)
def test_deck_attach_reports_stored_capacities(
    tmp_path, monkeypatch, size, stored, expected_top
):
    fleet = _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=3, max_units_per_job=size, capacity=SPOT)
    _run(tmp_path, request)
    # Emulate contracts written by a previous submitter using this request.
    for job, fields in zip(fleet.specs, stored, strict=True):
        fleet.specs[job] = replace(fleet.specs[job], capacity=fields.get("capacity"))
    target = (
        str(tmp_path / "out/batch-shards.json")
        if size == 1
        else next(iter(fleet.specs))
    )
    report = _run(tmp_path, request, attach_job_id=target)
    assert report["status"] == "pass"
    remote = report["environment"]["remote"]
    assert remote.get("capacity") == expected_top
    for shard in remote.get("shards", []):
        assert shard["capacity"] == stored[
            list(fleet.specs).index(shard["job_id"])
        ].get("capacity", SPOT)


# --------------------------------------------------------------------------- #
# The memory preflight's admission follows the job's capacity
# --------------------------------------------------------------------------- #


def _plan(tmp_path, runner, **fields):
    config = _config(tmp_path, **fields)
    return plan_batch_job(
        config,
        unit_count=1,
        timeout_s=60.0,
        runner=runner,
        request={"options": {"mem_per_worker_mb": 5120, "max_workers": 8}},
    )[0]


def test_admission_asks_for_the_jobs_capacity(tmp_path):
    runner = _FakeRunner()
    fakes.fleet(runner)
    fakes.fleet(runner)

    _plan(tmp_path, runner, capacity=SPOT)
    _plan(tmp_path, runner, capacity=ON_DEMAND)

    spot, on_demand = [argv for argv in runner.calls if "admission" in argv]
    script = str(_config(tmp_path).provision_script)
    assert spot == [
        script,
        "admission",
        "--image-profile",
        "sim",
        "--instances",
        "1",
        "--profile",
        sb.DEFAULT_BATCH_PROFILE,
        "--region",
        "us-east-1",
    ]
    assert on_demand == spot[:6] + ["--capacity", ON_DEMAND] + spot[6:]


def test_memory_assessment_cache_is_isolated_by_capacity(tmp_path):
    runner = _FakeRunner()
    fakes.fleet(runner)
    fakes.fleet(runner)
    request = {"options": {"mem_per_worker_mb": 5120, "max_workers": 8}}

    def admissions():
        return [argv for argv in runner.calls if "admission" in argv]

    def assess(capacity):
        return plan_batch_job(
            _config(tmp_path, capacity=capacity),
            unit_count=1,
            timeout_s=60.0,
            runner=runner,
            request=request,
        )[0]["instance_memory"]

    assert assess(SPOT)["assessed"] is True
    assert assess(ON_DEMAND)["assessed"] is True
    assert assess(ON_DEMAND)["assessed"] is True
    assert assess(SPOT)["assessed"] is True
    # One read per capacity: neither answer is reused for the other.
    assert ["--capacity" in argv for argv in admissions()] == [False, True]


# --------------------------------------------------------------------------- #
# A command list shares the submit seam
# --------------------------------------------------------------------------- #


def test_command_list_uploads_and_reports_the_capacity(tmp_path, request):
    # The fake transport of ``test_sim_commands`` keeps every upload.
    transport = request.getfixturevalue("fake")
    request.getfixturevalue("no_local_run")
    unit = {"id": "u1", "argv": ["sh", "-c", "echo hello"], "outputs": []}
    request = _write(
        tmp_path / "req.json",
        {"commands": [unit], "batch": {"capacity": ON_DEMAND}},
    )
    approvals = _write(
        tmp_path / "ap.json",
        {
            "schema_version": 1,
            "approvals": [
                {
                    "id": "a",
                    "interpreter": "sh",
                    "allowed_arguments": [["-c", "echo hello"]],
                }
            ],
        },
    )
    report = sim.run_sim(request, backend="batch", command_approvals=approvals)
    assert transport.job_json["capacity"] == ON_DEMAND
    assert report["environment"]["remote"]["capacity"] == ON_DEMAND
