"""A retried split submission keeps every job of its campaign in one location."""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_submit import _entries, _install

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
