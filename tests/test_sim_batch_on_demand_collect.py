"""``request.batch.capacity`` (issue #10198) after submission: the report of a
collected job, the memory preflight's admission and the command-list path.
The request knob, the dry run and the upload are in
``test_sim_batch_on_demand``, whose capacity values and offline fixtures this
module shares.
"""

import json
from dataclasses import replace

import pytest

from helpers import batch_memory_fakes as fakes
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_plan import plan_batch_job
from test_sim_batch import (
    _ceiling_request,
    _config,
    _FakeRunner,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_on_demand import (
    ON_DEMAND,
    SPOT,
    _fresh_read_cache,  # noqa: F401  (autouse pytest fixture)
    offline_transport,  # noqa: F401  (autouse pytest fixture)
)
from test_sim_commands import (
    _write,
    fake,  # noqa: F401  (pytest fixture)
    no_local_run,  # noqa: F401  (pytest fixture)
)
from test_sim_decks_batch_split import _install_and_fleet, _request, _run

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
