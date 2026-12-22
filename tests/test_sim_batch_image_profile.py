"""Fleet image selection through batch preflight, job upload and reporting."""

import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_plan import plan_batch_job


@pytest.fixture
def request_on_fleet(tmp_path, monkeypatch):
    script = tmp_path / "provision.sh"
    script.touch(mode=0o755)
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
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
        "lean",
        "kicad",
        "radiant",
        "fpga",
        "other",
        "SIMLONG",
        " simlong ",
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
