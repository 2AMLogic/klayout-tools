"""A retried split run and the PDK requirement its shard map records (issue
#10900): only the submit that launched a map's jobs says how they were keyed.
A repeated ``--submit-only`` or a ``--resume`` that carries those jobs forward
must not turn pinned jobs into unpinned, host-stamp tolerant ones. Split from
``test_sim_batch_pdk_attach_rewrite.py`` to stay under the per-file size
limit, over the same fake fleet."""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch_resume_map,
    sim_batch_shard_fingerprint,
    sim_batch_shards,
)
from klayout_tools import sim_batch as sb
from test_sim_batch import _config
from test_sim_batch_pdk_attach import (
    _MATCHING_TREE,
    _OTHER_TREE,
    _WORKER_SHA,
    _attach,
    _fake_fleet,
    _host,
    _launches,
    _map,
    _request,
    _requirement,
    _rewrite_sources,
    _submit,
    _tree_sha,
    _write_map,
)
from test_sim_batch_pdk_attach_rewrite import (
    _blocking_map,
    _edit_request,
    _statuses,
)
from test_sim_batch_shard_attach import _states

_HOST_PIN = _tree_sha(_OTHER_TREE)


def _job_ids(manifest: str) -> list[str]:
    return [entry["job_id"] for entry in _map(manifest)["shards"]]


def _interrupted_resume(monkeypatch, tmp_path, path) -> None:
    """A ``--resume`` stopped as soon as it has published its shard plan."""
    prerecord = sb._prerecord_shards

    def _publish_then_stop(*args, **kwargs):
        prerecord(*args, **kwargs)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(sb, "_prerecord_shards", _publish_then_stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            sim.run_sim(path, resume=True, hosts=2, artifacts_dir=str(tmp_path / "art"))


def _resume_replacing(monkeypatch, tmp_path, path, states, kept) -> None:
    """A ``--resume`` that submits a failed job's unit again and collects the
    ``kept`` one, which finishes once the plan is published. The failed job
    left no outputs (issue #10663: a download that fails is no evidence of
    that), and the replacement's cannot be downloaded, so the map stays."""
    prerecord = sb._prerecord_shards
    fleet = sb._run_subprocess
    lost = [job for job, state in states.items() if state == "failed"]

    def _publish_then_finish(*args, **kwargs):
        prerecord(*args, **kwargs)
        del states[kept]

    def _no_new_outputs(argv, timeout_s):
        outputs = [arg for arg in argv if "outputs/" in arg]
        if "--recursive" in argv and outputs and kept not in outputs[0]:
            empty = any(job in outputs[0] for job in lost)
            return fake_completed("", returncode=0 if empty else 1)
        return fleet(argv, timeout_s)

    with monkeypatch.context() as patch:
        patch.setattr(sb, "_prerecord_shards", _publish_then_finish)
        patch.setattr(sb, "_run_subprocess", _no_new_outputs)
        sim.run_sim(path, resume=True, hosts=2, artifacts_dir=str(tmp_path / "art"))


def _assert_attach_refused(tmp_path, path, manifest) -> None:
    before = Path(manifest).read_bytes()
    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, path, manifest)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert Path(manifest).read_bytes() == before


def test_a_repeated_submit_with_a_dropped_pin_is_refused(tmp_path, monkeypatch):
    """The pin equals the host's stamp, so the fingerprint does not change
    when it is dropped: the request digest is what tells the two apart."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path, pin=_HOST_PIN)
    manifest = _submit(tmp_path, path)["manifest_path"]
    before = Path(manifest).read_bytes()
    _edit_request(path, pin=None, gated=True)

    with pytest.raises(sim.SimError, match=r"--submit-only: .*models") as err:
        _submit(tmp_path, path)

    assert err.value.code == "resume_fingerprint_mismatch"
    assert Path(manifest).read_bytes() == before
    assert _launches(runner) == 2
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    _assert_attach_refused(tmp_path, path, manifest)


@pytest.mark.parametrize("retry", ["submit-only", "resume"])
def test_a_retry_of_pinned_jobs_records_no_requirement(tmp_path, monkeypatch, retry):
    """A blocking run's map records no request digest, so a retry with the pin
    dropped is accepted -- but the jobs stay the pinned ones they were."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path, pin=_HOST_PIN)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    jobs = _job_ids(manifest)
    _edit_request(path, pin=None, gated=True)

    if retry == "submit-only":
        _submit(tmp_path, path)
    else:
        states = _states(monkeypatch, {job: "running" for job in jobs})
        _interrupted_resume(monkeypatch, tmp_path, path)
        states.clear()

    assert _job_ids(manifest) == jobs
    assert "pdk_requirement" not in _map(manifest)
    assert _launches(runner) == 2
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    _assert_attach_refused(tmp_path, path, manifest)


@pytest.mark.parametrize("failed", [None, 0, 1], ids=["polled", "moved", "in-place"])
def test_a_pinned_resume_keeps_the_requirement_unless_it_launches_a_job(
    tmp_path, monkeypatch, failed
):
    """Unpinned jobs stay unpinned under a pinned ``--resume`` that only polls
    them. One it submits again is a pinned job, and then the map cannot claim
    that every job it lists was submitted without a pin. The replacement is
    planned up front when the resume moves it to another shard index, and only
    as it is submitted when it stays in place."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    jobs = _job_ids(manifest)
    _edit_request(path, pin=_HOST_PIN, gated=True)
    # A shard still running keeps the resume on the fleet path.
    states = _states(monkeypatch, {job: "running" for job in jobs})

    if failed is None:
        _interrupted_resume(monkeypatch, tmp_path, path)
    else:
        states[jobs[failed]] = "failed"
        _resume_replacing(monkeypatch, tmp_path, path, states, jobs[1 - failed])

    states.clear()
    _edit_request(path, pin=None, gated=True)
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    if failed is None:
        assert set(_job_ids(manifest)) == set(jobs)
        assert _map(manifest)["pdk_requirement"] == _requirement(_OTHER_TREE)
        assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
    else:
        assert jobs[1 - failed] in _job_ids(manifest)
        assert jobs[failed] not in _job_ids(manifest)
        assert "pdk_requirement" not in _map(manifest)
        _assert_attach_refused(tmp_path, path, manifest)


def test_a_repeated_submit_may_add_or_drop_a_capacity_wait(tmp_path, monkeypatch):
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    manifest = _submit(tmp_path, path)["manifest_path"]
    jobs = _job_ids(manifest)

    sim.run_sim(
        path,
        submit_only=True,
        capacity_wait_s=600,
        artifacts_dir=str(tmp_path / "art"),
    )
    _submit(tmp_path, path)

    assert _job_ids(manifest) == jobs
    assert _map(manifest)["pdk_requirement"] == _requirement(_OTHER_TREE)
    assert _launches(runner) == 2


@pytest.mark.parametrize(
    ("submitted", "repeated"),
    [
        ({}, {"batch": {"capacity_wait_s": 600}}),
        ({"batch": {}}, {}),
    ],
    ids=["wait-added", "wait-dropped"],
)
def test_an_emptied_batch_block_is_the_same_request(submitted, repeated):
    """A request with no ``batch`` block of its own gains one from
    ``--wait-for-capacity``; either form repeats the other."""
    path = sb.BATCH_SHARDS_FILENAME
    digest = sim_batch_shards.request_sha256({"a": 1, **submitted})
    document = {"request_sha256": digest, "shards": [{}]}

    sim_batch_shard_fingerprint.check_submit_request(
        path, document, {"a": 1, **repeated}
    )

    with pytest.raises(sim.SimError, match="different request"):
        sim_batch_shard_fingerprint.check_submit_request(
            path, document, {"a": 2, **repeated}
        )


def test_repeated_submit_checks_the_request_that_owns_the_loaded_jobs(
    tmp_path, monkeypatch
):
    """A concurrent map replacement cannot vouch for the first map's jobs."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    replacement = tmp_path / "replacement.json"
    request = {"options": {"require_pdk_match": True}}
    pinned = {**request, "models": {"pdk_expect": {"stamp_sha256": _HOST_PIN}}}
    document = {
        "schema_version": 1,
        "fingerprint": "same",
        "hosts": 1,
        "shards": [{"index": 0, "job_id": "old-job", "units_sha256": "aa"}],
        "request_sha256": sim_batch_shards.request_sha256(pinned),
    }
    _write_map(str(path), document)
    _write_map(
        str(replacement),
        {
            **document,
            "shards": [{"index": 0, "job_id": "new-job", "units_sha256": "aa"}],
            "request_sha256": sim_batch_shards.request_sha256(request),
        },
    )

    def open_then_replace(*args, **kwargs):
        handle = open(*args, **kwargs)
        replacement.replace(path)
        return handle

    monkeypatch.setattr(sim_batch_resume_map, "open", open_then_replace, raising=False)
    with pytest.raises(sim.SimError, match="different request"):
        sb.open_shard_manifest(
            str(tmp_path),
            "same",
            1,
            resume=True,
            config=_config(tmp_path),
            submit_only=True,
            request=request,
        )
    assert not replacement.exists()  # the swap happened after the open
