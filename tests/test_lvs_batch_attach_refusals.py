"""What ``klt lvs --backend batch --attach JOB_ID`` refuses, and the jobs it
reports rather than collects (issue #11486): a job that is not the one the
request was submitted from, an unknown or malformed id, a failed job, one
that never started, one still running, and the flag combinations the
submit-and-collect-later forms cannot represent. Shares the executing
``repo`` / ``fake`` fixtures and the ``_AttachableRunner`` of
``tests/test_lvs_batch_attach.py``.
"""

from __future__ import annotations

import io
import json
import tarfile

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch
from test_lvs_batch import _batch, _doc, _run
from test_lvs_batch import repo as repo
from test_lvs_batch_attach import (
    _attach,
    _launches,
    _reads,
    _submit,
)
from test_lvs_batch_attach import fake as fake

ATTACH_MISMATCH = "attach_request_mismatch"
NOT_FOUND = "An error occurred (404) when calling the HeadObject operation: Not Found"
DENIED = (
    "An error occurred (AccessDenied) when calling the HeadObject operation: "
    "Access Denied"
)


def _repack(fake, member: str, body: bytes | None) -> None:
    """Rewrite one regular ``member`` of the uploaded ``tree.tar.gz``, or
    drop it (``body`` ``None``)."""
    path = fake.uploads["tree.tar.gz"]
    with tarfile.open(path, "r:gz") as archive:
        members = [
            (m, archive.extractfile(m).read() if m.isreg() else None)
            for m in archive.getmembers()
        ]
    with tarfile.open(path, "w:gz") as archive:
        for info, data in members:
            if info.name == member:
                if body is None:
                    continue
                info.size = len(body)
                data = body
            archive.addfile(info, io.BytesIO(data) if data is not None else None)


# --------------------------------------------------------------------------- #
# A job that is not this request's: refused by id, before anything is polled
# --------------------------------------------------------------------------- #


def test_attach_refuses_a_job_submitted_from_another_request(
    repo, fake, capsys
) -> None:
    _, payload = _run(capsys, _submit(repo))
    since = len(fake.calls)

    rc, error = _run(capsys, _attach(repo, payload["job_id"], stream="pads-swap-y"))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert error["error"]["job_id"] == payload["job_id"]
    assert (
        "layout.file: 'layout/pads.gds' submitted, 'layout/pads-swap-y.gds' given"
        in error["error"]["message"]
    )
    assert _reads(fake, "/status.json", since) == []
    assert len(_launches(fake)) == 1


@pytest.mark.parametrize("flag", ["--omit-mismatches", "--omit-net-correspondence"])
def test_attach_refuses_a_job_whose_flag_differ(repo, fake, capsys, flag) -> None:
    """The compaction flag travels in the request: attaching without it
    is another request, and the message names the field."""
    _, payload = _run(capsys, _submit(repo, flag))

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    key = flag[2:].replace("-", "_")
    assert f"{key}: True submitted, None given" in error["error"]["message"]


def test_attach_refuses_a_request_naming_an_input_the_job_did_not_upload(
    repo, fake, capsys
) -> None:
    """A request edited to name a file since added to the checkout: the
    upload never carried it, so the request is not the job's."""
    _, payload = _run(capsys, _submit(repo))
    body = json.loads(_doc(repo).read_text())
    body["layout"]["file"] = "layout/scratch.gds"
    doc = repo / "lvs-scratch.json"
    doc.write_text(json.dumps(body))

    rc, error = _run(
        capsys,
        [
            "lvs",
            str(doc),
            "--backend",
            "batch",
            "--attach",
            payload["job_id"],
            "--format",
            "json",
        ],
    )

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert "names an input the job did not upload" in error["error"]["message"]
    assert "layout/scratch.gds" in error["error"]["message"]


def test_attach_refuses_a_job_with_no_uploaded_tree(repo, fake, capsys) -> None:
    """A job of a verb that uploads no ``tree.tar.gz`` (``klt sim``): its
    missing object is a mismatch, not a transport failure."""
    _, payload = _run(capsys, _submit(repo))
    fake.uploads.pop("tree.tar.gz")
    fake.failures["inputs/tree.tar.gz"] = fake_completed(
        returncode=1,
        stderr="download failed: s3://b/j/x/inputs/tree.tar.gz to t " + NOT_FOUND,
    )
    since = len(fake.calls)

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert error["error"]["job_id"] == payload["job_id"]
    assert "no uploaded inputs/tree.tar.gz" in error["error"]["message"]
    assert _reads(fake, "/status.json", since) == []
    assert len(_launches(fake)) == 1


def test_attach_refuses_a_job_of_another_tool(repo, fake, capsys) -> None:
    """``job.json``'s ``tool`` is read before anything else: a job the
    ``klt lvs`` route never launched is refused by name."""
    _, payload = _run(capsys, _submit(repo))
    spec = json.loads(fake.uploads["job.json"].read_text())
    fake.uploads["job.json"].write_text(json.dumps({**spec, "tool": "openroad"}))
    since = len(fake.calls)

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert "it is a 'openroad' job" in error["error"]["message"]
    assert _reads(fake, "/status.json", since) == []
    assert not _reads(fake, "/inputs/tree.tar.gz", since)


@pytest.mark.parametrize(
    ("job_json", "why"),
    [
        ("not json", "its job.json is not JSON"),
        ("[1, 2]", "its job.json is not a JSON object"),
        ('{"tool": "klayout"}', "no usable timeout_seconds"),
        ('{"tool": "klayout", "timeout_seconds": 60}', "no usable timeout_seconds"),
    ],
)
def test_attach_refuses_a_job_json_it_cannot_read_a_timeout_from(
    repo, fake, capsys, job_json, why
) -> None:
    _, payload = _run(capsys, _submit(repo))
    fake.uploads["job.json"].write_text(job_json)

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert why in error["error"]["message"]


def test_attach_refuses_an_uploaded_request_of_another_shape(
    repo, fake, capsys
) -> None:
    """A ``klt drc`` job's ``request.json`` (a ``tree.tar.gz`` with one, but
    no ``layout.file`` / ``reference.netlist``) is not an LVS job's."""
    _, payload = _run(capsys, _submit(repo))
    _repack(
        fake,
        "request.json",
        json.dumps({"layout": "top.gds", "deck": "sky130"}).encode(),
    )

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert "is not a `klt lvs` layout.file request" in error["error"]["message"]


@pytest.mark.parametrize(
    ("damage", "why"),
    [
        (
            lambda fake: fake.uploads["tree.tar.gz"].write_bytes(b"not a tarball"),
            "input tree",
        ),
        (lambda fake: _repack(fake, "request.json", None), "cannot be read"),
        (
            lambda fake: _repack(fake, "request.json", b"[]"),
            "is not a `klt lvs` layout.file request",
        ),
    ],
)
def test_attach_refuses_a_tree_it_cannot_read(repo, fake, capsys, damage, why) -> None:
    _, payload = _run(capsys, _submit(repo))
    damage(fake)

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == ATTACH_MISMATCH
    assert why in error["error"]["message"]


def test_attach_refuses_an_unknown_id(repo, fake, capsys) -> None:
    """No ``job.json`` under the configured bucket (never submitted, wrong
    bucket, expired): ``batch_unknown_job``, naming the id; nothing else is
    read."""
    fake.failures["head-object"] = fake_completed(returncode=1, stderr=NOT_FOUND)

    rc, error = _run(capsys, _attach(repo, "klt-lvs-0123456789ab"))

    assert rc == 1
    assert error["error"]["code"] == "batch_unknown_job"
    assert "klt-lvs-0123456789ab" in error["error"]["message"]
    assert error["error"]["job_id"] == "klt-lvs-0123456789ab"
    assert len(fake.calls) == 1


def test_attach_refuses_an_invalid_id(repo, fake, capsys) -> None:
    rc, error = _run(capsys, _attach(repo, "not an id"))

    assert rc == 1
    assert error["error"]["code"] == "batch_job_id_invalid"
    assert "not an id" in error["error"]["message"]
    assert fake.calls == []


def test_attach_reports_a_transport_failure_naming_the_job(repo, fake, capsys) -> None:
    """A refused read (credentials, not a missing object) is the transport's
    own uncoded error, carrying the job id -- never a mismatch."""
    fake.failures["head-object"] = fake_completed(returncode=1, stderr=DENIED)
    rc, error = _run(capsys, _attach(repo, "klt-lvs-0123456789ab"))
    assert rc == 1
    assert "code" not in error["error"]
    assert error["error"]["job_id"] == "klt-lvs-0123456789ab"
    assert "Access Denied" in error["error"]["message"]

    _, payload = _run(capsys, _submit(repo))
    fake.failures.clear()
    fake.failures["/job.json -"] = fake_completed(returncode=1, stderr=DENIED)
    rc, error = _run(capsys, _attach(repo, payload["job_id"]))
    assert rc == 1
    assert "code" not in error["error"]
    assert error["error"]["job_id"] == payload["job_id"]


def test_attach_needs_the_fleet_configuration(repo, fake, capsys, monkeypatch) -> None:
    monkeypatch.delenv(sim_batch.BUCKET_ENV)
    rc, error = _run(capsys, _attach(repo, "klt-lvs-0123456789ab"))
    assert rc == 1
    assert "requires a job bucket" in error["error"]["message"]
    assert fake.calls == []


# --------------------------------------------------------------------------- #
# Jobs reported rather than collected
# --------------------------------------------------------------------------- #


def test_attach_waits_for_a_running_job(repo, fake, capsys, monkeypatch) -> None:
    """A job still running is waited for, as the blocking client does, and
    collected once it ends."""
    _, payload = _run(capsys, _submit(repo))
    done = fake.statuses[0]
    running = json.dumps({"state": "running"})
    fake.statuses = [running, running, done]
    real_poll = sim_batch.poll_status
    monkeypatch.setattr(
        sim_batch,
        "poll_status",
        lambda config, job_id, **kw: real_poll(
            config, job_id, **{**kw, "sleep": lambda _s: None}
        ),
    )

    rc, report = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 0
    assert report["status"] == "match"
    assert len(_reads(fake, "/status.json")) == 3


@pytest.mark.parametrize("bound", [(), ("--batch-timeout-s", "600")])
def test_attach_waits_as_long_as_the_submitting_run_would(
    repo, fake, capsys, monkeypatch, bound
) -> None:
    """The attach's poll budget is the blocking run's, taken from the job's
    own bound: a job still running one second inside it is collected, one
    still running at it is ``batch_poll_timeout``."""
    real_poll = sim_batch.poll_status
    budgets: list[float] = []
    clock = [0.0]
    elapsed_s = [0.0]

    def poll(config, job_id, **kw):
        budgets.append(config.poll_timeout_s)
        clock[0] = 0.0

        def sleep(_seconds):
            clock[0] = elapsed_s[0]

        return real_poll(
            config, job_id, **{**kw, "sleep": sleep, "monotonic": lambda: clock[0]}
        )

    monkeypatch.setattr(sim_batch, "poll_status", poll)
    assert _run(capsys, _batch(repo, *bound))[0] == 0
    _, payload = _run(capsys, _submit(repo, *bound))
    done = fake.statuses[0]
    running = json.dumps({"state": "running"})

    elapsed_s[0] = budgets[0] - 1
    fake.statuses = [running, running, done]
    rc, report = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 0
    assert report["status"] == "match"
    assert budgets[1] == budgets[0]

    elapsed_s[0] = budgets[0]
    fake.statuses = [running, running, done]
    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == "batch_poll_timeout"
    assert f"within {budgets[0]:g}s" in error["error"]["message"]


def test_attach_reports_a_failed_job_by_id(repo, fake, capsys) -> None:
    _, payload = _run(capsys, _submit(repo))
    fake.statuses = [json.dumps({"job_id": "x", "state": "failed", "exit_code": "1"})]
    fake.outputs["report.json"] = json.dumps(
        {"schema_version": 1, "error": {"command": "lvs", "message": "deck not found"}}
    )

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == "batch_job_failed"
    assert error["error"]["job_id"] == payload["job_id"]
    assert "deck not found" in error["error"]["message"]


def test_attach_reports_a_job_that_never_started(
    repo, fake, capsys, monkeypatch
) -> None:
    """Uploaded but never launched (no ``status.json`` ever): the poll's
    own never-started outcome, naming the job; nothing is launched."""
    _, payload = _run(capsys, _submit(repo))
    fake.statuses = []
    monkeypatch.setattr(sim_batch, "_BATCH_PROVISION_SLACK_S", 0.0)

    rc, error = _run(capsys, _attach(repo, payload["job_id"]))

    assert rc == 1
    assert error["error"]["code"] == "batch_poll_timeout"
    assert "never started" in error["error"]["message"]
    assert payload["job_id"] in error["error"]["message"]
    assert len(_launches(fake)) == 1


# --------------------------------------------------------------------------- #
# Flag combinations
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("extra", "refusal"),
    [
        (
            ("--attach", "klt-lvs-x"),
            "--submit-only and --attach are mutually exclusive",
        ),
        (("-o", "out.json"), "--submit-only writes no report"),
        (("--markers", "m.lyrdb"), "--submit-only writes no report"),
        (
            ("--expect-deck-hash", "sha256:" + "0" * 64),
            "no report to assert --expect-deck-hash",
        ),
    ],
)
def test_submit_only_refuses_report_side_effects(
    repo, fake, capsys, extra, refusal
) -> None:
    rc, error = _run(capsys, _submit(repo, *extra))
    assert rc == 1
    assert error["error"]["code"] == "lvs_async_unsupported"
    assert refusal in error["error"]["message"]
    assert fake.calls == []


@pytest.mark.parametrize(
    ("extra", "refusal"),
    [
        (("--wait-for-capacity", "5"), "launches nothing"),
        (
            ("--batch-timeout-s", "100"),
            "the job's bound is the one it was submitted with",
        ),
        (
            ("--batch-include", "x"),
            "the job's inputs were selected when it was submitted",
        ),
        (
            ("--batch-exclude", "x"),
            "the job's inputs were selected when it was submitted",
        ),
        (("--progress",), "the job is already submitted"),
        (("--no-progress",), "the job is already submitted"),
    ],
)
def test_attach_refuses_launch_and_upload_knobs(
    repo, fake, capsys, extra, refusal
) -> None:
    rc, error = _run(capsys, _attach(repo, "klt-lvs-x", *extra))
    assert rc == 1
    assert error["error"]["code"] == "lvs_async_unsupported"
    assert refusal in error["error"]["message"]
    assert fake.calls == []


def test_async_flags_are_batch_only_and_not_with_check(repo, fake, capsys) -> None:
    rc, error = _run(
        capsys, ["lvs", str(_doc(repo)), "--attach", "klt-lvs-x", "--format", "json"]
    )
    assert rc == 1
    assert error["error"]["message"] == "--attach requires --backend batch"
    rc, error = _run(
        capsys, ["lvs", str(_doc(repo)), "--submit-only", "--format", "json"]
    )
    assert rc == 1
    assert error["error"]["message"] == "--submit-only requires --backend batch"
    rc, error = _run(
        capsys,
        [
            "lvs",
            "--check",
            str(_doc(repo)),
            "--backend",
            "batch",
            "--submit-only",
            "--format",
            "json",
        ],
    )
    assert rc == 1
    assert "--backend batch only runs a fresh compare" in error["error"]["message"]
    assert fake.calls == []
