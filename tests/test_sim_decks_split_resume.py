"""Retry a split deck submit through the same entry point a fresh client uses."""

import json
from unittest.mock import Mock

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch import submit_job as real_submit
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_capacity import _fleet, _refuse_shard
from test_sim_decks_split_submit import (
    _IDS,
    _MAP,
    _attach,
    _install,
    _no_host_fleet_config,  # noqa: F401
    _submit,
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


def test_partial_collection_then_retry_then_attach(tmp_path, monkeypatch):
    fleet, _clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    request = _request(tmp_path)
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, request)
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    path = tmp_path / "out" / _MAP
    jobs = [s["job_id"] for s in json.loads(path.read_bytes())["shards"]]
    monkeypatch.setattr(sb, "_read_status", lambda c, j, r: fleet.poll(c, j))
    partial = _attach(
        tmp_path, request, path, max_units_per_job=2, collect_partial=True
    )
    remote = partial["environment"]["remote"]
    assert [(s["job_id"], s["state"]) for s in remote["unfinished_shards"]] == [
        (jobs[1], "unlaunched")
    ]
    monkeypatch.setattr(sb, "submit_job", Mock(side_effect=AssertionError("re-upload")))
    fleet.launcher.refuse = lambda job, attempt: None

    receipt = _submit(tmp_path, request)
    assert receipt["sharded"]
    assert [s["job_id"] for s in receipt["shards"]] == jobs
    assert [fleet.launcher.attempts[j] for j in jobs] == [1, 2, 1]
    report = _attach(tmp_path, request, path, max_units_per_job=2)
    assert report["status"] == "pass"
    assert [u["id"] for u in report["units"]] == _IDS


def _interrupted(tmp_path, monkeypatch, states, *, request=None):
    fleet, calls = _install(monkeypatch)
    request = request or _request(tmp_path)
    _submit(tmp_path, request)
    path = tmp_path / "out" / _MAP
    document = json.loads(path.read_bytes())
    for entry, state in zip(document["shards"], states, strict=True):
        entry["state"] = state
    path.write_text(json.dumps(document))
    calls.clear()
    return request, path, document, fleet, calls


@pytest.mark.parametrize("uploaded", [False, True])
def test_retry_uses_recorded_jobs_and_checks_pending_upload(
    tmp_path, monkeypatch, uploaded
):
    request, path, doc, fleet, _ = _interrupted(
        tmp_path, monkeypatch, ["launched", "submitted", "pending"]
    )
    jobs = [s["job_id"] for s in doc["shards"]]
    exists = Mock(return_value=uploaded)
    upload = Mock(wraps=fleet.submit)
    launch = Mock(wraps=fleet.launch)
    monkeypatch.setattr(sb, "job_exists", exists)
    monkeypatch.setattr(sb, "submit_job", upload)
    monkeypatch.setattr(sb, "launch_job", launch)
    result = _submit(tmp_path, request)
    assert [s["job_id"] for s in result["shards"]] == jobs
    assert [c.args[1] for c in exists.call_args_list] == [jobs[2]]
    assert [c.args[1] for c in upload.call_args_list] == ([] if uploaded else [jobs[2]])
    assert sorted(c.args[1] for c in launch.call_args_list) == sorted(jobs[1:])
    assert [s["state"] for s in json.loads(path.read_bytes())["shards"]] == [
        "launched"
    ] * 3


def test_incomplete_submit_identifies_every_unconfirmed_launch(tmp_path, monkeypatch):
    fleet, _ = _fleet(monkeypatch)
    fleet.launcher.refuse = lambda job, attempt: (
        "no capacity in any of the 2 pools after 1 attempt(s)"
    )
    request = _request(tmp_path)
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, request)
    path = tmp_path / "out" / _MAP
    doc = json.loads(path.read_bytes())
    for s in doc["shards"]:
        assert f"shard {s['index']} (job {s['job_id']})" in str(err.value)
    for entry, state in zip(
        doc["shards"], ["launching", "collected", "launching"], strict=True
    ):
        entry["state"] = state
    path.write_text(json.dumps(doc))
    attempts = dict(fleet.launcher.attempts)
    with pytest.raises(sim.SimError) as retry:
        _submit(tmp_path, request)
    for s in (doc["shards"][0], doc["shards"][2]):
        assert f"shard {s['index']} (job {s['job_id']})" in str(retry.value)
    assert "unknown" in str(retry.value)
    assert fleet.launcher.attempts == attempts


@pytest.mark.parametrize(
    "change", ["request", "omit split", "inputs", "bucket", "prefix", "mode", "cap"]
)
def test_retry_refuses_before_touching_any_job_or_the_map(
    tmp_path, monkeypatch, change
):
    request = _request(tmp_path)
    bucket = request["batch"].pop("bucket")
    monkeypatch.setenv(sb.BUCKET_ENV, bucket)
    request, path, doc, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "submitted", "pending"], request=request
    )
    monkeypatch.setattr(sb, "job_exists", lambda config, job: False)
    flags = {"max_units_per_job": 2}
    if change == "request":
        request["decks"][0]["timeout_s"] += 1
    elif change == "omit split":
        flags.clear()
    elif change == "inputs":
        (tmp_path / request["decks"][0]["deck"]).write_text("* revised deck\n.end\n")
    elif change == "bucket":
        monkeypatch.setenv(sb.BUCKET_ENV, "other-bucket")
    elif change == "prefix":
        (tmp_path / sb.FLEET_CONFIG_FILENAME).write_text(
            "BATCH_JOBS_PREFIX=elsewhere\n"
        )
    elif change == "mode":
        doc["mode"] = "corners"
    else:
        flags["max_concurrent_jobs"] = 1
    path.write_text(json.dumps(doc))
    before = path.read_bytes()
    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, submit_only=True, **flags)
    assert err.value.code == (
        "submit_only_concurrency_cap"
        if change == "cap"
        else "resume_fingerprint_mismatch"
    )
    assert calls == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("pinned_bucket", [True, False])
def test_legacy_map_can_launch_uploaded_jobs(tmp_path, monkeypatch, pinned_bucket):
    request = _request(tmp_path)
    if not pinned_bucket:
        monkeypatch.setenv(sb.BUCKET_ENV, request["batch"].pop("bucket"))
    request, path, doc, fleet, calls = _interrupted(
        tmp_path, monkeypatch, ["collected", "submitted", "pending"], request=request
    )
    del doc["bucket_sha256"]
    for entry in doc["shards"]:
        del entry["inputs_sha256"]
    path.write_text(json.dumps(doc))
    exists = Mock(side_effect=lambda config, job: job in fleet.specs)
    monkeypatch.setattr(sb, "job_exists", exists)
    receipt = _submit(tmp_path, request)
    assert [s["job_id"] for s in receipt["shards"]] == [
        s["job_id"] for s in doc["shards"]
    ]
    assert calls == ["launch", "launch"]


@pytest.mark.parametrize("missing", ["original inputs", "original bucket"])
def test_legacy_missing_evidence_stops_all_launches(tmp_path, monkeypatch, missing):
    request = _request(tmp_path)
    if missing == "original bucket":
        monkeypatch.setenv(sb.BUCKET_ENV, request["batch"].pop("bucket"))
    request, path, doc, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "submitted", "pending"], request=request
    )
    del doc["bucket_sha256"]
    for entry in doc["shards"]:
        del entry["inputs_sha256"]
    path.write_text(json.dumps(doc))
    monkeypatch.setattr(sb, "job_exists", lambda config, job: False)
    if missing == "original bucket":
        monkeypatch.setenv(sb.BUCKET_ENV, "new-bucket")
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, request)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert ("staged inputs" if missing == "original inputs" else "bucket") in str(
        err.value
    )
    assert json.loads(path.read_bytes()) == doc and calls == []


def test_retry_uses_recorded_slice_boundaries(tmp_path, monkeypatch):
    from klayout_tools import sim_decks_split

    fleet, calls = _install(monkeypatch)
    request = _request(tmp_path)
    with monkeypatch.context() as first:
        first.setattr(
            sim_decks_split,
            "plan_slices",
            lambda request, units: [units[:1], units[1:3], units[3:]],
        )
        receipt = _submit(tmp_path, request)
    path = tmp_path / "out" / _MAP
    doc = json.loads(path.read_bytes())
    first_job = doc["shards"][0]["job_id"]
    doc["shards"][0]["state"] = "pending"
    del fleet.specs[first_job]
    path.write_text(json.dumps(doc))
    monkeypatch.setattr(sb, "job_exists", lambda config, job: job in fleet.specs)
    calls.clear()
    retry = _submit(tmp_path, request)
    assert retry["shards"] == receipt["shards"]
    assert calls == ["submit", "launch"]
    assert doc["deck_slices"] == json.loads(path.read_bytes())["deck_slices"]


def test_plain_attach_records_a_collected_job_before_retry(tmp_path, monkeypatch):
    request, path, doc, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launching", "submitted", "launched"]
    )
    # Collect into a child of the map directory. The locks must nest in order.
    report = sim.run_sim(
        str(write_request(tmp_path, request)),
        backend="batch",
        artifacts_dir=str(path.parent / "collected"),
        attach_job_id=str(path),
        max_units_per_job=2,
    )
    assert report["status"] == "pass"
    assert [e["state"] for e in json.loads(path.read_bytes())["shards"]] == [
        "collected"
    ] * 3
    calls.clear()
    receipt = _submit(tmp_path, request)
    assert [s["job_id"] for s in receipt["shards"]] == [
        e["job_id"] for e in doc["shards"]
    ]
    assert calls == []


def test_file_changed_during_retry_cannot_reach_the_upload(tmp_path, monkeypatch):
    request, path, _, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "collected", "pending"]
    )
    monkeypatch.setattr(sb, "job_exists", lambda config, job: False)
    # Restore the real uploader for this call. Its only network access would
    # be via runner; an edit after preflight must fail before the first copy.
    runner = Mock(side_effect=AssertionError("upload with changed inputs"))

    def change_then_submit(config, job, spec):
        (tmp_path / request["decks"][0]["deck"]).write_text("* late edit\n.end\n")
        real_submit(config, job, spec, runner=runner)

    monkeypatch.setattr(sb, "submit_job", change_then_submit)
    with pytest.raises(sim.SimError, match="changed since"):
        _submit(tmp_path, request)
    assert calls == []
    runner.assert_not_called()
    assert json.loads(path.read_bytes())["shards"][2]["state"] == "pending"


def test_retry_requires_writable_map_before_upload_or_launch(tmp_path, monkeypatch):
    from klayout_tools import sim_batch_shard_map as shard_map

    request, path, _, _, calls = _interrupted(
        tmp_path, monkeypatch, ["launched", "submitted", "pending"]
    )
    monkeypatch.setattr(sb, "job_exists", lambda config, job: False)
    before = path.read_bytes()
    monkeypatch.setattr(
        shard_map, "_publish_batch_json", Mock(side_effect=OSError("disk full"))
    )
    with pytest.raises(sim.SimError) as err:
        _submit(tmp_path, request)
    assert err.value.code == "batch_shard_manifest_unwritable"
    assert path.read_bytes() == before and calls == []


def test_retry_reports_capacity_wait_for_the_recorded_job(
    tmp_path, monkeypatch, capsys
):
    fleet, clock = _fleet(monkeypatch)
    request = _request(tmp_path)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    with pytest.raises(sim.SimError):
        _submit(tmp_path, request)
    path = tmp_path / "out" / _MAP
    job = json.loads(path.read_bytes())["shards"][1]["job_id"]
    capsys.readouterr()

    with pytest.raises(sim.SimError) as retry:
        _submit(tmp_path, request, capacity_wait_s=60)
    assert retry.value.code == sb.BATCH_NO_CAPACITY_CODE
    assert clock.now == 60
    lines = capsys.readouterr().err.splitlines()
    assert any(
        "waiting for capacity" in line and f"shard 1 ({job})" in line for line in lines
    )
    assert any(f"shard 1 ({job}): launch refused" in line for line in lines)
    assert json.loads(path.read_bytes())["shards"][1]["state"] == "submitted"
