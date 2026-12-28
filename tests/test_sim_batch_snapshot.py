"""Input and receipt changes across single-job submission and collection (#8400)."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import uploaded_input_bytes, uploaded_request_of
from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_netlist import BatchNetlist
from test_sim_batch_receipt_closure import (
    MISMATCH,
    VOUT,
    _collections,
    _divider,
    _receipt,
    _runner_report,
    _source,
    _staged,
    _submitted_job,
)
from test_sim_resume_include_closure import _vout


@pytest.mark.parametrize("start, during_poll", [(900, 1000), (1000, 900)])
def test_attach_uses_the_inputs_captured_before_polling(
    tmp_path, monkeypatch, start, during_poll
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, nested=True)
    job = _submitted_job(runner, path, artifacts)
    leaf = tmp_path / "sub/load.inc"
    leaf.write_text(f"R2 out 0 {start}\n")
    poll = sb._poll_status_interruptibly

    def edit_then_poll(*args, **kwargs):
        leaf.write_text(f"R2 out 0 {during_poll}\n")
        return poll(*args, **kwargs)

    monkeypatch.setattr(sb, "_poll_status_interruptibly", edit_then_poll)
    kwargs = dict(artifacts_dir=str(tmp_path / "fresh"), attach_job_id=job)
    if start == 900:
        with pytest.raises(sim.SimError) as error:
            sim.run_sim(str(path), **kwargs)
        assert error.value.code == MISMATCH
    else:
        env = sim.run_sim(str(path), **kwargs)["environment"]
        assert [e["sha256"] for e in env["netlist_closure"]] == _source(
            1000, nested=True
        )
        assert env["remote"]["netlist_closure_verified_by"] == "worker"
    assert _collections(runner) == 1
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize("client_ohms", [900, 1000])
def test_worker_closure_is_checked_without_separate_deck_digest(
    tmp_path, monkeypatch, client_ohms
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, nested=True)
    job = _submitted_job(runner, path, artifacts)
    (tmp_path / "sub/load.inc").write_text(f"R2 out 0 {client_ohms}\n")
    worker = json.loads(runner.outputs["report.json"])
    del worker["environment"]["netlist_sha256"]
    runner.outputs["report.json"] = json.dumps(worker)
    kwargs = dict(artifacts_dir=str(tmp_path / "fresh"), attach_job_id=job)
    if client_ohms == 900:
        with pytest.raises(sim.SimError) as error:
            sim.run_sim(str(path), **kwargs)
        assert error.value.code == MISMATCH
    else:
        env = sim.run_sim(str(path), **kwargs)["environment"]
        assert env["remote"]["netlist_closure_verified_by"] == "worker"
    assert _collections(runner) == 1
    assert not runner.argvs_matching("launch")


@pytest.mark.parametrize("submit_only", [False, True])
def test_materialized_bytes_and_receipt_share_the_source_snapshot(
    tmp_path, monkeypatch, submit_only
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, nested=True)
    leaf = tmp_path / "sub/load.inc"
    leaf.write_text("R2 out 0 900\n")
    runner.outputs = {"report.json": _runner_report(900, _staged(900))}
    materialize = sb.BatchJobInput.materialize
    uploaded = {}

    def edit_then_materialize(item, root):
        if item.name == "load.inc":
            leaf.write_text("R2 out 0 1000\n")
        materialize(item, root)
        uploaded[item.name] = (Path(root) / item.name).read_bytes()

    monkeypatch.setattr(sb.BatchJobInput, "materialize", edit_then_materialize)
    sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=submit_only)

    assert uploaded["load.inc"] == b"R2 out 0 900\n"
    assert uploaded["parts.inc"] == b'.include "load.inc"\n'
    assert _receipt(artifacts)["netlist_closure"] == [
        {"sha256": digest} for digest in _source(900, nested=True)[1:]
    ]


@pytest.mark.parametrize("legacy", [True, False])
def test_resume_carries_evidence_from_the_receipt_that_selected_the_job(
    tmp_path, monkeypatch, legacy
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    runner.outputs = {"report.json": _runner_report(1000, _staged(1000), closure=False)}
    sim.run_sim(str(path), artifacts_dir=artifacts)
    receipt_path = Path(artifacts) / sb.BATCH_RECEIPT_FILENAME
    written = _receipt(artifacts)
    old = {k: v for k, v in written.items() if k != "netlist_closure"}
    receipt_path.write_text(json.dumps(old if legacy else written))
    collect = sb.collect_outputs

    def replace_receipt(*args, **kwargs):
        replacement = written if legacy else old
        receipt_path.write_text(json.dumps({**replacement, "job_id": "another-job"}))
        return collect(*args, **kwargs)

    monkeypatch.setattr(sb, "collect_outputs", replace_receipt)
    runner.calls.clear()
    env = sim.run_sim(str(path), artifacts_dir=artifacts, resume=True)["environment"]
    assert env["netlist_closure_scope"] == (
        "client-at-collection" if legacy else "staged"
    )
    assert env["remote"].get("netlist_closure_verified_by") == (
        None if legacy else "receipt"
    )
    assert _collections(runner) == 1
    assert not runner.argvs_matching("launch")


def test_captured_netlist_keeps_raw_bytes_and_reserves_names_for_model_files(tmp_path):
    deck = tmp_path / "body.spice"
    deck.write_bytes(b'.include "from-deck/shared.lib"\r\n')
    source = tmp_path / "from-deck/shared.lib"
    source.parent.mkdir()
    raw = b"* non-UTF-8 comment: \xb5\r\nR2 out 0 900\r\n"
    source.write_bytes(raw)
    (tmp_path / "shared.lib").write_text(".lib tt\n.endl tt\n")
    request = {"models": {"lib": "shared.lib"}, "options": {"stage_model_inputs": True}}
    captured = BatchNetlist.capture(request, str(deck))
    source.unlink()
    deck.unlink()

    spec = sb._build_batch_job_spec(
        request,
        str(deck),
        corner_count=1,
        timeout_s=10,
        request_dir=str(tmp_path),
        captured_netlist=captured.require_staged(),
    )
    output = tmp_path / "inputs"
    for item in spec.inputs:
        item.materialize(str(output))

    assert (output / "netlist.cir").read_bytes() == b'.include "shared.lib"\r\n'
    assert (output / "shared.lib").read_bytes() == raw
    worker_request = json.loads((output / "request.json").read_bytes())
    model_name = worker_request["models"]["lib"]
    assert model_name != "shared.lib"
    assert (output / model_name).read_bytes() == (tmp_path / "shared.lib").read_bytes()


def test_receipt_key_keeps_a_rewritten_pdk_lib_outside_the_include_key(
    tmp_path, monkeypatch
):
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    deck = tmp_path / "body.spice"
    deck.write_text(f'.lib "{pdk}/device.lib" tt\n')
    captured = BatchNetlist.capture({}, str(deck))

    assert captured.closure["netlist_closure"][-1]["target"] == "$PDK_ROOT/device.lib"
    assert (
        captured.closure_key()
        == sim_checkpoint.netlist_closure_key({}, str(deck))
        == []
    )


def _sharded_divider(tmp_path, monkeypatch, split):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, nested=True)
    request = json.loads(path.read_text())
    if split == "ceiling":
        request["batch"]["max_units_per_job"] = 2
    else:
        request["remote"] = {"hosts": 2}
    path.write_text(json.dumps(request))
    return runner, path, artifacts


@pytest.mark.parametrize("split", ["ceiling", "hosts"])
@pytest.mark.parametrize("client_ohms", [1000, 900], ids=["unchanged", "edited"])
@pytest.mark.parametrize("attach", [False, True], ids=["fresh", "attach"])
def test_sharded_run_reports_its_own_captured_closure(
    tmp_path, monkeypatch, client_ohms, attach, split
):
    runner, path, artifacts = _sharded_divider(tmp_path, monkeypatch, split)

    # Issue #8947: a fresh shard ships the bytes `run_sim` captured for this
    # report, not the leaf as it reads at dispatch; an attached shard what
    # the earlier submit uploaded (the unedited 1 kOhm divider).
    ran_ohms = 1000 if attach else client_ohms

    def supply_shard_report(argv, timeout_s):
        uploaded = uploaded_request_of(argv)
        if uploaded is not None:
            document, job_id = uploaded
            staged = uploaded_input_bytes(argv)
            assert staged["load.inc"] == f"R2 out 0 {ran_ohms}\n".encode()
            supplies = {p["supply_v"]["vdd"] for p in document["_explicit_points"]}
            worker = json.loads(_runner_report(ran_ohms, _staged(ran_ohms)))
            worker["corners"] = [
                c for c in worker["corners"] if c["supply_v"]["vdd"] in supplies
            ]
            worker["corner_count"] = worker["passed"] = len(supplies)
            runner.outputs_by_job[job_id] = {"report.json": json.dumps(worker)}
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", supply_shard_report)
    manifest = None
    if attach:
        submission = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)
        assert len(submission["shards"]) == 2
        manifest = submission["manifest_path"]

    leaf = tmp_path / "sub/load.inc"
    leaf.write_text(f"R2 out 0 {client_ohms}\n")

    def edit_before(real):
        """Restore the leaf on disk just before the dispatch -- after
        `run_sim` captured this report's snapshot."""

        def after_edit(*args, **kwargs):
            leaf.write_text("R2 out 0 1000\n")
            return real(*args, **kwargs)

        return after_edit

    # A ceiling split and every attach go through the backend entry; explicit
    # hosts dispatch the fleet from `run_sim` itself.
    monkeypatch.setitem(sim._BACKENDS, "batch", edit_before(sim._BACKENDS["batch"]))
    monkeypatch.setattr(sim, "_run_batch_fleet", edit_before(sim._run_batch_fleet))
    runner.calls.clear()
    if attach and client_ohms != 1000:
        # This attach captured a different circuit from the one in the map.
        with pytest.raises(sim.SimError) as error:
            sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=manifest)
        assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
        assert runner.calls == []
        return
    result = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=manifest)
    # The 900 Ohm divider's first corner misses the 0.49 V limit: a run of
    # the edited snapshot fails where one of the 1 kOhm divider passes.
    assert result["status"] == ("pass" if ran_ohms == 1000 else "fail")
    assert _vout(result) == list(VOUT[ran_ohms])
    env = result["environment"]
    assert _collections(runner) == 2
    assert len(runner.argvs_matching("launch")) == (0 if attach else 2)
    assert [e["sha256"] for e in env["netlist_closure"]] == _source(
        client_ohms, nested=True
    )
    assert len(env["remote"]["fleet"]) == 2
    for job in env["remote"]["fleet"]:
        assert job["netlist_closure_verified_by"] == "worker"
        assert job["runner_netlist_closure"][-1]["sha256"] == _staged(ran_ohms)[-1]
    if attach:
        assert env["netlist_closure_scope"] == "client-at-collection"
    else:
        assert "netlist_closure_scope" not in env


@pytest.mark.parametrize("split", ["ceiling", "hosts"])
@pytest.mark.parametrize(
    "source_name, staged_name, resistance",
    [
        ("body.spice", "netlist.cir", b"1k"),
        ("sub/load.inc", "load.inc", b"1000"),
    ],
)
@pytest.mark.parametrize("submit_only", [True, False], ids=["submit-only", "blocking"])
def test_shard_map_matches_uploaded_snapshot_on_retry(
    tmp_path, monkeypatch, split, source_name, staged_name, resistance, submit_only
):
    """Both jobs and their map identify the circuit captured before the edit."""
    runner, path, artifacts = _sharded_divider(tmp_path, monkeypatch, split)
    source = tmp_path / source_name
    original = source.read_bytes()
    uploaded = {}
    capture = BatchNetlist.capture

    def capture_then_edit(*args, **kwargs):
        snapshot = capture(*args, **kwargs)
        source.write_bytes(original.replace(resistance, b"900"))
        return snapshot

    def record_upload(argv, timeout_s):
        job = uploaded_request_of(argv)
        if job is not None:
            _, job_id = job
            uploaded[job_id] = uploaded_input_bytes(argv)[staged_name]
        return runner(argv, timeout_s)

    def stop_polling(*args, **kwargs):
        raise sb.BatchPollTimeout("client stopped polling", last_state="running")

    with monkeypatch.context() as first:
        first.setattr(BatchNetlist, "capture", capture_then_edit)
        first.setattr(sb, "_run_subprocess", record_upload)
        first.setattr(sb, "_poll_status_interruptibly", stop_polling)
        sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=submit_only)

    assert len(uploaded) == 2
    assert set(uploaded.values()) == {original}
    manifest = Path(artifacts) / sb.BATCH_SHARDS_FILENAME
    recorded = manifest.read_bytes()
    runner.calls.clear()
    with pytest.raises(sim.SimError, match="different request") as error:
        sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)
    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert manifest.read_bytes() == recorded
    assert runner.calls == []

    source.write_bytes(original)
    retry = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)
    assert {shard["job_id"] for shard in retry["shards"]} == uploaded.keys()
    assert runner.calls == []
