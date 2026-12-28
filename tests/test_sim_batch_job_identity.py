"""A displaced client tells its live batch jobs from every other tenant's
(issue #11675): every ``klt sim`` job is staged with its request identity as
``job.json`` metadata, and ``--list-jobs`` / ``--job-status`` read it back.

Every test uses the fake bucket; nothing here reaches ``aws`` or S3.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.batch_submit_fakes import (
    CASES,
    ClientStopped,
    FakeBucket,
    corner_case,
    install,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_job_identity as ji
from klayout_tools import sim_batch_shards as sbs
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _corner_points,
    _measurements_spec,
    _status,
    _write_body,
)
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_decks import batch_deck_request, write_request
from test_sim_job_status_requestless import _requestless_batch_env

IDENTITY = {"request_sha256", "unit_count", "shard_index", "shard_count"}


@pytest.fixture(autouse=True)
def fleet_environment(tmp_path, monkeypatch):
    _requestless_batch_env(tmp_path, monkeypatch)


@pytest.fixture
def bucket(monkeypatch):
    return install(monkeypatch, FakeBucket())


def _stop_at_last_launch(monkeypatch, bucket, launches: int) -> None:
    """Let every launch through but the last: the client is stopped once every
    job of the split is staged, before any report comes home."""
    seen = []

    def launch(config, job_id, **kwargs):
        seen.append(job_id)
        if len(seen) == launches:
            raise ClientStopped
        return fake_completed()

    monkeypatch.setattr(sb, "launch_job", launch)
    bucket.status = _status("done")


def _two_corner_requests(tmp_path: Path) -> tuple[Path, Path]:
    """Two four-corner requests that differ only in what they measure."""
    _write_body(tmp_path)
    paths = []
    corners = {"temperature_c": [-40, 0, 27, 125]}
    for name, args in (("a.json", "1n 1u"), ("b.json", "2n 2u")):
        request = _batch_request(
            tmp_path, analysis={"kind": "tran", "args": args}, corners=corners
        )
        request["batch"]["max_units_per_job"] = 2
        path = tmp_path / name
        path.write_text(json.dumps(request))
        paths.append(path)
    return tuple(paths)


def _blocking_corner_split(path: Path, out: Path, units: int = 4) -> None:
    """The ``batch`` backend's blocking entry point on a split request."""
    request = json.loads(path.read_text())
    sb._run_batch(
        corner_points=_corner_points(units),
        netlist_path=str(path.parent / "body.spice"),
        models_lib=None,
        analysis=request["analysis"],
        measurements_spec=_measurements_spec(),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(out),
        max_workers=None,
        request=request,
    )


def _two_deck_requests(tmp_path: Path, count: int = 4) -> tuple[Path, Path]:
    """Two deck lists of ``count`` decks each, split two decks to a job."""
    paths = []
    for name, timeout in (("a.json", 30), ("b.json", 45)):
        request = batch_deck_request(tmp_path)
        base = request["decks"][0]
        request["decks"] = [
            {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": timeout}
            for i in range(count)
        ]
        request["batch"]["max_units_per_job"] = 2
        paths.append(write_request(tmp_path, request, name=name))
    return tuple(paths)


def _live_fleet(bucket, *job_ids: str) -> None:
    """The provisioner's inventory: one running instance per live job."""
    rows = [instance(f"i-{index}", job, AT) for index, job in enumerate(job_ids)]
    bucket.default = fake_completed(json.dumps(inventory(*rows)))


def _list(capsys, path: Path | None = None, *extra: str, format: str = "json"):
    argv = ["sim", *([str(path)] if path else []), "--list-jobs", "--format", format]
    assert main([*argv, *extra]) == 0
    out = capsys.readouterr().out
    return json.loads(out) if format == "json" else out


def _own(result: dict) -> list[str]:
    assert all("own_request" in job for job in result["jobs"])
    return sorted(job["job_id"] for job in result["jobs"] if job["own_request"])


def _theirs(result: dict) -> list[str]:
    return sorted(
        job["job_id"] for job in result["jobs"] if job["own_request"] is False
    )


# --------------------------------------------------------------------------- #
# A blocking split run, from a fresh directory after the artifacts are gone
# --------------------------------------------------------------------------- #


def test_a_displaced_client_finds_the_live_shards_of_its_corner_request(
    tmp_path, monkeypatch, bucket, capsys
):
    paths = _two_corner_requests(tmp_path)
    staged: list[str] = []
    campaigns = []
    for path in paths:
        out = tmp_path / f"out-{path.stem}"
        _stop_at_last_launch(monkeypatch, bucket, launches=2)
        with pytest.raises(ClientStopped):
            _blocking_corner_split(path, out)
        campaigns.append(_staged_since(bucket, staged))
        shutil.rmtree(out)  # the scratch directory is gone with the client
    mine, theirs = campaigns
    assert len(mine) == len(theirs) == 2 and not set(mine) & set(theirs)
    _live_fleet(bucket, *mine, *theirs)

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    monkeypatch.chdir(fresh)  # nothing of the client's output directory is left
    result = _list(capsys, paths[0])

    assert result["request_sha256"] == sbs.request_sha256(
        json.loads(paths[0].read_text())
    )
    assert _own(result) == sorted(mine) and _theirs(result) == sorted(theirs)
    shards = {job["shard_index"]: job for job in result["jobs"] if job["own_request"]}
    assert sorted(shards) == [0, 1]
    assert all(
        job["shard_count"] == 2 and job["unit_count"] == 2 for job in shards.values()
    )
    assert all(
        job["request_sha256"] == result["request_sha256"] for job in shards.values()
    )


def _staged_since(bucket, known: list[str]) -> list[str]:
    """The jobs staged since the last look, which are now ``known`` too."""
    fresh = sorted(set(bucket.jobs) - set(known))
    known.extend(fresh)
    return fresh


def test_a_displaced_client_finds_the_live_shards_of_its_deck_request(
    tmp_path, monkeypatch, bucket, capsys
):
    paths = _two_deck_requests(tmp_path)
    staged: list[str] = []
    campaigns = []
    for path in paths:
        out = tmp_path / f"out-{path.stem}"
        _stop_at_last_launch(monkeypatch, bucket, launches=2)
        with pytest.raises(ClientStopped):
            sim.run_sim(str(path), backend="batch", artifacts_dir=str(out))
        campaigns.append(_staged_since(bucket, staged))
        shutil.rmtree(out)
    mine, theirs = campaigns
    assert len(mine) == len(theirs) == 2 and not set(mine) & set(theirs)
    _live_fleet(bucket, *mine, *theirs)

    result = _list(capsys, paths[0])

    assert _own(result) == sorted(mine) and _theirs(result) == sorted(theirs)
    for job in result["jobs"]:
        if job["own_request"]:
            assert (job["unit_count"], job["shard_count"]) == (2, 2)
            assert job["request_sha256"] == result["request_sha256"]


# --------------------------------------------------------------------------- #
# --submit-only, single or split, corners or decks: the same identity
# --------------------------------------------------------------------------- #


def _split_submit(path: Path, out: Path) -> dict:
    """A detached submit of a request split one unit to a job."""
    return sim.run_sim(
        str(path), submit_only=True, max_units_per_job=1, artifacts_dir=str(out)
    )


@pytest.mark.parametrize("case", CASES, ids=["corners", "decks"])
def test_a_single_submit_only_job_is_its_whole_request(tmp_path, bucket, capsys, case):
    payload = sim.run_sim(
        str(case(tmp_path)), submit_only=True, artifacts_dir=str(tmp_path / "out")
    )
    job_id = payload["job_id"]
    assert bucket.jobs[job_id]["metadata"] | {"submit-token": ""} == {
        "request-sha256": payload["request_sha256"],
        "unit-count": str(payload["unit_count"]),
        "shard-index": "0",
        "shard-count": "1",
        "submit-token": "",
    }
    status = sba.read_job_status(json.loads(case(tmp_path).read_text()), job_id)
    assert {k: status[k] for k in IDENTITY} == {
        "request_sha256": payload["request_sha256"],
        "unit_count": payload["unit_count"],
        "shard_index": 0,
        "shard_count": 1,
    }
    _live_fleet(bucket, job_id)
    assert _own(_list(capsys, case(tmp_path))) == [job_id]


@pytest.mark.parametrize("hosts", [1, 2])
def test_corner_lookup_matches_the_receipt_with_only_submission_settings(
    tmp_path, bucket, capsys, hosts
):
    path = corner_case(
        tmp_path, batch={"max_concurrent_jobs": 2}, corners={"temperature_c": [0, 27]}
    )
    receipt = sim.run_sim(
        str(path), submit_only=True, hosts=hosts, artifacts_dir=str(tmp_path / "out")
    )
    jobs = (
        [row["job_id"] for row in receipt["shards"]]
        if hosts > 1
        else [receipt["job_id"]]
    )
    _live_fleet(bucket, *jobs)

    listed = _list(capsys, path)
    assert listed["request_sha256"] == receipt["request_sha256"]
    assert _own(listed) == sorted(jobs)


@pytest.mark.parametrize(
    "make", [_two_corner_requests, _two_deck_requests], ids=["corners", "decks"]
)
def test_a_split_submit_only_names_every_shard(tmp_path, bucket, capsys, make):
    [path, _] = make(tmp_path)
    payload = _split_submit(path, tmp_path / "out")
    shards = [shard["job_id"] for shard in payload["shards"]]
    assert len(shards) == 4
    for shard in payload["shards"]:
        assert bucket.jobs[shard["job_id"]]["metadata"] | {} == {
            "request-sha256": payload["request_sha256"],
            "unit-count": str(shard["unit_count"]),
            "shard-index": str(shard["index"]),
            "shard-count": "4",
        }
    _live_fleet(bucket, *shards)
    result = _list(capsys, path, "--max-units-per-job", "1")
    assert _own(result) == sorted(shards)
    listed = {job["shard_index"]: job for job in result["jobs"]}
    assert [listed[i]["unit_count"] for i in range(4)] == [1, 1, 1, 1]
    # The request as the file has it hashes differently from the split submit.
    assert _own(_list(capsys, path)) == []


def test_the_listing_folds_the_split_flag_as_a_submit_does(tmp_path, bucket, capsys):
    """``--max-units-per-job`` is in the request document a submit hashes;
    the listing folds the same flag in, so the client repeats it."""
    [path, _] = _two_corner_requests(tmp_path)
    request = json.loads(path.read_text())
    del request["batch"]["max_units_per_job"]
    path.write_text(json.dumps(request))
    payload = sim.run_sim(
        str(path),
        submit_only=True,
        max_units_per_job=2,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert payload["sharded"] and len(payload["shards"]) == 2
    _live_fleet(bucket, *(shard["job_id"] for shard in payload["shards"]))

    listed = _list(capsys, path, "--max-units-per-job", "2")
    assert listed["request_sha256"] == payload["request_sha256"]
    assert _own(listed) == sorted(shard["job_id"] for shard in payload["shards"])
    assert _own(_list(capsys, path, "--max-units-per-job", "3")) == []


# --------------------------------------------------------------------------- #
# Jobs the identity cannot be read for, and what the listing costs
# --------------------------------------------------------------------------- #


def _staged_with_identity(bucket, job_id: str, digest: str = "a" * 64) -> None:
    bucket.jobs[job_id] = {
        "body": {},
        "metadata": {
            "request-sha256": digest,
            "unit-count": "3",
            "shard-index": "1",
            "shard-count": "7",
        },
    }


def test_a_job_without_identity_is_listed_with_null_fields(tmp_path, bucket, capsys):
    _staged_with_identity(bucket, "klt-sim-new")
    bucket.jobs["klt-sim-old"] = {"body": {}, "metadata": {}}  # an older klt
    _live_fleet(bucket, "klt-sim-new", "klt-sim-old", "klt-sim-gone")
    result = _list(capsys)
    new, old, gone = (result["jobs"][i] for i in (1, 2, 0))
    assert {k: new[k] for k in IDENTITY} == {
        "request_sha256": "a" * 64,
        "unit_count": 3,
        "shard_index": 1,
        "shard_count": 7,
    }
    assert "own_request" not in new
    for job in (old, gone):
        assert {k: job[k] for k in IDENTITY} == dict.fromkeys(IDENTITY)
        assert "identity_error" not in job and "submit_token" not in job


def test_a_failed_identity_read_keeps_the_listing_and_is_told_apart(
    tmp_path, monkeypatch, capsys
):
    class _Denying(FakeBucket):
        """Answers one job's ``job.json`` head with an access denial."""

        def _head(self, argv):
            if "klt-sim-denied" in " ".join(argv):
                return fake_completed("", returncode=255, stderr="AccessDenied")
            return super()._head(argv)

    bucket = install(monkeypatch, _Denying())
    _staged_with_identity(bucket, "klt-sim-fine")
    _staged_with_identity(bucket, "klt-sim-denied")
    _live_fleet(bucket, "klt-sim-fine", "klt-sim-denied")

    result = _list(capsys)

    assert [job["job_id"] for job in result["jobs"]] == [
        "klt-sim-denied",
        "klt-sim-fine",
    ]
    assert result["jobs"][1]["request_sha256"] == "a" * 64
    assert "identity_error" not in result["jobs"][1]
    denied = result["jobs"][0]
    assert {k: denied[k] for k in IDENTITY} == dict.fromkeys(IDENTITY)
    assert "AccessDenied" in denied["identity_error"]


def test_the_listing_uploads_and_launches_nothing(tmp_path, bucket, capsys):
    _staged_with_identity(bucket, "klt-sim-idle")
    _live_fleet(bucket, "klt-sim-idle")
    bucket.calls.clear()
    _list(capsys, corner_case(tmp_path))
    joined = [" ".join(call) for call in bucket.calls]
    assert sum("status --json" in call for call in joined) == 1
    assert [
        c for c in joined if "head-object" in c and c.endswith("/klt-sim-idle/job.json")
    ]
    assert not [c for c in joined if " s3 cp " in c or "launch" in c]


def test_the_text_output_marks_the_callers_own_jobs(tmp_path, bucket, capsys):
    _staged_with_identity(bucket, "klt-sim-mine", "b" * 64)
    bucket.jobs["klt-sim-mine"]["metadata"]["submit-token"] = "nightly-42"
    bucket.jobs["klt-sim-mine"]["metadata"].update(
        {"unit-count": "50", "shard-index": "3", "shard-count": "130"}
    )
    _staged_with_identity(bucket, "klt-sim-other", "c" * 64)
    bucket.jobs["klt-sim-untagged"] = {"body": {}, "metadata": {}}
    _live_fleet(bucket, "klt-sim-mine", "klt-sim-other", "klt-sim-untagged")

    text = _list(capsys, None, format="text")
    assert "klt-sim-mine: 1 instance(s)" in text
    assert (
        "  request bbbbbbbbbbbb, 50 unit(s), shard 3 of 130, token nightly-42" in text
    )
    assert "  request cccccccccccc" in text
    assert "no request identity" in text
    assert "this request" not in text and "another request" not in text

    path = corner_case(tmp_path)
    digest = sbs.request_sha256(json.loads(path.read_text()))
    bucket.jobs["klt-sim-other"]["metadata"]["request-sha256"] = digest
    text = _list(capsys, path, format="text")
    assert f"Request {digest[:12]}: 1 of 3 listed job(s) are this request's" in text
    assert "may be waiting for an instance, finished, or never launched" in text
    assert "this request: klt-sim-other" in text
    assert "another request: klt-sim-mine" in text
    assert "request unknown: klt-sim-untagged" in text


@pytest.mark.parametrize(
    "metadata, expected",
    [
        (None, {}),
        ({}, {}),
        ({"request-sha256": ""}, {}),
        ({"unit-count": "x", "shard-index": "-1", "shard-count": 2.5}, {}),
        ({"unit-count": 4, "shard-index": "0"}, {"unit_count": 4, "shard_index": 0}),
        ({"submit-token": 7}, {}),
        (
            {"submit-token": "t", "request-sha256": "r"},
            {"submit_token": "t", "request_sha256": "r"},
        ),
    ],
)
def test_malformed_metadata_yields_what_it_can(metadata, expected):
    assert ji.fields_from_metadata(metadata) == expected


def test_metadata_is_one_option_of_comma_separated_pairs():
    args = ji.metadata_args(ji.job_metadata(ji.single_job("d", 2), "tok"))
    assert args == (
        "--metadata",
        "request-sha256=d,unit-count=2,shard-index=0,shard-count=1,submit-token=tok",
    )
    assert ji.metadata_args({}) == ()
