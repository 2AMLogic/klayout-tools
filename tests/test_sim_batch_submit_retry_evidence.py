"""A corner ``--submit-only`` retry keeps what it needs to find and grade the
jobs it reports: a written shard map, the completed run's record until every
upload copy exists, and the identity each worker was given (issue #11253)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_batch_transport
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from test_sim_batch import _write_staged_models
from test_sim_batch_complete_resume import _complete_run
from test_sim_batch_corner_recovery import setup_job

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _unwritable_map(context):
    write = sb._write_batch_receipt

    def refuse_map(path, document):
        if path.endswith(sb.BATCH_SHARDS_FILENAME):
            return False
        return write(path, document)

    context.setattr(sb, "_write_batch_receipt", refuse_map)


def test_an_unwritten_shard_map_launches_nothing(tmp_path, monkeypatch):
    fleet, path, artifacts, _ = _complete_run(tmp_path, monkeypatch)
    record = artifacts / COMPLETE_FILENAME
    before, launches = record.read_bytes(), fleet.launches()
    fleet.uploads.clear()

    def submit():
        return sim.run_sim(
            path,
            artifacts_dir=str(artifacts),
            submit_only=True,
            max_concurrent_jobs=6,
        )

    with monkeypatch.context() as full:
        _unwritable_map(full)
        with pytest.raises(SimError, match="launched nothing") as error:
            submit()
    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches

    receipt = submit()
    assert fleet.launches() == launches + len(receipt["shards"])


def test_a_retry_returns_no_receipt_for_an_unwritten_map(tmp_path, monkeypatch):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=(27, 30, 35, 40), keep=False
    )
    local = str(tmp_path / "client")
    manifest = Path(local, sb.BATCH_SHARDS_FILENAME)

    def submit(split_size):
        return sim.run_sim(
            str(request),
            artifacts_dir=local,
            submit_only=True,
            max_units_per_job=split_size,
            max_concurrent_jobs=2,
        )

    submit(2)
    before = manifest.read_bytes()
    monkeypatch.setattr(
        sb, "job_exists", lambda config, job, **kwargs: job in fleet.contracts
    )
    _unwritable_map(monkeypatch)
    with pytest.raises(SimError, match="could not write the shard map"):
        submit(4)
    assert manifest.read_bytes() == before
    assert len(fleet.argvs_matching("launch", "--apply")) == 2


def test_a_one_job_staging_failure_keeps_the_completed_run(tmp_path, monkeypatch):
    def with_staged_models():
        _write_staged_models(tmp_path)
        path = tmp_path / "req.json"
        request = json.loads(path.read_text())
        request["models"] = {"lib": "models/top.lib"}
        request["corners"] = {"process": ["tt"]}
        request["options"] = {"stage_model_inputs": True}
        path.write_text(json.dumps(request))

    fleet, path, artifacts, _ = _complete_run(
        tmp_path, monkeypatch, prepare=with_staged_models
    )
    record = artifacts / COMPLETE_FILENAME
    before, launches = record.read_bytes(), fleet.launches()
    fleet.uploads.clear()
    model = tmp_path / "models" / "shared.spice"
    original = model.read_bytes()
    materialize = sim_batch_transport.stage_job_inputs

    def remove_before_copy(spec, staging):
        model.unlink()
        return materialize(spec, staging)

    with monkeypatch.context() as moved:
        moved.setattr(sim_batch_transport, "stage_job_inputs", remove_before_copy)
        with pytest.raises(SimError, match="could not stage"):
            sim.run_sim(
                path,
                artifacts_dir=str(artifacts),
                submit_only=True,
                max_units_per_job=30,
                max_concurrent_jobs=1,
            )
    model.write_bytes(original)

    assert record.read_bytes() == before
    assert fleet.uploads == [] and fleet.launches() == launches
    resumed = sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)
    assert resumed["status"] == "pass"
    assert fleet.launches() == launches


def _drop_identities(manifest):
    """The map as a client that recorded no worker identity wrote it."""
    document = json.loads(manifest.read_text())
    for row in document["shards"]:
        del row["corner_recovery"]
    manifest.write_text(json.dumps(document))


@pytest.mark.parametrize("older", [False, True], ids=["recorded", "older-map"])
def test_attach_by_job_id_after_a_split_size_retry(tmp_path, monkeypatch, older):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=(27, 30, 35, 40), keep=False
    )
    local = str(tmp_path / "client")
    manifest = Path(local, sb.BATCH_SHARDS_FILENAME)

    def submit(split_size):
        return sim.run_sim(
            str(request),
            artifacts_dir=local,
            submit_only=True,
            max_units_per_job=split_size,
            max_concurrent_jobs=2,
        )

    first = submit(2)["shards"][0]["job_id"]
    if older:
        _drop_identities(manifest)
    monkeypatch.setattr(
        sb, "job_exists", lambda config, job, **kwargs: job in fleet.contracts
    )
    submit(4)

    report = sim.run_sim(
        str(request), artifacts_dir=local, max_units_per_job=4, attach_job_id=first
    )
    assert [c["status"] for c in report["corners"]] == ["pass", "fail"]


@pytest.mark.parametrize("older", [False, True], ids=["recorded", "older-map"])
@pytest.mark.parametrize("collect", ["attach", "resume"])
def test_submit_retry_of_a_blocking_run_keeps_its_grades(
    tmp_path, monkeypatch, older, collect
):
    fleet, request = setup_job(
        tmp_path, monkeypatch, temps=(27, 30, 35, 40), keep=False
    )
    document = json.loads(request.read_text())
    document["options"]["require_pdk_match"] = False
    request.write_text(json.dumps(document))
    local = str(tmp_path / "client")
    manifest = Path(local, sb.BATCH_SHARDS_FILENAME)

    def run(**kwargs):
        return sim.run_sim(
            str(request),
            artifacts_dir=local,
            max_units_per_job=2,
            max_concurrent_jobs=2,
            **kwargs,
        )

    fleet.interrupt_at = 40
    initial = [c["status"] for c in run()["corners"]]
    assert initial == ["pass", "fail", "pass", "error"]
    jobs = list(fleet.contracts)
    if older:
        _drop_identities(manifest)
    del document["options"]["require_pdk_match"]
    request.write_text(json.dumps(document))
    monkeypatch.setattr(
        sb, "job_exists", lambda config, job, **kwargs: job in fleet.contracts
    )

    retried = run(submit_only=True)
    assert sorted(row["job_id"] for row in retried["shards"]) == sorted(jobs)

    collection = (
        {"attach_job_id": str(manifest)} if collect == "attach" else {"resume": True}
    )
    report = run(**collection)
    statuses = [c["status"] for c in report["corners"]]
    assert statuses[:3] == initial[:3]


def test_identical_staged_copies_share_one_file(tmp_path):
    from klayout_tools.sim_batch_verified_input import share_identical_files

    seen: dict[str, str] = {}
    paths = []
    for index, text in enumerate(["deck", "deck", "other"]):
        root = tmp_path / str(index)
        root.mkdir()
        paths.append(root / "input.spice")
        paths[-1].write_text(text)
        share_identical_files(str(root), seen)

    assert [p.read_text() for p in paths] == ["deck", "deck", "other"]
    assert paths[0].stat().st_ino == paths[1].stat().st_ino
    assert paths[2].stat().st_ino != paths[0].stat().st_ino
    assert sorted(p.name for p in (tmp_path / "1").iterdir()) == ["input.spice"]
