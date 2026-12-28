"""Attaching one shard of a sharded ``--submit-only`` by its job id keeps the
shard map its siblings are collected through (issue #10913); a sibling of
test_sim_batch_shard_attach.py, which is at the file-size limit."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_complete as sbc
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)

_PIN = "a" * 64  # the stamp `require_pdk_match` expects
_OTHER = "b" * 64
_CORNER_IDS = [f"tt_1.800_{temp}" for temp in range(4)]


def _fleet(monkeypatch, *, shard_stamps=None):
    """``_split_runner``'s fake fleet, answering each shard's first unit
    (its temperature) with the worker PDK stamp ``shard_stamps`` maps it to.
    Returns the runner, for the launches it saw."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    pdk = json.loads(_capture())["pdk"]
    inner = sb._run_subprocess

    def _register(argv, timeout_s):
        captured = uploaded_request_of(argv)
        result = inner(argv, timeout_s)
        if captured is not None and shard_stamps is not None:
            document, job_id = captured
            first = int(document["_explicit_points"][0]["temperature_c"])
            runner.outputs_by_job[job_id]["worker_environment.json"] = _capture(
                pdk={**pdk, "stamp_sha256": shard_stamps[first]}
            )
        return result

    monkeypatch.setattr(sb, "_run_subprocess", _register)
    return runner


def _request(tmp_path, *, gated=False):
    """Four corners; ``gated``: ``options.require_pdk_match`` against a pin
    the first shard's worker does not report, so its units are withheld."""
    _write_body(tmp_path)
    request = _batch_request(tmp_path, corners={"temperature_c": [0, 1, 2, 3]})
    if gated:
        request["options"] = {"require_pdk_match": True}
        request["models"]["pdk_expect"] = {"stamp_sha256": _PIN}
    return str(_write_request(tmp_path, request))


def _submit(tmp_path, monkeypatch, *, gated=False):
    """A ``--submit-only --hosts 2`` run: ``(runner, request path, payload,
    the submit's artifacts dir)``."""
    runner = _fleet(monkeypatch, shard_stamps={0: _OTHER, 2: _PIN} if gated else None)
    path = _request(tmp_path, gated=gated)
    out = str(tmp_path / "artifacts")
    payload = sim.run_sim(path, submit_only=True, hosts=2, artifacts_dir=out)
    return runner, path, payload, out


def _jobs(manifest_path):
    """The job ids the shard map lists, in shard order."""
    with open(manifest_path, encoding="utf-8") as handle:
        return [shard["job_id"] for shard in json.load(handle)["shards"]]


def test_attach_one_shard_by_job_id_keeps_the_map(tmp_path, monkeypatch):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)
    launches = len(runner.argvs_matching("launch"))
    assert len(jobs) == 2

    report = sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS[:2]
    assert {c["job_id"] for c in report["corners"]} == {jobs[0]}
    assert len(runner.argvs_matching("launch")) == launches
    assert _jobs(manifest) == jobs  # the sibling shard is still collectible
    assert not os.path.exists(sbc.record_path(out))


@pytest.mark.parametrize(
    "damage", ["corrupt-units", "bad-legacy-digest", "bad-legacy-hosts"]
)
def test_bare_attach_refuses_a_shard_with_unverifiable_units(
    tmp_path, monkeypatch, damage
):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = Path(payload["manifest_path"])
    document = json.loads(manifest.read_text())
    entry = document["shards"][0]
    if damage == "corrupt-units":
        entry["units"] = document["shards"][1]["units"]
    else:
        entry.pop("units")
        if damage == "bad-legacy-digest":
            entry["units_sha256"] = "bad-digest"
        else:
            document["hosts"] = "invalid"
    manifest.write_text(json.dumps(document))
    calls = len(runner.calls)

    with pytest.raises(sim.SimError, match="cannot recover the shard's units") as error:
        sim.run_sim(path, attach_job_id=entry["job_id"], artifacts_dir=out)

    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert len(runner.calls) == calls


def test_map_attach_after_a_one_shard_attach_collects_both_and_launches_nothing(
    tmp_path, monkeypatch
):
    runner, path, payload, out = _submit(tmp_path, monkeypatch)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)
    sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)
    launches = len(runner.argvs_matching("launch"))

    report = sim.run_sim(path, attach_job_id=manifest, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert [
        shard["job_id"] for shard in report["environment"]["remote"]["fleet"]
    ] == jobs
    assert len(runner.argvs_matching("launch")) == launches


def test_a_shard_withheld_by_require_pdk_match_keeps_the_map(tmp_path, monkeypatch):
    _, path, payload, out = _submit(tmp_path, monkeypatch, gated=True)
    manifest = payload["manifest_path"]
    jobs = _jobs(manifest)

    report = sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=out)

    assert [c["status"] for c in report["corners"]] == ["error", "error"]
    assert {d["code"] for c in report["corners"] for d in c["diagnostics"]} == {
        "pdk_stamp_mismatch"
    }
    assert _jobs(manifest) == jobs
    assert not os.path.exists(sbc.record_path(out))


def test_unsharded_attach_by_job_id_is_unchanged(tmp_path, monkeypatch):
    """No map lists the job: the attach writes no completion record and
    leaves the submit receipt, as before."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=tuple(_CORNER_IDS))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    path = _request(tmp_path)
    out = str(tmp_path / "artifacts")
    submitted = sim.run_sim(path, submit_only=True, artifacts_dir=out)
    assert "sharded" not in submitted

    report = sim.run_sim(path, attach_job_id=submitted["job_id"], artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert sorted(os.listdir(out)) == [sb.BATCH_RECEIPT_FILENAME]


def test_finished_blocking_sharded_run_is_unchanged(tmp_path, monkeypatch):
    """A sharded run that collected every shard still replaces its map with
    the completion record."""
    _fleet(monkeypatch)
    path = _request(tmp_path)
    out = str(tmp_path / "artifacts")

    report = sim.run_sim(path, hosts=2, artifacts_dir=out)

    assert [c["corner_id"] for c in report["corners"]] == _CORNER_IDS
    assert os.path.isfile(sbc.record_path(out))
    assert not os.path.exists(os.path.join(out, sb.BATCH_SHARDS_FILENAME))
