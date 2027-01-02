"""Fleet image selection through batch preflight, job upload and reporting."""

import json
from pathlib import Path
from unittest.mock import Mock

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_async, sim_batch_cancel, sim_set_member
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_fleet_status import list_fleet_jobs
from klayout_tools.sim_batch_plan import plan_batch_job, preflight_batch_request
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_resume_attach_map import UNITS, _fleet, _shard_units
from test_sim_decks import TestBatchAsync as _TestBatchAsync
from test_sim_decks import write_request
from test_sim_decks_batch_split import _MultiFleet, _run
from test_sim_decks_batch_split import _request as _deck_request


@pytest.fixture
def request_on_fleet(tmp_path, monkeypatch):
    script = tmp_path / "provision.sh"
    script.touch(mode=0o755)
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
        "BATCH_SIMXLONG_MAX_JOB_SECONDS=14400\n"
    )
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    return {"batch": {"provision_script_path": str(script), "bucket": "example-bucket"}}


def resolve(request):
    return sb.resolve_batch_config(
        request, corner_count=1, timeout_s=4000, check_runner=False
    )


def uploaded_job(config):
    from subprocess import CompletedProcess

    uploads = []

    def capture(argv, timeout_s):
        assert "cp" in argv
        path = Path(argv[argv.index("cp") + 1])
        assert path.name == "job.json"
        uploads.append(path.read_bytes())
        return CompletedProcess(argv, 0, "", "")

    sb.submit_job(config, "fixture", sb.BatchJobSpec(cmd="true"), runner=capture)
    (document,) = uploads
    return document


def test_opt_in_controls_the_uploaded_job_and_ceiling(request_on_fleet):
    batch = request_on_fleet["batch"]
    batch["job_ceiling_check"] = "enforce"
    default = resolve(request_on_fleet)
    batch["image_profile"] = "sim"
    assert (
        uploaded_job(resolve(request_on_fleet))
        == uploaded_job(default)
        == b'{"cmd": "true"}'
    )
    with pytest.raises(sim.SimError) as exc:
        plan_batch_job(default, unit_count=1, timeout_s=4000)
    assert exc.value.code == "batch_job_ceiling_exceeded"

    batch["image_profile"] = "simlong"
    config = resolve(request_on_fleet)
    document = json.loads(uploaded_job(config))
    assert document == {"cmd": "true", "image_profile": "simlong"}
    schema = (
        Path(__file__).resolve().parents[1] / "docs/schemas/batch-job-spec.schema.json"
    )
    jsonschema.validate(document, json.loads(schema.read_text()))
    ceiling, hosts = plan_batch_job(config, unit_count=1, timeout_s=4000)
    assert (ceiling["image_profile"], hosts) == ("simlong", 1)
    assert (ceiling["max_job_seconds"], ceiling["max_job_seconds_source"]) == (
        7200,
        "fleet_config",
    )
    assert sb.batch_environment(config, "fixture", {})["image_profile"] == "simlong"
    batch.update(job_ceiling_check="split", job_timeout_s=6000)
    bound, _ = plan_batch_job(resolve(request_on_fleet), unit_count=2, timeout_s=4000)
    assert (bound["image_profile"], bound["job_bound_s"]) == ("simlong", 6000)


@pytest.mark.parametrize(
    "value",
    [
        "heavy",
        "heavylong",
        "lean",
        "kicad",
        "radiant",
        "fpga",
        "other",
        "SIMLONG",
        " simlong ",
        "SIMXLONG",
        "simxxlong",
        [],
        False,
        None,
    ],
)
def test_invalid_profile_fails_on_submit_and_request_only_preflight(
    request_on_fleet, value
):
    request_on_fleet["batch"]["image_profile"] = value
    with pytest.raises(sim.SimError, match="simlong"):
        resolve(request_on_fleet)
    with pytest.raises(sim.SimError, match="simlong"):
        sb._validate_batch_request_knobs({"image_profile": value})


#: Each ``klt sim`` profile, the ceiling ``request_on_fleet`` configures for it
#: and the ``batch-fleet.env`` key the client reads that ceiling from.
PROFILE_CEILINGS = [
    ("sim", 3600, "BATCH_MAX_JOB_SECONDS"),
    ("simlong", 7200, "BATCH_SIMLONG_MAX_JOB_SECONDS"),
    ("simxlong", 14400, "BATCH_SIMXLONG_MAX_JOB_SECONDS"),
]

#: The two sources a caller can state a budget in, and how an error names each.
BUDGET_SOURCES = {
    "request": "request.batch.max_job_seconds",
    "env": f"${sb.MAX_JOB_SECONDS_ENV}",
}


#: Fleet-key values that state no usable limit: nothing is compared with them.
UNUSABLE = ("abc", "0", "-5", "inf")


def set_budget(source, value, batch, monkeypatch):
    if source == "request":
        batch["max_job_seconds"] = value
    else:
        monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, str(value))


def test_profile_ceiling_is_required_even_with_override(
    request_on_fleet, tmp_path, monkeypatch
):
    batch = request_on_fleet["batch"]
    batch["image_profile"] = "simlong"
    # The environment fallback is held to the profile's limit (issue #10357).
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "7400")
    with pytest.raises(sim.SimError, match=r"\$KLT_BATCH_MAX_JOB_SECONDS 7400s"):
        resolve(request_on_fleet)
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "7100")
    config = resolve(request_on_fleet)
    assert (config.max_job_seconds, config.max_job_seconds_source) == (7100, "env")
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV)
    batch["max_job_seconds"] = 7000
    config = resolve(request_on_fleet)
    assert (config.max_job_seconds, config.max_job_seconds_source) == (7000, "request")
    (tmp_path / "batch-fleet.env").write_text("BATCH_MAX_JOB_SECONDS=3600\n")
    with pytest.raises(sim.SimError, match="BATCH_SIMLONG_MAX_JOB_SECONDS"):
        resolve(request_on_fleet)
    with pytest.raises(sim.SimError, match="BATCH_SIMLONG_MAX_JOB_SECONDS"):
        sb.dry_run_runner_check(request_on_fleet, corner_count=1, timeout_s=4000)


@pytest.mark.parametrize("source", BUDGET_SOURCES)
@pytest.mark.parametrize(("profile", "ceiling", "fleet_key"), PROFILE_CEILINGS)
@pytest.mark.parametrize("check", ["warn", "enforce", "split"])
def test_budget_above_the_profile_ceiling_is_refused_before_upload(
    tmp_path, request_on_fleet, monkeypatch, profile, ceiling, fleet_key, check, source
):
    batch = request_on_fleet["batch"]
    batch.update(image_profile=profile, job_ceiling_check=check)
    set_budget(source, ceiling + 300, batch, monkeypatch)
    with pytest.raises(sim.SimError) as exc:
        resolve(request_on_fleet)
    assert exc.value.code == "batch_image_profile_invalid"
    message = str(exc.value)
    assert message.startswith(f"{BUDGET_SOURCES[source]} {ceiling + 300:g}s is above")
    for part in (repr(profile), f"{ceiling:g}s", fleet_key):
        assert part in message

    calls = []
    monkeypatch.setattr(
        sb, "_run_subprocess", lambda argv, timeout_s: calls.append(argv)
    )
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                **request_on_fleet,
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 10n"},
                "models": {"lib": "corners.lib"},
                "corners": {"process": ["TYP"]},
                "options": {"timeout_s": 4000},
            }
        )
    )
    (tmp_path / "body.spice").write_text(".param vdd=1\nVdd vdd 0 {vdd}\nR1 vdd 0 1k\n")
    (tmp_path / "corners.lib").write_text("* models\n")
    with pytest.raises(sim.SimError) as submitted:
        sim.run_sim(str(path), backend="batch")
    assert str(submitted.value) == message
    assert calls == []
    with pytest.raises(sim.SimError) as dried:
        sim.run_sim(str(path), backend="batch", dry_run=True)
    assert str(dried.value) == message


def test_ceiling_error_preserves_fractional_seconds(request_on_fleet, tmp_path):
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_SIMLONG_MAX_JOB_SECONDS=7200.000000000001\n"
    )
    request_on_fleet["batch"].update(
        image_profile="simlong", max_job_seconds=7200.000000000002
    )
    with pytest.raises(sim.SimError) as exc:
        resolve(request_on_fleet)
    message = str(exc.value)
    assert "max_job_seconds 7200.000000000002s" in message
    assert "ceiling of 7200.000000000001s" in message
    assert "use at most 7200.000000000001s" in message


@pytest.mark.parametrize("source", BUDGET_SOURCES)
@pytest.mark.parametrize(("profile", "ceiling"), [row[:2] for row in PROFILE_CEILINGS])
@pytest.mark.parametrize("below_by", [0, 600], ids=["equal", "lower"])
def test_budget_at_or_below_the_profile_ceiling_is_the_pre_submit_budget(
    request_on_fleet, monkeypatch, profile, ceiling, below_by, source
):
    value = ceiling - below_by
    batch = request_on_fleet["batch"]
    batch.update(image_profile=profile, job_ceiling_check="enforce")
    set_budget(source, value, batch, monkeypatch)
    config = resolve(request_on_fleet)
    assert (config.max_job_seconds, config.max_job_seconds_source) == (value, source)
    assert json.loads(uploaded_job(config))["cmd"] == "true"
    bound, _ = plan_batch_job(config, unit_count=1, timeout_s=value - 120)
    assert (
        bound["max_job_seconds"],
        bound["max_job_seconds_source"],
        bound["exceeds_ceiling"],
    ) == (value, source, False)
    with pytest.raises(sim.SimError) as exc:
        plan_batch_job(config, unit_count=1, timeout_s=value - 119)
    assert exc.value.code == "batch_job_ceiling_exceeded"


def test_valid_request_wins_over_an_environment_budget_above_the_ceiling(
    request_on_fleet, monkeypatch
):
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "7400")
    request_on_fleet["batch"].update(image_profile="simlong", max_job_seconds=7000)
    config = resolve(request_on_fleet)
    assert (config.max_job_seconds, config.max_job_seconds_source) == (7000, "request")


@pytest.mark.parametrize("source", BUDGET_SOURCES)
@pytest.mark.parametrize(
    ("profile", "fleet_env"),
    [
        *(("simlong", f"BATCH_SIMLONG_MAX_JOB_SECONDS={bad}\n") for bad in UNUSABLE),
        *(("sim", f"BATCH_MAX_JOB_SECONDS={bad}\n") for bad in UNUSABLE),
        ("sim", "BATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"),
    ],
    ids=[*(f"simlong-{bad}" for bad in UNUSABLE), *UNUSABLE, "sim-absent"],
)
def test_budget_is_compared_only_with_a_usable_fleet_limit(
    request_on_fleet, tmp_path, monkeypatch, profile, fleet_env, source
):
    (tmp_path / "batch-fleet.env").write_text(fleet_env)
    batch = request_on_fleet["batch"]
    batch["image_profile"] = profile
    set_budget(source, 9999, batch, monkeypatch)
    config = resolve(request_on_fleet)
    assert (config.max_job_seconds, config.max_job_seconds_source) == (9999, source)


def test_dry_run_exercises_the_selected_fleet_profile(tmp_path, request_on_fleet):
    netlist = tmp_path / "body.spice"
    netlist.write_text(".param vdd=1\nVdd vdd 0 {vdd}\nR1 vdd 0 1k\n")
    (tmp_path / "corners.lib").write_text("* models\n")
    request = {
        **request_on_fleet,
        "netlist": netlist.name,
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "models": {"lib": "corners.lib"},
        "corners": {"process": ["TYP"]},
        "options": {"timeout_s": 4000},
    }
    path = tmp_path / "request.json"

    def dry_run():
        path.write_text(json.dumps(request))
        return sim.run_sim(str(path), backend="batch", dry_run=True)

    request["batch"]["job_ceiling_check"] = "enforce"
    with pytest.raises(sim.SimError) as exc:
        dry_run()
    assert exc.value.code == "batch_job_ceiling_exceeded"
    request["batch"]["image_profile"] = "simlong"
    result = dry_run()
    assert result["status"] == "valid"
    assert result["job_ceiling"]["image_profile"] == "simlong"
    assert result["job_ceiling"]["job_bound_s"] == 4120
    assert result["job_ceiling"]["max_job_seconds"] == 7200

    request["batch"]["job_ceiling_check"] = "split"
    request["corners"]["params"] = {"vdd": [1.0, 1.1]}
    result = dry_run()
    assert result["job_ceiling"]["effective_hosts"] == 2
    assert result["job_ceiling"]["image_profile"] == "simlong"


def test_other_batch_verbs_keep_their_fleet_ceiling(request_on_fleet, monkeypatch):
    request_on_fleet["batch"]["image_profile"] = "simlong"

    def other_verb():
        return sb.resolve_batch_config(
            request_on_fleet,
            corner_count=1,
            timeout_s=4000,
            check_runner=False,
            image_profiles=None,
        )

    config = other_verb()
    assert config.max_job_seconds == 3600
    assert "image_profile" not in json.loads(uploaded_job(config))
    assert "image_profile" not in sb.batch_environment(config, "fixture", {})
    # No profile is selected, so the environment budget is compared with none.
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "7400")
    config = other_verb()
    assert (config.max_job_seconds, config.max_job_seconds_source) == (7400, "env")


# --- A budget above the ceiling stops a submission, never a collection.


def exceed_ceiling(monkeypatch):
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "3601")


def write_ceiling(tmp_path):
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
        "BATCH_MAX_JOB_SECONDS=3600\n"
    )
    return tmp_path


def test_job_id_attach_and_read_only_verbs_ignore_the_ceiling(tmp_path, monkeypatch):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    write_ceiling(tmp_path)
    path, out = str(_write_request(tmp_path, request)), str(tmp_path / "out")
    job_id = sim.run_sim(path, artifacts_dir=out, submit_only=True)["job_id"]
    exceed_ceiling(monkeypatch)

    report = sim.run_sim(path, artifacts_dir=out, attach_job_id=job_id)
    assert [c["status"] for c in report["corners"]] == ["pass"]
    assert len(_launches(runner)) == 1
    assert sim_batch_async.read_job_status(request, job_id)["state"] == "done"
    envelope = sim_batch_cancel.cancel_job_with_destination(request, job_id)[0]
    assert envelope["state"] == "cancelled"
    sim_batch_cancel.withdraw_queued_job(request, job_id)
    inventory = {
        "observed_at": "2026-09-18T00:00:00Z",
        "instances": [],
        "instance_count": 0,
        "instance_cap": 8,
        "vcpus_in_use": 0,
        "vcpu_budget": None,
    }
    runner.queue("status --json", fake_completed(json.dumps(inventory)))
    assert list_fleet_jobs(request)["jobs"] == []
    tracker = Mock()
    sim_set_member._withdrawal_probe(path, tracker)
    tracker.on_inventory.assert_called_once()
    # `--batch-set` preflights an attaching member as a collection only.
    preflight_batch_request(path, attach_job_id=job_id)
    for options in ({}, {"dry_run": True}, {"resume": True}):
        with pytest.raises(sim.SimError, match="is above"):
            preflight_batch_request(path, **options)


@pytest.fixture
def sharded_fleet(tmp_path, monkeypatch):
    """12 units on 6 shards of the resume tests' fake fleet, under a ceiling."""
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    world = _fleet(tmp_path, monkeypatch)
    write_ceiling(tmp_path)
    return world


@pytest.mark.parametrize("how", ["attach", "resume"])
def test_finished_shards_are_collected_above_the_ceiling(
    sharded_fleet, monkeypatch, how
):
    submitted = sharded_fleet.run(submit_only=True)
    launches = len(_launches(sharded_fleet.runner))
    exceed_ceiling(monkeypatch)
    kwargs = (
        {"attach_job_id": submitted["manifest_path"]}
        if how == "attach"
        else {"resume": True}
    )
    report = sharded_fleet.run(**kwargs)
    assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert len(_launches(sharded_fleet.runner)) == launches


@pytest.mark.parametrize("outstanding", ["failed", "running"])
def test_resume_with_units_to_dispatch_is_refused_above_the_ceiling(
    sharded_fleet, monkeypatch, outstanding
):
    if outstanding == "failed":  # would be launched again
        sharded_fleet.failing = _shard_units(1)
        sharded_fleet.run()
    else:  # would only be re-attached, which is refused all the same
        sharded_fleet.run(submit_only=True)
        jobs = [entry["job_id"] for entry in sharded_fleet.read_map()["shards"]]
        sharded_fleet.pinned = dict.fromkeys(jobs, "running")
    submitted = len(sharded_fleet.submitted)
    launches = len(_launches(sharded_fleet.runner))
    exceed_ceiling(monkeypatch)
    with pytest.raises(sim.SimError) as exc:
        sharded_fleet.run(resume=True)
    assert exc.value.code == "batch_image_profile_invalid"
    assert len(sharded_fleet.submitted) == submitted
    assert len(_launches(sharded_fleet.runner)) == launches


@pytest.mark.parametrize("cap", [None, 2], ids=["job-id", "shard-map"])
def test_deck_collection_ignores_the_ceiling_and_a_deck_launch_does_not(
    tmp_path, monkeypatch, cap
):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    fleet = _MultiFleet()
    _TestBatchAsync.install(monkeypatch, fleet)
    request = _deck_request(tmp_path, count=4)
    write_ceiling(tmp_path)
    split = {} if cap is None else {"max_units_per_job": cap}
    submitted = _run(tmp_path, request, submit_only=True, **split)
    jobs = len(fleet.specs)
    exceed_ceiling(monkeypatch)
    target = submitted["job_id" if cap is None else "manifest_path"]

    assert _run(tmp_path, request, attach_job_id=target, **split)["status"] == "pass"
    # Every unit is now on disk: a resume has nothing to launch.
    assert _run(tmp_path, request, resume=True, **split)["status"] == "pass"
    # Into an empty directory the same resume would launch every unit.
    with pytest.raises(sim.SimError, match="is above"):
        sim.run_sim(
            str(write_request(tmp_path, request)),
            backend="batch",
            artifacts_dir=str(tmp_path / "fresh"),
            resume=True,
            **split,
        )
    assert len(fleet.specs) == jobs
