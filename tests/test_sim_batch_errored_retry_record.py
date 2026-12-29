"""``--resume --retry-errored`` and the completion record (issue #11689):
``batch-complete.json`` admits a record the retry re-opened, keeps the
re-opened units outstanding, and is replaced whole once their retry finishes.
Which units the retry re-opens is in test_sim_batch_errored_retry.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import (
    sim_batch_complete,
    sim_batch_complete_identity,
    sim_batch_init_lines,
    sim_batch_record_resume,
)
from klayout_tools import sim_batch_errored_retry as retry
from klayout_tools.sim_checkpoint_file import _Checkpoint
from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_errors import SimError
from test_sim_batch_errored_retry import _checkpoint, _corner, _points


def _record(tmp_path: Path, points: list[CornerPoint], **extra) -> Path:
    corners = [_corner(point.corner_id, "error", "timeout") for point in points]
    document = {
        "schema_version": 1,
        "fingerprint": "fp",
        "units_sha256": sim_batch_complete_identity.units_sha256(points),
        "netlist_sha256": "net",
        "corners": corners,
        **sim_batch_init_lines.MARKER,
        **extra,
    }
    path = tmp_path / "batch-complete.json"
    path.write_text(json.dumps(document))
    return path


def test_load_admits_a_record_a_retry_reopened_and_returns_its_ledger(tmp_path):
    points = _points(3)
    ids = [point.corner_id for point in points]
    path = _record(tmp_path, points, retry_attempts={ids[0]: 1})
    document = json.loads(path.read_text())
    del document["corners"][0]
    path.write_text(json.dumps(document))

    loaded = sim_batch_complete.load(str(path), "fp", points, "net", {})

    assert loaded is not None
    assert list(loaded[0]) == ids[1:]
    assert loaded[6] == {ids[0]: 1}


def test_load_refuses_a_record_missing_a_unit_the_ledger_does_not_name(tmp_path):
    points = _points(3)
    path = _record(tmp_path, points)
    document = json.loads(path.read_text())
    del document["corners"][1]
    path.write_text(json.dumps(document))

    with pytest.raises(SimError, match="written for different units") as err:
        sim_batch_complete.load(str(path), "fp", points, "net", {})
    assert err.value.code == "resume_fingerprint_mismatch"


def test_record_lacks_units(tmp_path):
    points = _points(2)
    assert retry.record_lacks_units(str(tmp_path / "none.json"), {"a"}) is False
    path = _record(tmp_path, points)
    units = {point.corner_id for point in points}
    assert retry.record_lacks_units(str(path), units) is False
    assert retry.record_lacks_units(str(path), units | {"other"}) is True
    path.write_text("{")
    assert retry.record_lacks_units(str(path), units) is False


def test_finish_replaces_a_reopened_record_with_the_whole_result(tmp_path):
    points = _points(2)
    ids = [point.corner_id for point in points]
    path = _record(tmp_path, points, retry_attempts={ids[1]: 1})
    document = json.loads(path.read_text())
    del document["corners"][1]
    path.write_text(json.dumps(document))
    checkpoint = _checkpoint(tmp_path, {ids[1]: 1})
    checkpoint.worker_models_lib = {ids[0]: "sha-old", ids[1]: "sha-new"}
    corners = [_corner(ids[0], "error", "sim_failed"), _corner(ids[1], "pass")]

    assert sim_batch_complete.finish(
        str(tmp_path),
        lambda: "fp",
        points,
        corners,
        "46",
        "net",
        backend="batch",
        request={},
        checkpoint=checkpoint,
        resume_subset=True,
        attach_job_id=None,
        outstanding=0,
    )

    written = json.loads(path.read_text())
    assert [corner["status"] for corner in written["corners"]] == ["error", "pass"]
    assert written["retry_attempts"] == {ids[1]: 1}
    assert written["worker_models_lib_sha256"] == {
        ids[0]: "sha-old",
        ids[1]: "sha-new",
    }


def test_finish_keeps_a_record_that_covers_the_sweep(tmp_path):
    points = _points(2)
    path = _record(tmp_path, points)
    before = path.read_bytes()
    checkpoint = _checkpoint(tmp_path)

    assert sim_batch_complete.finish(
        str(tmp_path),
        lambda: "fp",
        points,
        [_corner(point.corner_id, "pass") for point in points],
        "46",
        "net",
        backend="batch",
        request={},
        checkpoint=checkpoint,
        resume_subset=True,
        attach_job_id=None,
        outstanding=0,
    )
    assert path.read_bytes() == before


def test_carry_keeps_a_reopened_records_jobs_ahead_of_the_harvest():
    record = sim_batch_record_resume.ReusedRecord("46", {"job_id": "old"}, {}, 1)
    version, environment, history = sim_batch_record_resume.carry(
        record, "47", {"fleet": [{"job_id": "new"}]}
    )
    assert version == "47"
    assert environment["fleet"] == [{"job_id": "old"}, {"job_id": "new"}]
    assert history == record

    sharded = sim_batch_record_resume.ReusedRecord(
        "46", {"fleet": [{"job_id": "a"}, {"job_id": "b"}]}, {}, 1
    )
    assert sim_batch_record_resume.carry(sharded, None, None) == (
        "46",
        {"fleet": [{"job_id": "a"}, {"job_id": "b"}]},
        sharded,
    )
    assert sim_batch_record_resume.carry(None, "47", {"job_id": "x"}) == (
        "47",
        {"job_id": "x"},
        None,
    )


@pytest.mark.parametrize("attempt", [0, 1], ids=["before-retry", "after-retry"])
def test_reopened_record_uses_only_results_from_the_same_retry(tmp_path, attempt):
    points = _points(2)
    unit, other = (point.corner_id for point in points)
    _record(
        tmp_path, points, corners=[_corner(other, "pass")], retry_attempts={unit: 1}
    )
    checkpoint = _checkpoint(tmp_path, {unit: 1} if attempt else {})
    checkpoint.completed[unit] = _corner(unit, "error", "timeout")
    checkpoint.worker_models_lib[unit] = "a" * 64
    checkpoint.worker_ngspice_init[unit] = {"source": "none"}
    reused = dict(checkpoint.completed)

    sim_batch_record_resume.reuse_record(
        str(tmp_path),
        checkpoint,
        points,
        "net",
        reused,
        {"request": {}, "timeout_s": 60.0},
        retry_errored=True,
    )

    assert (unit in reused) == bool(attempt)
    assert (unit in checkpoint.completed) == bool(attempt)
    assert (unit in checkpoint.worker_models_lib) == bool(attempt)
    assert (unit in checkpoint.worker_ngspice_init) == bool(attempt)
    assert other in reused
    assert checkpoint.retried_units == {unit: 1}


def test_single_job_record_keeps_its_job_in_the_retried_fleet():
    from klayout_tools.sim_batch_resume_map import merge_resume_environment

    old = {"job_id": "original"}
    new = {"job_id": "retry"}
    assert merge_resume_environment(old, new) == {"fleet": [old, new]}


def test_reuse_or_harvest_keeps_a_reopened_record_outstanding_with_its_jobs(
    tmp_path, capsys
):
    """A record ``--retry-errored`` re-opened supplies the units it still
    covers, leaves the others outstanding (nothing harvested, no map) and
    keeps its job ahead of what the dispatch will add."""
    points = _points(3)
    ids = [point.corner_id for point in points]
    path = _record(
        tmp_path, points, retry_attempts={ids[1]: 1}, remote={"job_id": "old"}
    )
    document = json.loads(path.read_text())
    del document["corners"][1]
    path.write_text(json.dumps(document))
    checkpoint = _Checkpoint(str(tmp_path / "checkpoint.json"), "fp")
    pre_completed: dict = {}

    assert sim_batch_complete.reuse_or_harvest(
        resume=True,
        backend="batch",
        checkpoint=checkpoint,
        dry_run=False,
        submit_only=False,
        attach_job_id=None,
        artifacts_dir=str(tmp_path),
        corner_points=points,
        pre_completed=pre_completed,
        netlist_sha="net",
        request={},
        netlist_path="body.spice",
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        measurements_spec=[],
        request_dir=None,
    ) == (
        None,
        {"job_id": "old", "fleet": [{"job_id": "old"}]},
        sim_batch_record_resume.ReusedRecord(None, {"job_id": "old"}, None, 1),
    )

    assert list(pre_completed) == [ids[0], ids[2]]
    assert checkpoint.retried_units == {ids[1]: 1}
    err = capsys.readouterr().err
    assert "reused 2 of 3 unit(s)" in err
    assert "1 re-opened or skipped unit(s) stay outstanding" in err


def test_reopen_keeps_worker_evidence_only_for_the_reports_it_keeps(tmp_path):
    points = _points(2)
    ids = [point.corner_id for point in points]
    block = {"source": "none"}
    _record(
        tmp_path,
        points,
        worker_models_lib_sha256=dict.fromkeys(ids, "a" * 64),
        worker_ngspice_init={"observations": [block], "corners": dict.fromkeys(ids, 0)},
    )
    checkpoint = _checkpoint(tmp_path)
    checkpoint.worker_models_lib = dict.fromkeys(ids, "a" * 64)
    checkpoint.worker_ngspice_init = dict.fromkeys(ids, block)
    pre_completed = {
        ids[0]: _corner(ids[0], "error", "timeout"),
        ids[1]: _corner(ids[1], "pass"),
    }
    checkpoint.completed = dict(pre_completed)

    assert retry.reopen(True, False, pre_completed, checkpoint, points) == [ids[0]]

    assert list(checkpoint.worker_ngspice_init) == [ids[1]]
    for name in ("batch-complete.json", "checkpoint.json"):
        document = json.loads((tmp_path / name).read_text())
        assert list(document["worker_models_lib_sha256"]) == [ids[1]], name
        assert list(document["worker_ngspice_init"]["corners"]) == [ids[1]], name
        assert document["retry_attempts"] == {ids[0]: 1}, name
