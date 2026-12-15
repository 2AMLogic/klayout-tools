"""A retried split submission keeps every job of its campaign in one location."""

from __future__ import annotations

import hashlib
import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_submit import _MAP, _entries, _install

_HOME = {"bucket": "bucket-a", "prefix": "jobs-a", "region": None}


def _locate_uploads(monkeypatch, fleet):
    """Remember where each job was uploaded; a job exists only there."""
    uploaded: dict[str, str] = {}
    submit = sb.submit_job

    def record(config, job_id, spec, **kwargs):
        submit(config, job_id, spec, **kwargs)
        uploaded[job_id] = sb.job_uri(config, job_id)

    def exists(config, job_id):
        return uploaded.get(job_id) == sb.job_uri(config, job_id)

    monkeypatch.setattr(sb, "submit_job", record)
    monkeypatch.setattr(sb, "job_exists", exists)
    return uploaded


def _resolve_to(tmp_path, monkeypatch, *, bucket, prefix, region):
    """Set what the request does not carry: the environment bucket and region
    and the fleet's default jobs prefix beside the provision script."""
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOBS_PREFIX={prefix}\n", encoding="utf-8"
    )
    monkeypatch.setenv(sb.BUCKET_ENV, bucket)
    if region is None:
        monkeypatch.delenv(sb.REGION_ENV, raising=False)
    else:
        monkeypatch.setenv(sb.REGION_ENV, region)


@pytest.mark.parametrize(
    "moved",
    [{"prefix": "jobs-b"}, {"bucket": "bucket-b"}, {"region": "us-west-2"}],
    ids=["jobs_prefix", "bucket", "region"],
)
def test_retry_refuses_a_different_job_location(tmp_path, monkeypatch, moved):
    fleet, _ = _install(monkeypatch)
    uploaded = _locate_uploads(monkeypatch, fleet)
    fleet.status = {"state": "running"}
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    request["batch"].pop("bucket")
    _resolve_to(tmp_path, monkeypatch, **_HOME)
    with pytest.raises(sim.SimError, match="no free launch slots"):
        _run(tmp_path, request, submit_only=True)
    doc, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]
    assert list(uploaded) == ids[:1]

    # The first job finishes, so a retry has a free slot, but the fleet's
    # default location is no longer the one the first job was uploaded to.
    fleet.status = {"state": "done", "exit_code": "0"}
    _resolve_to(tmp_path, monkeypatch, **{**_HOME, **moved})
    with pytest.raises(sim.SimError, match="another job location") as refused:
        _run(tmp_path, request, submit_only=True)

    assert refused.value.code == "batch_location_changed"
    assert list(uploaded) == ids[:1]
    assert _entries(tmp_path / "out")[0] == doc
    assert "bucket-" not in str(refused.value)

    _resolve_to(tmp_path, monkeypatch, **_HOME)
    receipt = _run(tmp_path, request, submit_only=True)

    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert list(uploaded) == ids
    assert [shard["job_uri"] for shard in receipt["shards"]] == [
        uploaded[shard["job_id"]] for shard in receipt["shards"]
    ]
    assert receipt["jobs_prefix"] == "jobs-a"


def test_retry_checks_the_bucket_of_a_collected_shard(tmp_path, monkeypatch):
    fleet, _ = _install(monkeypatch)
    uploaded = _locate_uploads(monkeypatch, fleet)
    submit = sb.submit_job
    fail_second = True

    def fail_after_first(config, job_id, spec, **kwargs):
        if uploaded and fail_second:
            raise sb.BatchError("second upload failed")
        submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", fail_after_first)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    request["batch"].pop("bucket")
    _resolve_to(tmp_path, monkeypatch, **_HOME)
    assert _run(tmp_path, request)["status"] == "error"
    doc, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["collected", "pending"]
    ids = [entry["job_id"] for entry in entries]
    assert list(uploaded) == ids[:1]
    fail_second = False

    _resolve_to(tmp_path, monkeypatch, **{**_HOME, "bucket": "bucket-b"})
    with pytest.raises(sim.SimError, match="another job location") as refused:
        _run(tmp_path, request, submit_only=True)
    assert refused.value.code == "batch_location_changed"
    assert _entries(tmp_path / "out")[0] == doc
    assert list(uploaded) == ids[:1]

    _resolve_to(tmp_path, monkeypatch, **_HOME)
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert [shard["job_uri"] for shard in receipt["shards"]] == [
        uploaded[job_id] for job_id in ids
    ]
    attached = _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))
    assert attached["status"] == "pass"
    assert [unit["id"] for unit in attached["units"]] == ["d0", "d1"]


@pytest.mark.parametrize(
    "legacy", [False, True], ids=["recorded-location", "legacy-map"]
)
def test_retry_when_a_collected_jobs_metadata_has_expired(
    tmp_path, monkeypatch, legacy
):
    fleet, calls = _install(monkeypatch)
    uploaded = _locate_uploads(monkeypatch, fleet)
    fleet.status = {"state": "running"}
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    request["batch"].pop("bucket")
    _resolve_to(tmp_path, monkeypatch, **_HOME)
    with pytest.raises(sim.SimError, match="no free launch slots"):
        _run(tmp_path, request, submit_only=True)
    ids = [entry["job_id"] for entry in _entries(tmp_path / "out")[1]]
    fleet.statuses[ids[0]] = {"state": "done", "exit_code": "0"}
    path = tmp_path / "out" / _MAP
    _run(tmp_path, request, attach_job_id=str(path), collect_partial=True)
    doc, entries = _entries(path.parent)
    assert [entry["state"] for entry in entries] == ["collected", "pending"]
    del uploaded[ids[0]]
    del fleet.specs[ids[0]]
    calls.clear()

    if legacy:
        del doc["bucket_sha256"]
        path.write_text(json.dumps(doc))
        with pytest.raises(sim.SimError) as refused:
            _run(tmp_path, request, submit_only=True)
        assert refused.value.code == "batch_location_changed"
        assert _entries(path.parent)[0] == doc
        assert calls == []
    else:
        receipt = _run(tmp_path, request, submit_only=True)
        assert [shard["job_id"] for shard in receipt["shards"]] == ids
        assert [shard["state"] for shard in receipt["shards"]] == [
            "collected",
            "launched",
        ]
        assert list(uploaded) == ids[1:]
        assert calls == ["submit", "launch"]


@pytest.mark.parametrize("legacy", [False, True], ids=["initial-digest", "older-map"])
@pytest.mark.parametrize("accepted", [False, True], ids=["no-uploads", "acks-lost"])
def test_all_pending_plan_verifies_the_original_bucket(
    tmp_path, monkeypatch, legacy, accepted
):
    fleet, calls = _install(monkeypatch)
    uploaded = _locate_uploads(monkeypatch, fleet)
    submit = sb.submit_job
    request = _request(tmp_path, count=2, max_units_per_job=1)
    request["batch"].pop("bucket")
    _resolve_to(tmp_path, monkeypatch, **_HOME)

    path = tmp_path / "out" / _MAP
    digest = hashlib.sha256(_HOME["bucket"].encode()).hexdigest()

    def lose_ack(config, job_id, spec):
        assert json.loads(path.read_bytes())["bucket_sha256"] == digest
        if accepted:
            submit(config, job_id, spec)
        raise sb.BatchError("upload acknowledgement lost")

    monkeypatch.setattr(sb, "submit_job", lose_ack)
    with pytest.raises(sim.SimError, match="upload acknowledgement lost"):
        _run(tmp_path, request, submit_only=True)
    doc, entries = _entries(tmp_path / "out")
    if legacy:
        del doc["bucket_sha256"]
        path.write_text(json.dumps(doc))
    saved = path.read_bytes()
    ids = [e["job_id"] for e in entries]
    assert all(e["state"] == "pending" for e in entries)
    assert set(uploaded) == (set(ids) if accepted else set())
    assert b"bucket-a" not in saved

    monkeypatch.setattr(sb, "submit_job", submit)
    calls.clear()
    _resolve_to(tmp_path, monkeypatch, **{**_HOME, "bucket": "bucket-b"})
    with pytest.raises(sim.SimError) as refused:
        _run(tmp_path, request, submit_only=True)
    assert refused.value.code == "batch_location_changed"
    assert "bucket-a" not in str(refused.value) and "bucket-b" not in str(refused.value)
    assert path.read_bytes() == saved
    assert calls == []

    _resolve_to(tmp_path, monkeypatch, **_HOME)
    if legacy and not accepted:
        with pytest.raises(sim.SimError, match="none of its job IDs were found"):
            _run(tmp_path, request, submit_only=True)
        assert calls == [] and path.read_bytes() == saved
        return
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert calls.count("launch") == 2
    assert calls.count("submit") == (0 if accepted else 2)
    assert set(uploaded) == set(ids)


def test_legacy_plan_can_verify_an_explicit_request_bucket_before_any_upload(
    tmp_path, monkeypatch
):
    _fleet, calls = _install(monkeypatch)
    submit = sb.submit_job
    request = _request(tmp_path, count=2, max_units_per_job=1)

    def refuse_upload(*args):
        raise sb.BatchError("upload failed")

    monkeypatch.setattr(sb, "submit_job", refuse_upload)
    with pytest.raises(sim.SimError, match="upload failed"):
        _run(tmp_path, request, submit_only=True)
    doc, entries = _entries(tmp_path / "out")
    del doc["bucket_sha256"]
    (tmp_path / "out" / _MAP).write_text(json.dumps(doc))
    monkeypatch.setenv(sb.BUCKET_ENV, "another-bucket")
    monkeypatch.setattr(sb, "submit_job", submit)
    receipt = _run(tmp_path, request, submit_only=True)
    assert receipt["bucket"] == request["batch"]["bucket"]
    assert [s["job_id"] for s in receipt["shards"]] == [e["job_id"] for e in entries]
    assert calls.count("submit") == calls.count("launch") == 2
