"""``image_profile: "simxlong"``: the four-hour opt-in sim profile (issue #10889).

The fleet defines it beside ``sim`` and ``simlong`` on the same image, with its
whole-job ceiling at ``BATCH_SIMXLONG_MAX_JOB_SECONDS``. The cases the three
profiles share -- a budget above, at or below the ceiling -- run for it from
``tests/test_sim_batch_image_profile.py``'s ``PROFILE_CEILINGS``; this module
holds what is its own, because that one sits near its file-size ratchet
ceiling. Nothing here touches AWS or S3.
"""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import TimeoutExpired

import jsonschema
import pytest

from klayout_tools import sim, sim_batch_memory
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_refusal import (
    BatchLaunchUnknown,
    capacity_error,
    capacity_limit,
)
from test_sim_batch import FAKE_BUCKET, _config, _FakeRunner, _launches
from test_sim_batch_resume_attach_map import HOSTS, UNITS, _fleet
from test_sim_decks import TestBatchAsync as _TestBatchAsync
from test_sim_decks_batch_split import _MultiFleet, _run
from test_sim_decks_batch_split import _request as _deck_request

KEY = "BATCH_SIMXLONG_MAX_JOB_SECONDS"
#: What 2am's ``batch-fleet.env`` states for the three ``klt sim`` profiles.
FLEET_ENV = (
    f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
    f"{KEY}=14400\n"
)
#: A fleet checkout from before the profile: it has no key for it.
OLDER_FLEET_ENV = FLEET_ENV.replace(f"{KEY}=14400\n", "")
SCHEMA = Path(__file__).resolve().parents[1] / "docs/schemas/batch-job-spec.schema.json"


@pytest.fixture(autouse=True)
def _no_host_budget(monkeypatch):
    for name in (sb.MAX_JOB_SECONDS_ENV, sim.BACKEND_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def one_unit(tmp_path, monkeypatch):
    """A one-corner ``simxlong`` request beside a fleet config, and the fake
    transport's call log: ``write(...)`` restates the request on disk."""
    script = tmp_path / "provision.sh"
    script.touch(mode=0o755)
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)
    (tmp_path / "body.spice").write_text(".param vdd=1\nVdd vdd 0 {vdd}\nR1 vdd 0 1k\n")
    (tmp_path / "corners.lib").write_text("* models\n")
    calls: list[list[str]] = []
    monkeypatch.setattr(
        sb, "_run_subprocess", lambda argv, timeout_s: calls.append(argv)
    )
    path = tmp_path / "request.json"

    def write(timeout_s=60, **batch):
        request = {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 10n"},
            "models": {"lib": "corners.lib"},
            "corners": {"process": ["TYP"]},
            "options": {"timeout_s": timeout_s},
            "batch": {
                "provision_script_path": str(script),
                "image_profile": "simxlong",
                **batch,
            },
        }
        path.write_text(json.dumps(request))
        return str(path)

    write.calls = calls
    return write


def _uploaded_jobs(monkeypatch) -> list[dict]:
    """Every ``job.json`` the transport is asked to upload, as it was sent."""
    documents: list[dict] = []
    inner = sb._run_subprocess

    def record(argv, timeout_s):
        if "cp" in argv and argv[argv.index("cp") + 2].endswith("/job.json"):
            documents.append(json.loads(Path(argv[argv.index("cp") + 1]).read_text()))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", record)
    return documents


def test_every_job_of_a_sharded_run_carries_the_profile(tmp_path, monkeypatch):
    world = _fleet(tmp_path, monkeypatch)
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)
    request = json.loads(Path(world.request_path).read_text())
    request["batch"]["image_profile"] = "simxlong"
    Path(world.request_path).write_text(json.dumps(request))
    documents = _uploaded_jobs(monkeypatch)

    report = world.run()

    assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert len(documents) == len(_launches(world.runner)) == HOSTS
    schema = json.loads(SCHEMA.read_text())
    for document in documents:
        assert document["image_profile"] == "simxlong"
        jsonschema.validate(document, schema)
    # The launcher reads the profile from job.json: klt passes no flag for it.
    assert all("--image-profile" not in argv for argv in _launches(world.runner))
    remote = report["environment"]["remote"]
    assert remote["image_profile"] == "simxlong"
    assert [job["image_profile"] for job in remote["fleet"]] == ["simxlong"] * HOSTS


def test_every_job_of_a_split_deck_list_carries_the_profile(tmp_path, monkeypatch):
    documents = []

    class Recording(_MultiFleet):
        def submit(self, config, job_id, spec, **kwargs):
            documents.append(config.job_document(spec))
            super().submit(config, job_id, spec, **kwargs)

    _TestBatchAsync.install(monkeypatch, Recording())
    request = _deck_request(tmp_path, count=4, image_profile="simxlong")
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV)

    report = _run(tmp_path, request, max_units_per_job=2)

    assert report["status"] == "pass"
    assert [d["image_profile"] for d in documents] == ["simxlong"] * 2
    schema = json.loads(SCHEMA.read_text())
    for document in documents:
        jsonschema.validate(document, schema)
    assert report["environment"]["remote"]["image_profile"] == "simxlong"


def test_dry_run_reports_the_ceiling_the_fleet_config_states(one_unit):
    report = sim.run_sim(one_unit(), backend="batch", dry_run=True)

    assert report["status"] == "valid"
    ceiling = report["job_ceiling"]
    assert (
        ceiling["image_profile"],
        ceiling["max_job_seconds"],
        ceiling["max_job_seconds_source"],
    ) == ("simxlong", 14400, "fleet_config")
    assert ceiling["exceeds_ceiling"] is False
    assert one_unit.calls == []


def test_the_ceiling_is_the_fleet_files_number_not_a_constant(one_unit, tmp_path):
    (tmp_path / "batch-fleet.env").write_text(FLEET_ENV.replace("14400", "21600"))

    ceiling = sim.run_sim(one_unit(), backend="batch", dry_run=True)["job_ceiling"]

    assert (ceiling["max_job_seconds"], ceiling["max_job_seconds_source"]) == (
        21600,
        "fleet_config",
    )


def test_enforce_admits_one_unit_up_to_the_ceiling_less_the_reserve(one_unit):
    # 14280 s + the client's 120 s reserve is the 14400 s ceiling exactly.
    fits = one_unit(timeout_s=14280, job_ceiling_check="enforce")
    report = sim.run_sim(fits, backend="batch", dry_run=True)
    assert report["status"] == "valid"
    assert report["job_ceiling"]["job_bound_s"] == 14400
    assert report["job_ceiling"]["exceeds_ceiling"] is False

    over = one_unit(timeout_s=14281, job_ceiling_check="enforce")
    for dry_run in (True, False):
        with pytest.raises(sim.SimError) as refused:
            sim.run_sim(over, backend="batch", dry_run=dry_run)
        assert refused.value.code == "batch_job_ceiling_exceeded"
        assert "whole-job ceiling of 14400s" in str(refused.value)
        assert "at most 14280s" in str(refused.value)
    assert one_unit.calls == []


#: Fleet files that state no ceiling for the profile: the key absent (an older
#: checkout, or no fleet values at all), blank, or not a positive finite number.
NO_CEILING = {
    "older-checkout": OLDER_FLEET_ENV,
    "empty-file": "",
    **{
        f"value-{bad or 'blank'}": OLDER_FLEET_ENV + f"{KEY}={bad}\n"
        for bad in ("", '""', "abc", "0", "-5", "inf", "nan")
    },
}


@pytest.mark.parametrize("budget", [None, "request", "env"])
@pytest.mark.parametrize("fleet_env", NO_CEILING.values(), ids=NO_CEILING)
def test_without_a_usable_key_the_profile_is_refused_whatever_the_budget(
    one_unit, tmp_path, monkeypatch, fleet_env, budget
):
    """An older fleet checkout runs a name it does not know under the 3600 s
    cap, so the client never plans one: not under the shared ceiling, and not
    under the caller's own budget, which the fleet would not honour."""
    (tmp_path / "batch-fleet.env").write_text(fleet_env)
    batch = {"bucket": FAKE_BUCKET}
    if budget == "request":
        batch["max_job_seconds"] = 3000
    elif budget == "env":
        monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "3000")
    path = one_unit(**batch)

    for dry_run in (True, False):
        with pytest.raises(sim.SimError) as refused:
            sim.run_sim(path, backend="batch", dry_run=dry_run)
        assert refused.value.code == "batch_image_profile_invalid"
        message = str(refused.value)
        assert f"image_profile 'simxlong' requires {KEY}" in message
        assert "3600" not in message
    assert one_unit.calls == []


@pytest.mark.parametrize("missing", ["provision_script_path", "bucket"])
def test_corner_dry_run_skips_the_ceiling_without_host_config(
    one_unit, tmp_path, monkeypatch, missing
):
    """The missing profile key is checked only once both settings resolve."""
    for name in (sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "batch-fleet.env").write_text("")
    path = one_unit(bucket=FAKE_BUCKET)
    request = json.loads(Path(path).read_text())
    del request["batch"][missing]
    Path(path).write_text(json.dumps(request))

    report = sim.run_sim(path, backend="batch", dry_run=True)

    assert report["status"] == "valid"
    assert "job_ceiling" not in report
    assert one_unit.calls == []


def test_the_default_profile_is_untouched_by_the_new_key(one_unit):
    path = one_unit()
    request = json.loads(Path(path).read_text())
    del request["batch"]["image_profile"]
    Path(path).write_text(json.dumps(request))

    ceiling = sim.run_sim(path, backend="batch", dry_run=True)["job_ceiling"]

    assert (ceiling["image_profile"], ceiling["max_job_seconds"]) == ("sim", 3600)


def test_memory_preflight_asks_admission_for_the_profile(tmp_path):
    config = _config(tmp_path, image_profile="simxlong")
    argv = sim_batch_memory._admission_argv(config)
    assert argv[1:4] == ["admission", "--image-profile", "simxlong"]


def test_the_profiles_vcpu_slice_refusal_is_a_capacity_refusal():
    """The fleet's own text for a full ``simxlong`` slice (Spot only)."""
    stderr = (
        "error: 64 vCPU already running in the simxlong slice + 1 instance(s) "
        "of up to 32 vCPU exceeds the simxlong slice BATCH_SIMXLONG_MAX_VCPU=64"
    )
    limit = capacity_limit(stderr, 75)
    assert limit == "profile_vcpu_slice"
    error = capacity_error("launch failed", "simxlong", limit, "")
    assert error.code == "batch_no_capacity"
    assert error.refusal["image_profile"] == "simxlong"


def test_a_launch_of_unknown_outcome_names_the_launch_timeout_knob(tmp_path):
    """``simxlong`` gets the ``klt sim`` recovery hint, as the other two do."""
    runner = _FakeRunner()
    runner.queue("launch", TimeoutExpired("launch", 1))
    config = _config(tmp_path, image_profile="simxlong")
    with pytest.raises(BatchLaunchUnknown) as unknown:
        sb.launch_job(config, "job-1", runner=runner)
    assert "batch.launch_timeout_s" in unknown.value.recovery_hint
