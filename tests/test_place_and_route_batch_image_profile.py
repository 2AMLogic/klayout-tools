"""OpenROAD fleet profile selection for blocking and asynchronous batch jobs.

Reuses ``test_place_and_route_batch``'s fake transport: every ``aws`` /
launch-script call is recorded, and OpenROAD on this host fails the test.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from a sibling module)

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from subprocess import CompletedProcess

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route_batch_job as par_job
from klayout_tools import sim_batch
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route_batch import _FakeRunner, _run, _status, fake
from test_place_and_route_batch_async_cli import _cli
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PROFILE_CODE = sim_batch.BATCH_IMAGE_PROFILE_CODE


def _set_batch(fake: _FakeRunner, **fields: object) -> None:
    path = Path(fake.request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    request.setdefault("batch", {}).update(fields)
    path.write_text(json.dumps(request), encoding="utf-8")


@pytest.fixture
def fleet_env(tmp_path):
    path = tmp_path / "batch-fleet.env"
    path.write_text(
        "BATCH_MAX_JOB_SECONDS=3600\n"
        "BATCH_HEAVY_MAX_JOB_SECONDS=7200\n"
        "BATCH_HEAVYLONG_MAX_JOB_SECONDS=28800\n"
    )
    return path


def _assert_jobs(fake, profile, timeout_s):
    schema_path = (
        Path(__file__).resolve().parents[1] / "docs/schemas/batch-job-spec.schema.json"
    )
    schema = json.loads(schema_path.read_text())
    assert fake.launched
    for job_id in fake.launched:
        job = json.loads(fake.upload(job_id, "job.json").read_text())
        jsonschema.validate(job, schema)
        assert (job["image_profile"], job["timeout_seconds"]) == (profile, timeout_s)
    # The launcher reads the profile from job.json.
    launches = [call for call in fake.calls if "launch" in call]
    assert launches and all("--image-profile" not in call for call in launches)


def test_the_vocabulary_is_limited_to_supported_openroad_profiles():
    assert par_job.PAR_IMAGE_PROFILES == ("heavy", "heavylong")


@pytest.mark.parametrize(
    ("batch", "profile", "timeout_s"),
    [
        ({}, "heavy", 14400),
        ({"image_profile": "heavy"}, "heavy", 14400),
        ({"image_profile": "heavylong"}, "heavylong", 14400),
        ({"image_profile": "heavylong", "job_timeout_s": 21600}, "heavylong", 21600),
    ],
)
def test_every_rebuilt_corner_uses_the_selected_profile(
    fake, fleet_env, batch, profile, timeout_s
):
    _set_batch(fake, **batch)
    report = _run(fake)

    assert report["status"] == "ok"
    assert len(fake.launched) == len(CORNERS)
    _assert_jobs(fake, profile, timeout_s)
    fleet = report["environment"]["remote"]["fleet"]
    assert [block["image_profile"] for block in fleet] == [profile] * len(CORNERS)


@pytest.mark.parametrize(
    "value",
    ["sim", "simlong", "simxlong", "stage", "unknown", "heavy ", "HEAVY", None, 1, []],
)
def test_any_other_profile_is_refused_before_any_aws_call(fake, value):
    _set_batch(fake, image_profile=value)

    with pytest.raises(PlaceAndRouteError, match="request.batch.image_profile") as ei:
        _run(fake)

    assert ei.value.code == PROFILE_CODE
    assert "must be one of heavy, heavylong" in str(ei.value)
    assert "no local fallback" in str(ei.value)
    assert fake.calls == [] and fake.launched == []


@pytest.mark.parametrize("attach", [False, True], ids=["blocking", "submit-attach"])
def test_single_unit_waits_for_the_full_heavylong_job(
    fake, fleet_env, monkeypatch, capsys, attach
):
    request_path = _single(fake)
    _set_batch(fake, image_profile="heavylong", job_timeout_s=28800)
    # Still running one second before the requested eight-hour timeout.
    clock = iter([0, 28799, 28800])
    monkeypatch.setattr(
        sim_batch,
        "poll_status",
        partial(sim_batch.poll_status, monotonic=clock.__next__),
    )
    fake.fail_once["/status.json"] = fake_completed(stdout=_status("running"))
    flags = ["--backend", "batch"]
    if attach:
        assert _cli(request_path, *flags, "--submit-only") == 0
        receipt = json.loads(capsys.readouterr().out)
        # A collecting session can omit the submit-side settings.
        _single(fake)
        flags.extend(["--attach", receipt["manifest_path"]])
    assert _cli(request_path, *flags) == 0
    report = json.loads(capsys.readouterr().out)

    assert len(fake.launched) == 1
    _assert_jobs(fake, "heavylong", 28800)
    assert report["status"] == "ok"
    assert report["environment"]["remote"]["image_profile"] == "heavylong"


def test_heavylong_uses_its_configured_ceiling(fake, fleet_env):
    fleet_env.write_text(
        "BATCH_MAX_JOB_SECONDS=3600\nBATCH_HEAVYLONG_MAX_JOB_SECONDS=25000\n"
    )
    config = par_job.resolve_fleet_config(
        {"batch": {"image_profile": "heavylong"}}, None, 14400, "no fallback"
    )
    assert (config.max_job_seconds, config.max_job_seconds_source) == (
        25000,
        "fleet_config",
    )

    _set_batch(fake, image_profile="heavylong", max_job_seconds=25001)
    with pytest.raises(
        PlaceAndRouteError, match="BATCH_HEAVYLONG_MAX_JOB_SECONDS"
    ) as exc:
        _run(fake)
    assert exc.value.code == PROFILE_CODE
    assert fake.calls == []


@pytest.mark.parametrize("fleet_value", [None, "", "bogus", "0", "inf"])
def test_heavylong_requires_its_fleet_key_even_with_a_client_budget(
    fake, fleet_env, monkeypatch, fleet_value
):
    content = "BATCH_MAX_JOB_SECONDS=3600\nBATCH_HEAVY_MAX_JOB_SECONDS=7200\n"
    if fleet_value is not None:
        content += f"BATCH_HEAVYLONG_MAX_JOB_SECONDS={fleet_value}\n"
    fleet_env.write_text(content)
    monkeypatch.setenv(sim_batch.MAX_JOB_SECONDS_ENV, "7200")
    _set_batch(fake, image_profile="heavylong")
    with pytest.raises(
        PlaceAndRouteError, match="BATCH_HEAVYLONG_MAX_JOB_SECONDS"
    ) as exc:
        _run(fake)
    assert exc.value.code == PROFILE_CODE
    assert fake.calls == []


def test_the_single_job_names_the_openroad_profile(fake):
    request_path = _single(fake)

    report = run_place_and_route(request_path, backend="batch")

    assert len(fake.launched) == 1
    _assert_jobs(fake, "heavy", 14400)
    assert report["environment"]["remote"]["image_profile"] == "heavy"


def test_a_sim_profile_is_refused_before_upload_on_the_single_run(fake):
    request_path = _single(fake)
    _set_batch(fake, image_profile="simlong")

    with pytest.raises(PlaceAndRouteError, match="request.batch.image_profile") as ei:
        run_place_and_route(request_path, backend="batch")

    assert ei.value.code == PROFILE_CODE
    assert fake.calls == [] and fake.launched == []


def test_the_variant_and_the_profile_travel_together(fake):
    # An ihp-* variant: the fleet routes by pdk_variant only when job.json
    # names no image_profile, so the explicit profile wins and the two
    # fields do not conflict.
    config = par_job.resolve_fleet_config({}, None, 60, "no fallback")
    uploads = []

    def capture(argv, timeout_s):
        uploads.append(Path(argv[argv.index("cp") + 1]).read_bytes())
        return CompletedProcess(argv, 0, "", "")

    sim_batch.submit_job(
        config,
        "fixture",
        sim_batch.BatchJobSpec(cmd="true", pdk_variant="ihp-x"),
        runner=capture,
    )

    (document,) = (json.loads(data) for data in uploads)
    assert (document["pdk_variant"], document["image_profile"]) == ("ihp-x", "heavy")
