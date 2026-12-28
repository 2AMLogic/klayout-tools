"""Regression tests for shard-map fallbacks and refusals (issue #11716)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shards as sbs
from test_sim_batch import _corner_points, _split_runner
from test_sim_batch_async import _submit_shards


def _rewrite_shard_row(path, index, **fields):
    """Rewrite the selected row in the shard map, dropping fields set to None."""
    manifest = Path(path)
    document = json.loads(manifest.read_text(encoding="utf-8"))
    row = document["shards"][index]
    for key, value in fields.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return document


@pytest.mark.parametrize(
    "units",
    [None, ["tt/1.800V/4C", "tt/1.800V/5C"]],
    ids=["older-map-without-units", "truncated-units-list"],
)
def test_shard_points_for_job_matches_a_row_without_usable_units_by_digest(
    tmp_path, monkeypatch, units
):
    """Issue #11716: a row whose `units` are missing (an older map) or fail
    their digest check (a truncated list) is scoped by matching its
    `units_sha256` against the request's balanced slices."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _, payload = _submit_shards(tmp_path)
    points = _corner_points(10)
    artifacts = str(tmp_path / "artifacts")

    second = payload["shards"][1]
    document = _rewrite_shard_row(payload["manifest_path"], 1, units=units)
    scoped = sbs.shard_points_for_job(artifacts, second["job_id"], points)

    expected = sb._shard_corner_points(points, document["hosts"])[1]
    assert [p.corner_id for p in scoped] == [p.corner_id for p in expected]
    assert sb._units_digest(scoped) == document["shards"][1]["units_sha256"]
    assert (
        scoped
        == points[second["unit_start"] : second["unit_start"] + second["unit_count"]]
    )


@pytest.mark.parametrize(
    ("units", "digest_of"),
    [
        (None, ["tt/1.800V/0C", "tt/1.800V/9C"]),
        (["ss/1.800V/0C"], ["ss/1.800V/0C"]),
    ],
    ids=["digest-of-no-slice", "units-absent-from-the-request"],
)
def test_shard_points_for_job_is_none_when_no_slice_matches_the_row_digest(
    tmp_path, monkeypatch, units, digest_of
):
    """Issue #11716: an older row whose digest is that of no balanced slice,
    and a resumed job whose valid `units` the request no longer holds, scope
    to nothing rather than to a shard of a different make-up."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _, payload = _submit_shards(tmp_path)
    points = _corner_points(10)
    artifacts = str(tmp_path / "artifacts")

    second = payload["shards"][1]
    _rewrite_shard_row(
        payload["manifest_path"], 1, units=units, units_sha256=sb._ids_digest(digest_of)
    )

    assert sbs.shard_points_for_job(artifacts, second["job_id"], points) is None


def test_load_resume_shard_map_refuses_a_map_submitted_from_another_request(
    tmp_path, monkeypatch
):
    """Issue #11716: `--resume` collects only a map submitted from the same
    request; a differing field is named in the refusal."""
    _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path)
    path = payload["manifest_path"]

    loaded = sbs.load_resume_shard_map(path, "fp-async", request)

    assert loaded is not None
    document, entries, hosts = loaded
    assert hosts == 3
    assert document["shards"] == entries
    assert [e["job_id"] for e in entries] == [s["job_id"] for s in payload["shards"]]

    other = {**request, "batch": {**request["batch"], "poll_timeout_s": 12345}}
    with pytest.raises(sim.SimError) as err:
        sbs.load_resume_shard_map(path, "fp-async", other)

    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert message.startswith(
        f"--resume: shard map {path} was submitted from a different "
    )
    assert "differing request field(s): batch.poll_timeout_s" in message
    assert message.endswith(
        "re-run with exactly the request the shards were submitted from"
    )


def test_with_unfinished_adds_nothing_when_no_shard_is_unfinished():
    """Issue #11716: `environment` is passed through as-is, so no
    `unfinished_shards` / `resumable` / `shard_map` key is emitted."""
    assert sbs.with_unfinished(None, {}, None) is None
    environment = {"fleet": [], "remote": "batch"}
    assert sbs.with_unfinished(environment, {}, None) is environment
