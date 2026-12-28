"""``--submit-only`` with client-side ``--hosts N`` sharding (issue #5281)."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_shards as sbs
from klayout_tools.sim_batch_resume_receipt import runs_units_of
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch import (
    _batch_request,
    _ceiling_request,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)


def test_submit_only_client_hosts_shards_the_submit(tmp_path, monkeypatch):
    """Issue #5281: ``hosts=3`` submits 3 shard jobs and writes the shard map."""
    runner, shard_sizes = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)

    payload = sba.submit_only(
        request=_ceiling_request(tmp_path),
        corner_points=_corner_points(10),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-async",
        hosts=3,
    )

    assert payload["sharded"] is True
    assert len(payload["shards"]) == 3
    assert sorted(shard_sizes) == [3, 3, 4]
    assert len(runner.argvs_matching("launch", "--apply")) == 3
    document = json.loads(open(payload["manifest_path"]).read())
    assert document["hosts"] == 3


@pytest.mark.parametrize("legacy_map", [False, True], ids=["current", "legacy"])
def test_attach_collects_both_shards_after_omitting_cap_only_batch(
    tmp_path, monkeypatch, legacy_map
):
    runner, sizes = _split_runner(monkeypatch)
    request = _batch_request(
        tmp_path, remote={"hosts": 2}, corners={"temperature_c": [25, 27]}
    )
    fleet = request.pop("batch")
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, fleet["provision_script_path"])
    monkeypatch.setenv("KLT_BATCH_JOB_BUCKET", fleet["bucket"])
    _write_body(tmp_path)
    path = _write_request(
        tmp_path, {**request, "batch": {"capacity_backoff_cap_s": 60}}
    )
    artifacts = str(tmp_path / "out")
    submitted = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)
    assert sizes == [1, 1]
    job_ids = [shard["job_id"] for shard in submitted["shards"]]
    map_path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    if legacy_map:
        # Older maps kept the empty block and used the digest to vouch for
        # init lines before the fingerprint included them.
        document = json.loads(map_path.read_text())
        del document[INIT_KEYED]
        document["request_sha256"] = sbs.legacy_request_sha256({**request, "batch": {}})
        map_path.write_text(json.dumps(document))

    _write_request(tmp_path, request)
    runner.calls.clear()
    report = sim.run_sim(
        str(path), artifacts_dir=artifacts, attach_job_id=str(map_path)
    )

    assert report["environment"]["remote"]["job_ids"] == job_ids
    assert [corner["status"] for corner in report["corners"]] == ["pass", "pass"]
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize("hosts", [1, 2])
def test_attach_after_upgrade_with_unchanged_request(tmp_path, monkeypatch, hosts):
    if hosts == 1:
        runner = _FakeRunner()
        _install_fake_batch_transport(monkeypatch, runner=runner)
        runner.default = fake_completed(_status("done"))
        runner.outputs = {"report.json": _sim_report(["tt_1.800_25", "tt_1.800_27"])}
    else:
        runner, _ = _split_runner(monkeypatch)
    request = _batch_request(
        tmp_path, remote={"hosts": hosts}, corners={"temperature_c": [25, 27]}
    )
    request["batch"].update(capacity_wait_s=1800, capacity_backoff_cap_s=60)
    _write_body(tmp_path)
    path = _write_request(tmp_path, request)
    artifacts = str(tmp_path / "out")

    # Reproduce the pre-#11352 writer, which treated the cap as an unknown key.
    with monkeypatch.context() as writer:
        writer.setattr(
            sbs,
            "_SUBMISSION_ONLY_BATCH_FIELDS",
            ("capacity_wait_s", "max_concurrent_jobs"),
        )
        submitted = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)
    assert submitted["request_sha256"] != sbs.request_sha256(request)
    if hosts == 1:
        target = submitted["job_id"]
        receipt = json.loads((tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME).read_text())
        assert runs_units_of(receipt, request)
    else:
        target = submitted["manifest_path"]
    runner.calls.clear()
    report = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=target)
    assert [corner["status"] for corner in report["corners"]] == ["pass", "pass"]
    assert not runner.argvs_matching("launch")

    changed = {**request, "analysis": {"kind": "tran", "args": "1n 2u"}}
    if hosts == 1:
        assert not runs_units_of(receipt, changed)
    _write_request(tmp_path, changed)
    with pytest.raises(sim.SimError) as error:
        sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=target)
    assert error.value.code == "resume_fingerprint_mismatch"
