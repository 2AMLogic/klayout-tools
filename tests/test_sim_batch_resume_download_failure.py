"""``--resume`` does not pay for a finished shard twice when downloading its
outputs fails (issue #11010).

The harvest collects a terminal shard through the attach machinery. A download
that was throttled, denied, timed out or could not be spawned fails with no
code, and the harvest held a shard's units back only for a failed lookup. So
once a sibling shard was collected, dispatch split the outstanding units anew,
found no recorded job for them and launched again, and the sweep completed on
the replacement jobs. Every test here goes through ``run_sim`` against the fake
S3 transport: nothing calls the cloud.
"""

from __future__ import annotations

import json
import shlex
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import FAKE_BUCKET, _launches, uploaded_request_of
from test_sim_batch_job_probe import _launched_run, _shards

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_THROTTLED = (
    "An error occurred (SlowDown) when calling the GetObject operation "
    "(reached max retries: 4): Please reduce your request rate."
)
_DENIED = (
    "An error occurred (AccessDenied) when calling the GetObject operation: "
    "Access Denied"
)


def _no_report(job_id: str) -> str:
    """How the AWS CLI reports a recursive download whose only failure is a
    missing ``report.json``: the one shape that proves the outputs are gone."""
    return (
        f"download failed: s3://{FAKE_BUCKET}/jobs/{job_id}/outputs/report.json "
        "to - An error occurred (404) when calling the HeadObject operation: "
        "Not Found"
    )


def _diagnostics(report):
    return [d for c in report["corners"] for d in c["diagnostics"]]


@pytest.mark.parametrize(
    "failure",
    [
        lambda: fake_completed(returncode=255, stderr=_THROTTLED),
        lambda: fake_completed(returncode=255, stderr=_DENIED),
        lambda: subprocess.TimeoutExpired(cmd="aws", timeout=60.0),
        lambda: OSError("aws: could not be spawned"),
    ],
    ids=["throttled", "denied", "timed-out", "unspawnable"],
)
def test_resume_launches_nothing_when_a_finished_shards_download_fails(
    tmp_path, monkeypatch, capsys, failure
):
    """The issue's second row: shard 0 downloads, shard 1's download fails once.
    Shard 0's units are reported, shard 1's are held under its recorded job,
    and a later ``--resume`` collects them."""
    runner, run, path = _launched_run(tmp_path, monkeypatch, hosts=2, units=4)
    before = _shards(path)
    job_id = before[1]["job_id"]
    runner.queue(f"{job_id}/outputs/", failure())

    report = run(resume=True)

    notice = capsys.readouterr().err
    assert f"--resume could not re-attach to shard job {job_id}" in notice
    assert "its units stay outstanding" not in notice
    assert len(_launches(runner)) == 2
    assert [c["status"] for c in report["corners"]] == [
        "pass",
        "pass",
        "error",
        "error",
    ]
    for corner in report["corners"][2:]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert job_id in diagnostic["message"]
    assert report["environment"]["remote"]["resumable"] is True
    assert report["environment"]["resume"]["resumed_corners"] == 2
    assert report["environment"]["remote"]["fleet"][1] is None
    after = _shards(path)
    assert after[0]["state"] == "collected" and after[1] == before[1]

    report = run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(_launches(runner)) == 2


def test_resume_launches_nothing_when_every_download_fails(tmp_path, monkeypatch):
    """The issue's third row: with no sibling collected the units were never
    re-split, so nothing was launched before either. Held, they still are not,
    and both job ids stay in the map for a later ``--resume``."""
    runner, run, path = _launched_run(tmp_path, monkeypatch, hosts=2, units=4)
    before = _shards(path)
    jobs = [entry["job_id"] for entry in before]
    for job_id in jobs:
        runner.queue(
            f"{job_id}/outputs/", fake_completed(returncode=255, stderr=_THROTTLED)
        )

    report = run(resume=True)

    assert len(_launches(runner)) == 2
    assert [d["code"] for d in _diagnostics(report)] == ["lost_shard"] * 4
    for job_id in jobs:
        assert job_id in " ".join(d["message"] for d in _diagnostics(report))
    assert _shards(path) == before

    report = run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(_launches(runner)) == 2


def test_download_failure_recovery_command_attaches_a_multi_host_run(
    tmp_path, monkeypatch
):
    """``--attach`` refuses a bare job id when the request declares two hosts,
    so the held units' diagnostic names the retained shard map. Running the
    emitted target collects both shards without a launch."""
    runner, run, path = _launched_run(tmp_path, monkeypatch, hosts=2, units=4)
    request = tmp_path / "request.json"
    document = json.loads(request.read_text())
    document["remote"] = {"hosts": 2}
    request.write_text(json.dumps(document))
    job_id = _shards(path)[1]["job_id"]
    runner.queue(
        f"{job_id}/outputs/", fake_completed(returncode=255, stderr=_THROTTLED)
    )

    held = run(resume=True, hosts=None)["corners"][2]

    (diagnostic,) = held["diagnostics"]
    assert job_id in diagnostic["message"]
    command = shlex.split(diagnostic["message"].split("`")[-2])
    assert command[-2:] == ["--attach", str(path)]

    report = run(attach_job_id=command[-1], hosts=None)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(_launches(runner)) == 2


def _record_uploads(monkeypatch) -> list[list[str]]:
    """The corner ids each job uploaded from here on was asked to run."""
    uploaded: list[list[str]] = []
    inner = sb._run_subprocess

    def transport(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            points = captured[0]["_explicit_points"]
            uploaded.append([p.corner_id for p in sim._corner_points_from_wire(points)])
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    return uploaded


@pytest.mark.parametrize("unusable", ["outputs-missing", "report-invalid"])
def test_resume_replaces_a_shard_whose_outputs_are_unusable_exactly_once(
    tmp_path, monkeypatch, unusable
):
    """A confirmed-absent or unreadable report lets the dispatch replace the
    shard: one new job carries both of its units, although the collected
    sibling has freed a second host."""
    runner, run, path = _launched_run(tmp_path, monkeypatch, hosts=2, units=4)
    job_id = _shards(path)[1]["job_id"]
    if unusable == "outputs-missing":
        runner.queue(
            f"{job_id}/outputs/",
            fake_completed(returncode=1, stderr=_no_report(job_id)),
        )
    else:
        runner.outputs_by_job[job_id]["report.json"] = "not json"
    uploaded = _record_uploads(monkeypatch)

    report = run(resume=True)

    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert len(_launches(runner)) == 3
    assert uploaded == [[c["corner_id"] for c in report["corners"][2:]]]
    assert not path.exists()
