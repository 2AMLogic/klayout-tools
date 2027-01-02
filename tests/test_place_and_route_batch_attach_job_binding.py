"""Which job `klt place-and-route --attach JOB_ID --request-sha256 DIGEST` may
collect, and through which fleet config (issue #12597): a job is bound to the
digest its own submit recorded, and everything after the first read goes where
that read went.

Same two directories and fake fleet as `test_place_and_route_batch_attach_job`.
"""

# ruff: noqa: F401, F811  (fixtures are imported from the sibling test modules)

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _provenance, sim_batch
from klayout_tools.sim_batch_image import read_batch_runner_pointer
from klayout_tools.sim_batch_job_timeout import caller_poll_timeout_s
from test_macros import _write_macro_lef
from test_place_and_route_batch import CLIENT_VERSION, fake
from test_place_and_route_batch_async import (
    _edit_request,
    _error,
    _reads_of_the_job,
    _stage_root,
)
from test_place_and_route_batch_attach_job import (
    MISMATCH,
    _cli,
    _collect,
    _second_checkout,
    _submit,
    jobs,
)
from test_place_and_route_batch_single import _single

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

IDENTITY = "submit_identity.json"


def _with_macro(jobs, lef: str, **fields: Any) -> None:
    """Give the submitting checkout's request one macro, `lef` as spelled."""
    root = Path(jobs.request_path).parent
    for name, size in (("small", "5.0 BY 5.0"), ("large", "8.0 BY 8.0")):
        _write_macro_lef(root / f"{name}.lef", "blk", size=f"SIZE {size} ;")
    macro = {"instance": "u_blk", "lef": lef, "x_um": 1, "y_um": 1, **fields}
    _edit_request(jobs.request_path, macros=[macro])


def _nothing_collected(jobs, collector: str) -> None:
    assert _reads_of_the_job(jobs) == []
    assert not (_stage_root(collector) / "gcd_floorplan.odb").exists()


# --------------------------------------------------------------------------- #
# The job id and the digest must come from one submit
# --------------------------------------------------------------------------- #


def test_a_job_that_differs_only_in_a_macro_file_is_refused(jobs, tmp_path, capsys):
    """The upload rewrites macro paths, so the uploaded request cannot tell
    these two submits apart reliably. The recorded digests can."""
    _with_macro(jobs, "small.lef")
    small = _submit(jobs, capsys)
    _with_macro(jobs, "large.lef")
    large = _submit(jobs, capsys)
    assert small["request_sha256"] != large["request_sha256"]
    collector = _second_checkout(jobs, tmp_path)  # holds the `large.lef` request

    assert _collect(collector, {**large, "job_id": small["job_id"]}) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert small["request_sha256"][:12] in error["message"]
    _nothing_collected(jobs, collector)

    assert _collect(collector, large) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["environment"]["remote"]["job_id"] == large["job_id"]


def test_the_job_records_the_digest_its_submit_printed(jobs, capsys):
    _with_macro(jobs, "./small.lef")

    submitted = _submit(jobs, capsys)

    recorded = jobs.upload(submitted["job_id"], IDENTITY).read_text(encoding="utf-8")
    assert json.loads(recorded) == {"request_sha256": submitted["request_sha256"]}


@pytest.mark.parametrize("lef", [None, "small.lef"])
def test_a_job_without_a_recorded_digest_is_matched_on_its_request(
    jobs, tmp_path, capsys, lef
):
    """A job an earlier klt submitted: nothing in its request was rewritten."""
    if lef is not None:
        _with_macro(jobs, lef)
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.upload(submitted["job_id"], IDENTITY).unlink()

    assert _collect(collector, submitted) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_a_rewritten_macro_path_without_a_recorded_digest_is_undecided(
    jobs, tmp_path, capsys
):
    """`./small.lef` is uploaded as `small.lef`: this is the right job, but
    its record looks the same as another macro's submit would."""
    _with_macro(jobs, "./small.lef")
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.upload(submitted["job_id"], IDENTITY).unlink()

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert "cannot tell" in error["message"]
    assert "par-submit.json" in error["message"]
    _nothing_collected(jobs, collector)


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ({"seed": 7}, "differs in `seed`"),
        ("[]", "inputs/request.json is not a JSON object"),
        (None, "has no uploaded inputs/request.json"),
    ],
)
def test_another_request_without_a_recorded_digest_is_refused(
    jobs, tmp_path, capsys, content, why
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    jobs.upload(submitted["job_id"], IDENTITY).unlink()
    uploaded = jobs.upload(submitted["job_id"], "request.json")
    if isinstance(content, dict):
        request = json.loads(uploaded.read_text(encoding="utf-8"))
        uploaded.write_text(json.dumps(request | content), encoding="utf-8")
    elif content is None:
        uploaded.unlink()
    else:
        uploaded.write_text(content, encoding="utf-8")

    assert _collect(collector, submitted) == 1

    error = _error(capsys)
    assert error["code"] == MISMATCH
    assert why in error["message"]
    _nothing_collected(jobs, collector)


# --------------------------------------------------------------------------- #
# One fleet config for the whole collection
# --------------------------------------------------------------------------- #


def test_the_job_is_collected_from_where_its_record_was_read(jobs, tmp_path, capsys):
    """The fleet config changes right after the job's record was first read."""
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    recorded = jobs._download

    def download(source: str, destination: str) -> object:
        answer = recorded(source, destination)
        if source.endswith("/job.json"):
            (tmp_path / "batch-fleet.env").write_text("BATCH_JOBS_PREFIX=other\n")
        return answer

    jobs._download = download

    assert _collect(collector, submitted) == 0

    reads = _reads_of_the_job(jobs)
    assert len(reads) == 2  # one status, one outputs
    assert all(read.startswith(submitted["job_uri"] + "/") for read in reads)


def test_an_image_published_since_the_submit_does_not_stop_collection(
    jobs, tmp_path, capsys, monkeypatch
):
    """The runner-version gate is about a job yet to be launched."""
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    major, minor = CLIENT_VERSION.split(".")[:2]
    image = {
        "schema": "eda-batch-image/1",
        "region": "us-east-1",
        "ami_id": "ami-0123456789abcdef0",
        "tools": {"klt_build": f"{major}.{int(minor) + 1}.0"},
        "pdk": {"variants": "sky130A"},
    }

    def call(argv: list[str], timeout_s: float) -> object:
        if "get-object" in argv:
            Path(argv[-1]).write_text(json.dumps(image), encoding="utf-8")
            return fake_completed()
        return jobs(argv, timeout_s)

    reader = sim_batch.sim_batch_image
    monkeypatch.setattr(reader, "read_batch_runner_pointer", read_batch_runner_pointer)
    monkeypatch.setattr(sim_batch, "_run_subprocess", call)
    # The gate is live here: another submit is refused.
    assert _cli(jobs.request_path, "--backend", "batch", "--submit-only") == 1
    assert _error(capsys)["code"] == "batch_runner_version_mismatch"

    assert _collect(collector, submitted) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "ok"


@pytest.mark.parametrize(
    ("batch", "job_timeout_s", "poll_timeout_s"),
    [
        ({}, 7200.0, None),
        ({"job_timeout_s": 600}, 600.0, None),
        ({"poll_timeout_s": 60}, 7200.0, 60.0),
    ],
)
def test_the_poll_budget_is_the_requests_else_the_jobs(
    jobs, tmp_path, capsys, monkeypatch, batch, job_timeout_s, poll_timeout_s
):
    submitted = _submit(jobs, capsys, job_timeout_s=7200)
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, batch={"poll_interval_s": 0, **batch})
    polled = []
    poll = sim_batch.poll_status

    def record(config, *args, **kwargs):
        polled.append(config)
        return poll(config, *args, **kwargs)

    monkeypatch.setattr(sim_batch, "poll_status", record)

    assert _collect(collector, submitted) == 0

    assert polled[0].job_timeout_s == job_timeout_s
    budget = poll_timeout_s or caller_poll_timeout_s(job_timeout_s)
    assert polled[0].poll_timeout_s == budget


# --------------------------------------------------------------------------- #
# The collecting request
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("batch", ["invalid", ["heavy"], 3])
def test_a_malformed_batch_block_is_an_error_before_the_fleet_is_read(
    jobs, tmp_path, capsys, batch
):
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)
    _edit_request(collector, batch=batch)
    calls = len(jobs.calls)
    run = (collector, "--backend", "batch")

    assert _collect(collector, submitted) == 1
    assert "request.batch must be a JSON object" in _error(capsys)["message"]
    # The manifest form, a submit and a blocking run read the same block.
    shutil.copyfile(jobs.request_path, tmp_path / "original.json")
    netlist = json.loads(Path(collector).read_text(encoding="utf-8"))["netlist"]
    shutil.copyfile(tmp_path / netlist, Path(collector).parent / netlist)
    for flags in (
        ("--attach", submitted["manifest_path"]),
        ("--submit-only",),
        ("--submit-only", "--wait-for-capacity", "5"),
        (),
    ):
        assert _cli(*run, *flags) == 1
        assert "request.batch must be a JSON object" in _error(capsys)["message"]
    assert len(jobs.calls) == calls


def test_absolute_paths_are_rebased_or_kept_as_the_guide_says(jobs, tmp_path, capsys):
    """An absolute `netlist` is hashed relative to the request's directory, so
    a byte-for-byte copy elsewhere is another request; the request-relative
    spelling is the submitted one. The file itself is not read."""
    request_path = _single(jobs)
    netlist = json.loads(Path(request_path).read_text(encoding="utf-8"))["netlist"]
    _edit_request(request_path, netlist=str(tmp_path / netlist))
    submitted = _submit(jobs, capsys)
    collector = _second_checkout(jobs, tmp_path)

    assert _collect(collector, submitted) == 1
    assert _error(capsys)["code"] == MISMATCH
    _nothing_collected(jobs, collector)

    _edit_request(collector, netlist=netlist)
    assert _collect(collector, submitted) == 0
    assert not (Path(collector).parent / netlist).exists()
