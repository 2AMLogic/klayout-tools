"""Fleet image selection for ``klt place-and-route --backend batch``
(issue #9421): every job's ``job.json`` names the OpenROAD-carrying ``heavy``
profile, and a request naming any other profile is refused before any
upload or launch.

Reuses ``test_place_and_route_batch``'s fake transport: every ``aws`` /
launch-script call is recorded, and OpenROAD on this host fails the test.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from a sibling module)

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import jsonschema
import pytest

from klayout_tools import place_and_route_batch_job as par_job
from klayout_tools import sim_batch
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route_batch import _FakeRunner, _run, fake
from test_place_and_route_batch_single import _single

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PROFILE_CODE = sim_batch.BATCH_IMAGE_PROFILE_CODE


def _set_image_profile(fake: _FakeRunner, value: object) -> None:
    path = Path(fake.request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    request.setdefault("batch", {})["image_profile"] = value
    path.write_text(json.dumps(request), encoding="utf-8")


def _job_documents(fake: _FakeRunner) -> list[dict]:
    return [
        json.loads(fake.upload(job, "job.json").read_text()) for job in fake.launched
    ]


def test_the_vocabulary_is_the_openroad_profile():
    assert par_job.PAR_IMAGE_PROFILES == ("heavy",)


def test_every_job_names_the_openroad_profile_by_default(fake):
    report = _run(fake)

    assert report["status"] == "ok"
    assert fake.launched and all(
        job["image_profile"] == "heavy" for job in _job_documents(fake)
    )
    fleet = report["environment"]["remote"]["fleet"]
    assert {block["image_profile"] for block in fleet} == {"heavy"}
    # The launcher reads the profile from job.json: no --image-profile flag.
    launches = [call for call in fake.calls if "launch" in call]
    assert launches and all("--image-profile" not in call for call in launches)


def test_an_explicit_openroad_profile_is_honored(fake):
    _set_image_profile(fake, "heavy")

    report = _run(fake)

    assert report["status"] == "ok"
    assert all(job["image_profile"] == "heavy" for job in _job_documents(fake))


@pytest.mark.parametrize(
    "value", ["sim", "simlong", "stage", "heavylong", "heavy ", "HEAVY", None, 1, []]
)
def test_any_other_profile_is_refused_before_any_aws_call(fake, value):
    _set_image_profile(fake, value)

    with pytest.raises(PlaceAndRouteError, match="request.batch.image_profile") as ei:
        _run(fake)

    assert ei.value.code == PROFILE_CODE
    assert "must be one of heavy" in str(ei.value)
    assert "no local fallback" in str(ei.value)
    assert fake.calls == [] and fake.launched == []


def test_job_json_validates_against_the_published_schema(fake):
    _run(fake)

    schema = (
        Path(__file__).resolve().parents[1] / "docs/schemas/batch-job-spec.schema.json"
    )
    documents = _job_documents(fake)
    assert documents
    for document in documents:
        jsonschema.validate(document, json.loads(schema.read_text()))


def test_the_single_job_names_the_openroad_profile(fake):
    request_path = _single(fake)

    report = run_place_and_route(request_path, backend="batch")

    (document,) = _job_documents(fake)
    assert document["image_profile"] == "heavy"
    assert report["environment"]["remote"]["image_profile"] == "heavy"


def test_a_sim_profile_is_refused_before_upload_on_the_single_run(fake):
    request_path = _single(fake)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["batch"]["image_profile"] = "simlong"
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")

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
