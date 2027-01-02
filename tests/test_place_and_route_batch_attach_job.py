"""Tests for `klt place-and-route --attach JOB_ID --request-sha256 DIGEST`
(issue #12597, `src/klayout_tools/place_and_route_batch_attach_job.py`).

Two directories and `test_place_and_route_batch`'s fake fleet: the job is
submitted through the CLI from the fixture's checkout, and collected through
the CLI from a second directory that holds a copy of the request and nothing
else -- no `.klt/`, no manifest. The only state the two share is the fleet,
plus the job id and the digest the submit printed.
"""

# ruff: noqa: F401, F811  (fixtures are imported from the sibling test modules)

from __future__ import annotations

import json
import shutil
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route_batch_async as par_async
from klayout_tools import place_and_route_batch_attach_job as by_id
from klayout_tools import sim_batch
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError
from test_place_and_route_batch import _FakeRunner, _status, fake
from test_place_and_route_batch_async import (
    UNSUPPORTED,
    _edit_request,
    _error,
    _reads_of_the_job,
    _stage_root,
)
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

MISMATCH = par_async.MANIFEST_MISMATCH_CODE
MISSING = "An error occurred (404) when calling the HeadObject operation: Not Found"
HEAVYLONG = {"image_profile": "heavylong", "job_timeout_s": 28800}
OTHER_DIGEST = "0" * 64
BY_ID = ("--attach", "klt-par-1", "--request-sha256", OTHER_DIGEST)


@pytest.fixture
def jobs(fake, tmp_path) -> _FakeRunner:
    """The fake fleet, also answering reads of a job's own record -- its
    `job.json` and uploaded `inputs/request.json` -- with what the submit
    uploaded, and a fleet config that offers `heavylong`."""
    scripted = fake._download

    def download(source: str, destination: str) -> object:
        for key, kept in (
            ("/job.json", "job.json"),
            ("/inputs/request.json", "request.json"),
        ):
            if source.endswith(key):
                path = fake.upload(source.removesuffix(key).rsplit("/", 1)[-1], kept)
                if not path.is_file():
                    return fake_completed(returncode=1, stderr=MISSING)
                return fake_completed(stdout=path.read_text(encoding="utf-8"))
        return scripted(source, destination)

    fake._download = download  # type: ignore[method-assign]
    (tmp_path / "batch-fleet.env").write_text("BATCH_HEAVYLONG_MAX_JOB_SECONDS=28800\n")
    return fake


def _cli(request_path: str, *args: str, fmt: str = "json") -> int:
    return main(["place-and-route", request_path, *args, "--format", fmt])


def _submit(jobs: _FakeRunner, capsys, **batch: Any) -> dict[str, Any]:
    """Submit the fixture's single-corner request through the CLI."""
    request_path = _single(jobs)
    _edit_request(request_path, batch={"poll_interval_s": 0, **batch})
    assert _cli(request_path, "--backend", "batch", "--submit-only") == 0
    return json.loads(capsys.readouterr().out)


def _second_checkout(jobs: _FakeRunner, tmp_path: Path) -> str:
    """Another directory holding the request file alone."""
    other = tmp_path / "collector"
    other.mkdir()
    shutil.copyfile(jobs.request_path, other / "request.json")
    return str(other / "request.json")


def _collect(request_path: str, submitted: dict[str, Any], *extra: str) -> int:
    return _cli(
        request_path,
        "--backend",
        "batch",
        "--attach",
        submitted["job_id"],
        "--request-sha256",
        submitted["request_sha256"],
        *extra,
    )


def _refused_before_polling(jobs: _FakeRunner, collector: str) -> None:
    assert _reads_of_the_job(jobs) == []
    assert not (_stage_root(collector) / "gcd_floorplan.odb").exists()
    assert len(jobs.launched) == 1


# --------------------------------------------------------------------------- #
# Collecting from a second checkout
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("batch", "profile"), [({}, "heavy"), (HEAVYLONG, "heavylong")]
)
def test_a_second_checkout_collects_with_the_job_id_and_digest(
    jobs, tmp_path, capsys, batch, profile
):
    submitted = _submit(jobs, capsys, **batch)
    collector = _second_checkout(jobs, tmp_path)

    # The status read is available there too, and writes nothing.
    assert _cli(collector, "--job-status", submitted["job_id"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "done"
    assert not (tmp_path / "collector" / ".klt").exists()

    assert _collect(collector, submitted) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["status"] == "ok"
    assert report["environment"]["backend"] == "batch"
    assert report["environment"]["remote"]["job_id"] == submitted["job_id"]
    assert report["environment"]["remote"]["image_profile"] == profile
    # Installed under the collecting checkout, which still has no manifest.
    stage_root = _stage_root(collector)
    assert (stage_root / "gcd_floorplan.odb").read_text() == f"odb for {CORNERS[0]}"
    assert report["odb_path"] == str(stage_root / "gcd_floorplan.odb")
    assert not (stage_root / par_async.MANIFEST_NAME).exists()
    assert not (_stage_root(jobs.request_path) / "gcd_floorplan.odb").exists()
    # Only the submit launched anything.
    assert jobs.launched == [submitted["job_id"]]


def test_the_jobs_own_record_supplies_the_profile_and_the_timeout(
    jobs, tmp_path, capsys, monkeypatch
):
    """The digest leaves `batch` out, so a collecting request may omit the
    profile and the timeout: both come from the job's `job.json`."""
    submitted = _submit(jobs, capsys, **HEAVYLONG)
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, batch={"poll_interval_s": 0})
    # Still running one second before the submitted eight-hour timeout.
    clock = iter([0, 28799, 28800])
    poll = partial(sim_batch.poll_status, monotonic=clock.__next__)
    monkeypatch.setattr(sim_batch, "poll_status", poll)
    jobs.fail_once["/status.json"] = fake_completed(stdout=_status("running"))

    assert _collect(collector, submitted) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["status"] == "ok"
    assert report["environment"]["remote"]["image_profile"] == "heavylong"


def test_threads_and_poll_settings_may_differ_from_the_submit(jobs, tmp_path, capsys):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, batch={"poll_interval_s": 0.001, "poll_timeout_s": 60})

    assert _collect(collector, submitted, "--threads", "2", "--pdk", "sky130A") == 0

    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_a_failed_job_is_the_blocking_runs_error(jobs, tmp_path, capsys):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.status[CORNERS[0]] = _status("failed", exit_code="1", detail="boom")

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == "batch_job_failed"
    assert submitted["job_id"] in error["message"]
    assert jobs.launched == [submitted["job_id"]]


def test_the_deck_is_checked_against_the_one_this_host_resolves(jobs, tmp_path, capsys):
    """No manifest, so no saved deck hash: the runner's deck is compared
    with this host's, as a blocking run compares it."""
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.deck_hash[CORNERS[0]] = "sha256:not-this-hosts-deck"

    assert _collect(collector, submitted) == 1

    assert _error(capsys)["code"] == "batch_deck_mismatch"
    assert not (_stage_root(collector) / "gcd_floorplan.odb").exists()


# --------------------------------------------------------------------------- #
# The request, the digest and the job must belong together
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("change", ["request", "digest"])
def test_a_request_that_does_not_hash_to_the_digest_is_refused_unread(
    jobs, tmp_path, capsys, change
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    if change == "request":
        _edit_request(collector, seed=7)
    else:
        submitted = {**submitted, "request_sha256": OTHER_DIGEST}
    calls = len(jobs.calls)

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert submitted["job_id"] in error["message"]
    assert len(jobs.calls) == calls  # refused before the fleet is read
    _refused_before_polling(jobs, collector)


def test_a_profile_other_than_the_submitted_one_is_refused(jobs, tmp_path, capsys):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, batch={"poll_interval_s": 0, **HEAVYLONG})

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert "image_profile 'heavy'" in error["message"]
    _refused_before_polling(jobs, collector)


def test_another_submits_job_is_refused_although_the_digest_matches(
    jobs, tmp_path, capsys
):
    """The digest ties the request to *a* submit. Only the job's uploaded
    request says the id is that submit's job."""
    first = _submit(jobs, capsys)
    request = json.loads(Path(jobs.request_path).read_text(encoding="utf-8"))
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, seed=7)
    # The digest a submit of the edited request prints, beside the first job's id.
    unit = {k: v for k, v in request.items() if k != "backend"} | {"seed": 7}
    paired = {**first, "request_sha256": par_async.request_digest(unit)}

    assert _collect(collector, paired) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert "differs in `seed`" in error["message"]
    _refused_before_polling(jobs, collector)


def _rewrite(jobs: _FakeRunner, job_id: str, name: str, **fields: Any) -> None:
    path = jobs.upload(job_id, name)
    document = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(document | fields), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "content", "why"),
    [
        ("job.json", {"tool": "ngspice"}, "names tool 'ngspice'"),
        ("job.json", {"image_profile": "sim"}, "image_profile 'sim'"),
        ("job.json", {"timeout_seconds": 0}, "timeout_seconds 0"),
        ("job.json", "[]", "names tool None"),
        ("job.json", "{not json", "job.json is not JSON"),
        ("request.json", "[]", "inputs/request.json is not a JSON object"),
        ("request.json", None, "has no uploaded inputs/request.json"),
    ],
)
def test_a_job_that_is_not_a_place_and_route_submit_is_refused(
    jobs, tmp_path, capsys, name, content, why
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    if isinstance(content, dict):
        _rewrite(jobs, submitted["job_id"], name, **content)
    elif content is None:
        jobs.upload(submitted["job_id"], name).unlink()
    else:
        jobs.upload(submitted["job_id"], name).write_text(content, encoding="utf-8")

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert why in error["message"]
    _refused_before_polling(jobs, collector)


def test_a_job_submitted_before_profile_selection_ran_on_heavy(jobs, tmp_path, capsys):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    path = jobs.upload(submitted["job_id"], "job.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["image_profile"]
    path.write_text(json.dumps(document), encoding="utf-8")

    assert _collect(collector, submitted) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["environment"]["remote"]["image_profile"] == "heavy"


def test_an_id_the_bucket_does_not_hold_is_refused_without_polling(
    jobs, tmp_path, capsys
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.fail_once["head-object"] = fake_completed(returncode=254, stderr=MISSING)

    assert _collect(collector, {**submitted, "job_id": "klt-par-000000000000"}) == 1

    error = _error(capsys)
    assert error["code"] == "batch_unknown_job"
    assert "klt-par-000000000000" in error["message"]
    _refused_before_polling(jobs, collector)


@pytest.mark.parametrize("needle", ["head-object", "/job.json - "])
def test_a_failed_read_of_the_jobs_record_is_not_a_mismatch(
    jobs, tmp_path, capsys, needle
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.fail_once[needle] = fake_completed(
        returncode=254, stderr="An error occurred (AccessDenied): no"
    )

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] != MISMATCH
    assert submitted["job_id"] in error["message"]
    assert "no local fallback" in error["message"]
    _refused_before_polling(jobs, collector)


def test_an_unresolvable_fleet_is_an_error_before_any_read(
    jobs, tmp_path, capsys, monkeypatch
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    monkeypatch.delenv(sim_batch.BUCKET_ENV)
    calls = len(jobs.calls)

    assert _collect(collector, submitted) == 1

    assert "requires a job bucket" in _error(capsys)["message"]
    assert len(jobs.calls) == calls


def test_macro_file_paths_are_not_part_of_the_uploaded_comparison():
    """The upload rewrites macro files to archive members; everything else
    a macro names, and every other flow field, must still agree."""
    given = {
        "seed": 1,
        "threads": 2,
        "macros": [{"name": "ram", "lef": "/abs/ram.lef", "lib": {"tt": "a.lib"}}, 3],
    }
    uploaded = {
        "seed": 1,
        "batch": {"poll_interval_s": 0},
        "macros": [{"name": "ram", "lef": "ram.lef", "gds": "ram.gds"}, 3],
    }

    assert by_id._flow_identity(given) == by_id._flow_identity(uploaded)
    renamed = {**uploaded, "macros": [{"name": "rom", "lef": "ram.lef"}, 3]}
    assert by_id._flow_identity(given) != by_id._flow_identity(renamed)


# --------------------------------------------------------------------------- #
# Malformed input and conflicting modes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("job_id", "digest", "code"),
    [
        ("../other-job", None, "batch_job_id_invalid"),
        (".klt/place-and-route/par-submit.json", None, "batch_job_id_invalid"),
        ("klt-par-1\n", None, "batch_job_id_invalid"),
        (None, "abc123", par_async.MANIFEST_INVALID_CODE),
        (None, "A" * 64, par_async.MANIFEST_INVALID_CODE),
        (None, "", par_async.MANIFEST_INVALID_CODE),
    ],
)
def test_a_malformed_job_id_or_digest_is_refused_unread(
    jobs, tmp_path, capsys, job_id, digest, code
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    if job_id is not None:
        submitted = {**submitted, "job_id": job_id}
    if digest is not None:
        submitted = {**submitted, "request_sha256": digest}
    calls = len(jobs.calls)

    assert _collect(collector, submitted) == 1

    assert _error(capsys)["code"] == code
    assert len(jobs.calls) == calls
    _refused_before_polling(jobs, collector)


def test_a_job_id_without_the_digest_is_read_as_a_manifest_path(jobs, tmp_path, capsys):
    """`--attach` alone still takes a manifest: an id is not guessed at."""
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    calls = len(jobs.calls)

    code = _cli(collector, "--backend", "batch", "--attach", submitted["job_id"])

    error = _error(capsys)
    assert (code, error["code"]) == (1, par_async.MANIFEST_INVALID_CODE)
    assert "pass the id with --request-sha256" in error["message"]
    assert len(jobs.calls) == calls
    _refused_before_polling(jobs, collector)


@pytest.mark.parametrize(
    "flags",
    [
        ("--request-sha256", OTHER_DIGEST),
        ("--submit-only", "--request-sha256", OTHER_DIGEST),
        ("--job-status", "klt-par-1", "--request-sha256", OTHER_DIGEST),
        ("--submit-only", *BY_ID),
        (*BY_ID, "--resume"),
        (*BY_ID, "--check", "report.json"),
        (*BY_ID, "--wait-for-capacity", "5"),
        (*BY_ID, "--backend", "local"),
    ],
)
def test_conflicting_modes_are_refused_before_anything_runs(jobs, capsys, flags):
    request_path = _single(jobs)
    if "--backend" not in flags:
        flags = ("--backend", "batch", *flags)

    assert _cli(request_path, *flags) == 1

    assert _error(capsys)["code"] == UNSUPPORTED
    assert jobs.calls == [] and jobs.launched == []


def test_the_digest_is_refused_with_eco(jobs, capsys):
    request_path = _single(jobs)

    code = _cli(request_path, "--eco", "eco.json", "--request-sha256", OTHER_DIGEST)

    assert code == 1
    assert "--request-sha256" in _error(capsys)["message"]
    assert jobs.calls == []


def test_the_library_refuses_a_digest_without_a_job_to_collect(jobs):
    request_path = _single(jobs)

    with pytest.raises(PlaceAndRouteError, match="--attach JOB_ID") as excinfo:
        par_async.run_place_and_route_async(
            request_path,
            backend="batch",
            submit_only=True,
            request_sha256=OTHER_DIGEST,
        )

    assert excinfo.value.code == UNSUPPORTED
    assert jobs.calls == []


# --------------------------------------------------------------------------- #
# What the submit prints
# --------------------------------------------------------------------------- #


def test_the_text_submit_prints_what_a_second_checkout_needs(jobs, capsys):
    request_path = _single(jobs)

    assert _cli(request_path, "--backend", "batch", "--submit-only", fmt="text") == 0

    out = capsys.readouterr().out
    manifest = json.loads(
        (_stage_root(request_path) / par_async.MANIFEST_NAME).read_text()
    )
    digest = manifest["request_sha256"]
    assert f"request_sha256: {digest}" in out
    assert f"--attach {jobs.launched[0]} --request-sha256 {digest}" in out
