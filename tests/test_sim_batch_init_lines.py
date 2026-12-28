"""Issue #11270: the resume fingerprint did not always key
``options.ngspice_init``, so a shard map or completion record written before it
did matches a request with or without those lines. Across that upgrade it is
used only when its request digest names the request. Driven through
``run_sim`` against the intercepted batch transport; the old writer is
simulated by dropping the lines from the fingerprint and removing the marker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_batch_complete, sim_checkpoint
from klayout_tools import sim_batch as sb
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch_complete_resume import _Fleet, _mc_request
from test_sim_batch_pdk_attach import (
    _MATCHING_TREE,
    _OTHER_TREE,
    _WORKER_SHA,
    _attach,
    _fake_fleet,
    _host,
    _map,
    _request,
    _requirement,
    _rewrite_sources,
    _write_map,
)
from test_sim_batch_pdk_attach_rewrite import _blocking_map, _statuses

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

LINES = ["set measureprec=3"]


def _set_init_lines(path, lines):
    with open(path, encoding="utf-8") as handle:
        request = json.load(handle)
    options = request.setdefault("options", {})
    options.pop("ngspice_init", None)
    if lines:
        options["ngspice_init"] = lines
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(request, handle)


def _run_as_old_writer(monkeypatch, path, artifacts, name, *, lines, **run):
    """``run_sim`` with ``lines``, leaving artifact ``name`` as the merge base
    did; the request file is left without the lines."""
    current = sim_checkpoint._checkpoint_fingerprint
    _set_init_lines(path, lines)
    with monkeypatch.context() as patched:
        patched.setattr(
            sim_checkpoint,
            "_checkpoint_fingerprint",
            lambda **inputs: current(**{**inputs, "ngspice_init": ()}),
        )
        sim.run_sim(path, artifacts_dir=str(artifacts), **run)
    artifact = artifacts / name
    document = json.loads(artifact.read_text())
    del document[INIT_KEYED]
    artifact.write_text(json.dumps(document))
    _set_init_lines(path, None)
    return artifact


@pytest.mark.parametrize(
    ("lines", "names_request", "reused"),
    [
        (LINES, False, False),  # nothing shows the lines were there
        (LINES, True, False),  # the digest shows they differ
        (None, True, True),  # verified same request
        (None, False, False),  # never had lines, but nothing can show it
    ],
)
def test_completion_record_from_before_init_lines_were_keyed(
    tmp_path, monkeypatch, lines, names_request, reused
):
    fleet = _Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    record = _run_as_old_writer(
        monkeypatch,
        path,
        artifacts,
        sim_batch_complete.COMPLETE_FILENAME,
        lines=lines,
    )
    if not names_request:
        document = json.loads(record.read_text())
        del document["request_sha256"]
        record.write_text(json.dumps(document))
    before = record.read_bytes()
    fleet.uploads.clear()

    if reused:
        again = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
        assert again["status"] == "pass"
    else:
        with pytest.raises(sim.SimError, match="completion record") as exc:
            sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
        assert exc.value.code == sb.BATCH_SHARD_MANIFEST_CODE

    assert fleet.uploads == []
    assert record.read_bytes() == before


@pytest.mark.parametrize("action", ["resume", "attach", "submit-only"])
def test_outstanding_shard_map_from_before_init_lines_were_keyed(
    tmp_path, monkeypatch, action
):
    """A blocking run's map names no request: refused before a shard is
    harvested or submitted, and left as written."""
    fleet = _Fleet(monkeypatch)
    fleet.lose = {6}
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    shard_map = _run_as_old_writer(
        monkeypatch, path, artifacts, sb.BATCH_SHARDS_FILENAME, lines=LINES
    )
    before = shard_map.read_bytes()
    fleet.uploads.clear()
    run = {
        "resume": {"resume": True},
        "attach": {"attach_job_id": str(shard_map)},
        "submit-only": {"submit_only": True},
    }[action]

    with pytest.raises(sim.SimError, match="ngspice_init was fingerprinted") as exc:
        sim.run_sim(path, artifacts_dir=str(artifacts), **run)

    assert exc.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert fleet.uploads == []
    assert shard_map.read_bytes() == before


@pytest.mark.parametrize("action", ["resume", "attach", "submit-only"])
def test_shard_map_naming_the_same_request_stays_usable(tmp_path, monkeypatch, action):
    """A ``--submit-only`` map records its request, which verifies it; rewriting
    it does not claim the fingerprint it was written under keyed the lines."""
    fleet = _Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    request_path = Path(path)
    request = json.loads(request_path.read_text())
    del request["batch"]["max_concurrent_jobs"]
    request_path.write_text(json.dumps(request))
    artifacts = tmp_path / "artifacts"
    shard_map = _run_as_old_writer(
        monkeypatch,
        path,
        artifacts,
        sb.BATCH_SHARDS_FILENAME,
        lines=None,
        submit_only=True,
    )
    digest = json.loads(shard_map.read_text())["request_sha256"]
    fleet.uploads.clear()
    run = {
        "resume": {"resume": True},
        "attach": {"attach_job_id": str(shard_map)},
        "submit-only": {"submit_only": True},
    }[action]

    result = sim.run_sim(path, artifacts_dir=str(artifacts), **run)

    assert fleet.uploads == []
    assert result["status"] == ("submitted" if action == "submit-only" else "pass")
    if shard_map.exists():  # a finished resume drops the map
        document = json.loads(shard_map.read_text())
        assert INIT_KEYED not in document
        assert document["request_sha256"] == digest


def test_corrected_pdk_stamp_only_allows_verified_init_lines(tmp_path, monkeypatch):
    """A corrected host stamp permits collection when the map proves which
    init lines ran, even though the original PDK requirement differs."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    _set_init_lines(path, LINES)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    _rewrite_sources(tmp_path, _MATCHING_TREE)

    assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
    document = _map(manifest)
    assert document["pdk_requirement"] == _requirement(_OTHER_TREE)
    assert document[INIT_KEYED] is True
    calls = len(runner.calls)

    _set_init_lines(path, ["set measureprec=12"])
    with pytest.raises(sim.SimError, match="fingerprint") as changed:
        _attach(tmp_path, path, manifest)
    assert changed.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert _map(manifest) == document

    _set_init_lines(path, LINES)
    del document[INIT_KEYED], document["dispatch_request_sha256"]
    _write_map(manifest, document)
    with pytest.raises(sim.SimError, match="ngspice_init was fingerprinted") as legacy:
        _attach(tmp_path, path, manifest)
    assert legacy.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "`--attach <job id>`" in str(legacy.value)
    assert "delete" not in str(legacy.value)
    assert _map(manifest) == document
    assert len(runner.calls) == calls
