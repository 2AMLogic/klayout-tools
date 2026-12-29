"""What ``klt sim --attach <shard map>`` leaves behind, and which maps it
tolerates (issue #10900): a collect rewrites the map and must keep the PDK
requirement the submit recorded, and the tolerance is for a host's own stamp
only, never an edited request. Split from ``test_sim_batch_pdk_attach.py`` to
stay under the per-file size limit, over the same fake fleet."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_pdk
from klayout_tools import sim_batch as sb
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
)
from test_sim_batch_shard_attach import _states


def _statuses(report: dict) -> list[str]:
    return [corner["status"] for corner in report["corners"]]


def test_attach_can_be_repeated_after_the_host_stamp_was_corrected(
    tmp_path, monkeypatch
):
    """The stamp is corrected before the first attach, so that attach is the
    one that rewrites the map: the rewrite keeps the recorded requirement and
    the same attach collects again."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    manifest = _submit(tmp_path, path)["manifest_path"]
    fingerprint = _map(manifest)["fingerprint"]
    launches = _launches(runner)
    _rewrite_sources(tmp_path, _MATCHING_TREE)

    for _ in range(2):
        assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
        document = _map(manifest)
        assert document["fingerprint"] == fingerprint
        assert document["pdk_requirement"] == _requirement(_OTHER_TREE)
    assert _launches(runner) == launches


def test_a_partial_collect_leaves_the_other_shard_collectable(tmp_path, monkeypatch):
    """``--collect-partial`` while one shard still runs rewrites the map too;
    the later ``--attach`` still reaches that shard through it."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    states = _states(monkeypatch, {submitted["shards"][1]["job_id"]: "running"})

    partial = sim.run_sim(
        path,
        attach_job_id=manifest,
        collect_partial=True,
        artifacts_dir=str(tmp_path / "art"),
    )

    assert _statuses(partial) == ["pass", "error"]
    assert _map(manifest)["pdk_requirement"] == _requirement(_OTHER_TREE)
    states.clear()
    assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]


def _blocking_map(monkeypatch, tmp_path, path) -> str:
    """The map a blocking ``--hosts 2`` run leaves when it cannot collect its
    jobs' outputs (a run that collects everything removes it). It records no
    request digest, so the fingerprint is the only thing an attach checks."""
    fleet = sb._run_subprocess

    def _no_outputs(argv, timeout_s):
        if "--recursive" in argv and any("outputs/" in arg for arg in argv):
            return fake_completed("", returncode=1)
        return fleet(argv, timeout_s)

    with monkeypatch.context() as patch:
        patch.setattr(sb, "_run_subprocess", _no_outputs)
        sim.run_sim(path, hosts=2, artifacts_dir=str(tmp_path / "art"))
    manifest = str(tmp_path / "art" / "batch-shards.json")
    assert "request_sha256" not in _map(manifest)
    return manifest


def _edit_request(path: str, *, pin: str | None, gated: bool) -> None:
    request = json.loads(Path(path).read_text(encoding="utf-8"))
    request["options"] = {"require_pdk_match": True} if gated else {}
    request["models"].pop("pdk_expect", None)
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    Path(path).write_text(json.dumps(request), encoding="utf-8")


@pytest.mark.parametrize(
    ("submitted_pin", "edited_pin", "edited_gated"),
    [
        (_tree_sha(_OTHER_TREE), _WORKER_SHA, True),
        (_tree_sha(_OTHER_TREE), None, False),
        (_tree_sha(_OTHER_TREE), None, True),
        (None, _WORKER_SHA, True),
        (None, None, False),
    ],
    ids=[
        "pin-changed",
        "pin-and-gate-dropped",
        "pin-dropped",
        "pin-added",
        "gate-dropped",
    ],
)
def test_an_edited_requirement_is_refused_for_a_blocking_runs_map(
    tmp_path, monkeypatch, submitted_pin, edited_pin, edited_gated
):
    """A changed pin or gate is an edited request, not a corrected host: the
    map is refused before a shard is read and left as it is."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path, pin=submitted_pin)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    before = Path(manifest).read_bytes()
    _edit_request(path, pin=edited_pin, gated=edited_gated)
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    launches, calls = _launches(runner), len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, path, manifest)

    assert err.value.code == "resume_fingerprint_mismatch"
    assert Path(manifest).read_bytes() == before
    assert _launches(runner) == launches
    assert len(runner.calls) == calls


def test_only_attach_tolerates_a_corrected_host_stamp_on_a_blocking_map(
    tmp_path, monkeypatch
):
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    original = Path(manifest).read_bytes()
    launches = _launches(runner)
    _rewrite_sources(tmp_path, _MATCHING_TREE)

    with pytest.raises(sim.SimError, match="shard map") as err:
        sim.run_sim(path, resume=True, artifacts_dir=str(tmp_path / "art"))

    assert err.value.code == "resume_fingerprint_mismatch"
    assert Path(manifest).read_bytes() == original
    assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
    assert _launches(runner) == launches


@pytest.mark.parametrize("edit", ["variant", "enable-staging", "disable-staging"])
def test_blocking_map_refuses_changes_to_request_pdk_fields(
    tmp_path, monkeypatch, edit
):
    _host(monkeypatch, tmp_path, _MATCHING_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = Path(_request(tmp_path))
    request = json.loads(path.read_text())
    request["options"]["stage_model_inputs"] = edit == "disable-staging"
    path.write_text(json.dumps(request))
    # A gated run can no longer be submitted with staged models (issue
    # #11965), so the map that starts staged is one a client before it wrote:
    # the refusal is lifted for that submission alone, never for the attach.
    with monkeypatch.context() as older_client:
        if edit == "disable-staging":
            older_client.setattr(
                sim_batch_pdk, "refuse_staged_model_inputs", lambda *_, **__: None
            )
        manifest = _blocking_map(monkeypatch, tmp_path, str(path))
    before = Path(manifest).read_bytes()
    calls = len(runner.calls)

    if edit == "variant":
        request["models"]["pdk"] = "gf180mcuD"
    else:
        request["options"]["stage_model_inputs"] = edit == "enable-staging"
    path.write_text(json.dumps(request))

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, str(path), manifest)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert len(runner.calls) == calls
    assert Path(manifest).read_bytes() == before


@pytest.mark.parametrize("blocking", [False, True], ids=["submit-only", "blocking"])
def test_map_records_stamp_captured_for_its_fingerprint(
    tmp_path, monkeypatch, blocking
):
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    open_shard_manifest = sb.open_shard_manifest

    def restamp_then_open(*args, **kwargs):
        _rewrite_sources(tmp_path, _MATCHING_TREE)
        return open_shard_manifest(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sb, "open_shard_manifest", restamp_then_open)
        manifest = (
            _blocking_map(patch, tmp_path, path)
            if blocking
            else _submit(tmp_path, path)["manifest_path"]
        )

    assert _map(manifest)["pdk_requirement"] == _requirement(_OTHER_TREE)
    assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
    assert _launches(runner) == 2


def test_blocking_map_accepts_equivalent_host_stamp_after_pin_is_dropped(
    tmp_path, monkeypatch
):
    _host(monkeypatch, tmp_path, _MATCHING_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path, pin=_WORKER_SHA)
    manifest = _blocking_map(monkeypatch, tmp_path, path)
    _edit_request(path, pin=None, gated=True)

    assert _statuses(_attach(tmp_path, path, manifest)) == ["pass", "pass"]
    assert _launches(runner) == 2
