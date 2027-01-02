"""Which fleet ``klt sim --cancel <dir>/set-manifest.json`` takes a member to
be on when its directory records none (issue #12616).

A launch the fleet refuses for capacity withdraws the member's receipt, while
the manifest keeps its job ID. Each member resolves its own destination, and
the provisioner marks a job ``cancelled`` when it sees no instance in the
region it is given, so another member's record does not place this one.
"""

from __future__ import annotations

import json

import pytest

from helpers.cancel_map_fakes import install, row, write_map
from helpers.cancel_set_fakes import cancel, receipt, records, write_request, write_set
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from klayout_tools.cli import main
from klayout_tools.sim_set_cancel import SET_DESTINATION_CODE
from test_sim_batch import FAKE_BUCKET, _batch_request, _write_body
from test_sim_batch_async import _stderr_json

HERE, ELSEWHERE = "us-east-1", "eu-west-1"


@pytest.fixture
def runner(tmp_path, monkeypatch):
    return install(tmp_path, monkeypatch)


@pytest.fixture
def path(tmp_path, runner):
    """Member 0 ran A and has its receipt; member 1 submitted B and has none."""
    path = write_set(tmp_path, [["A"], ["B"]])
    (path.parent / "req1" / sb.BATCH_RECEIPT_FILENAME).unlink()
    return path


def _refused(runner, capsys, path, *reasons):
    before = path.read_text()
    assert main(["sim", "--cancel", str(path), "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == SET_DESTINATION_CODE
    for reason in (*reasons, "Nothing was cancelled"):
        assert reason in error["message"]
    assert runner.cancelled == []
    assert path.read_text() == before


@pytest.mark.parametrize(
    ("field", "value", "named"),
    [
        ("region", ELSEWHERE, "region"),
        ("profile", "other", "profile"),
        ("jobs_prefix", "other", "jobs_prefix"),
        ("bucket", "other-store", "bucket_sha256"),
    ],
)
def test_a_request_declaring_another_fleet_is_refused(
    tmp_path, runner, path, capsys, field, value, named
):
    write_request(tmp_path / "req1.request.json", **{field: value})

    _refused(
        runner, capsys, path, "for member 1, its request", f"different batch {named} "
    )


@pytest.mark.parametrize(
    "batch",
    [
        {"region": HERE},
        {"region": HERE, "bucket": FAKE_BUCKET, "jobs_prefix": "jobs"},
        {"region": HERE, "profile": sb.DEFAULT_BATCH_PROFILE},
        {},  # member 0 recorded the region the environment gave
        {"region": ""},  # empty: left to the environment
    ],
)
def test_a_request_that_agrees_is_cancelled(tmp_path, runner, path, capsys, batch):
    write_request(tmp_path / "req1.request.json", **batch)

    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["A", "B"]
    assert records(path) == {"A": "cancelled", "B": "cancelled"}


@pytest.mark.parametrize(
    "content", [None, "{", "[]", '{"batch": "x"}', '{"batch": {"region": 1}}']
)
def test_a_request_that_cannot_be_read_is_refused(
    tmp_path, runner, path, capsys, content
):
    request = tmp_path / "req1.request.json"
    request.unlink()
    if content is not None:
        request.write_text(content)

    _refused(runner, capsys, path, f"its request {request} cannot be read")


@pytest.mark.parametrize("other", ["declares its region", "another script", "gone"])
def test_a_record_of_a_declared_region_does_not_place_an_undeclared_one(
    tmp_path, runner, path, capsys, other
):
    """Member 0's record then says nothing of what the environment gave
    member 1 when the set ran."""
    request = tmp_path / "req0.request.json"
    if other == "declares its region":
        write_request(request, region=HERE)
    elif other == "another script":  # with a batch-fleet.env of its own
        write_request(request, provision_script_path="/elsewhere/provision.sh")
    else:
        request.unlink()

    _refused(runner, capsys, path, "member 1 has no", "declares no batch.region")


@pytest.mark.parametrize("name", [sb.BATCH_RECEIPT_FILENAME, sb.BATCH_SHARDS_FILENAME])
@pytest.mark.parametrize("region", [HERE, ELSEWHERE])
def test_a_record_of_an_earlier_run_does_not_place_the_member(
    tmp_path, runner, path, capsys, name, region
):
    """A refused launch puts back the receipt an earlier run left there."""
    stale = path.parent / "req1" / name
    if name == sb.BATCH_RECEIPT_FILENAME:
        stale.write_text(json.dumps(receipt("old", region=region)))
    else:
        write_map(tmp_path, [row(0, "old")], region=region).rename(stale)
    write_request(tmp_path / "req0.request.json", region=HERE)

    _refused(runner, capsys, path, "member 1 has no")

    write_request(tmp_path / "req1.request.json", region=HERE)
    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["A", "B"]


@pytest.mark.parametrize("second", [HERE, ELSEWHERE])
def test_a_set_refused_for_capacity_is_placed_by_its_requests(
    tmp_path, runner, monkeypatch, capsys, second
):
    """The real set and launch path: each job is listed and no receipt is left."""
    monkeypatch.chdir(tmp_path)
    _write_body(tmp_path)
    for name, region in (("a", HERE), ("b", second)):
        request = _batch_request(tmp_path)
        request["batch"]["region"] = region
        (tmp_path / f"{name}.json").write_text(json.dumps(request))
    full = fake_completed("", returncode=75, stderr="error: fleet is full")
    for _ in "ab":
        runner.queue("launch", full)

    sim_set.run_sim_set(["a.json", "b.json"], outdir="out", sleep=lambda seconds: None)

    path = tmp_path / "out" / "set-manifest.json"
    jobs = [
        job for m in json.loads(path.read_text())["requests"] for job in m["job_ids"]
    ]
    assert len(jobs) == 2
    assert not list((tmp_path / "out").rglob(sb.BATCH_RECEIPT_FILENAME))
    capsys.readouterr()

    if second == ELSEWHERE:
        _refused(runner, capsys, path, "its request b.json declares a different batch")
        return
    code, payload = cancel(path, capsys)
    assert (code, payload["status"]) == (0, "complete")
    assert runner.cancelled == jobs
