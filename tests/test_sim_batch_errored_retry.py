"""``--resume --retry-errored`` on the ``batch`` backend (issue #11689): which
units it re-opens, the ledger that bounds it, and the completion record it
admits and replaces. The same retry end to end lives in
test_sim_batch_errored_retry_run.py."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from klayout_tools import (
    sim_batch_complete,
    sim_batch_complete_identity,
    sim_batch_init_lines,
    sim_batch_record_resume,
)
from klayout_tools import sim_batch_errored_retry as retry
from klayout_tools.sim_checkpoint_file import _Checkpoint, _load_checkpoint
from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_errors import SimError


def _corner(unit: str, status: str = "error", *codes: str) -> dict:
    return {
        "corner_id": unit,
        "status": status,
        "diagnostics": [{"code": code, "severity": "error"} for code in codes],
    }


def _points(count: int) -> list[CornerPoint]:
    return [CornerPoint("tt", {"vdd": 1.8}, 27.0 + index) for index in range(count)]


def _completed(*corners: dict) -> dict[str, dict]:
    return {corner["corner_id"]: corner for corner in corners}


def _checkpoint(tmp_path: Path, attempts: dict[str, int] | None = None) -> _Checkpoint:
    checkpoint = _Checkpoint(str(tmp_path / "checkpoint.json"), "fp")
    checkpoint.request_sha256 = "req"
    checkpoint.retried_units = dict(attempts or {})
    return checkpoint


@pytest.mark.parametrize(
    ("corner", "expected"),
    [
        (_corner("a", "error", "timeout"), True),
        (_corner("a", "error", "timeout", "measurement"), True),
        (_corner("a", "error", "sim_failed"), True),
        (_corner("a", "pass"), False),
        (_corner("a", "fail"), False),
        (_corner("a", "inconclusive", "singular_matrix"), False),
        (_corner("a", "error", "lost_shard"), False),
        (_corner("a", "error", "batch_job_failed"), False),
        (_corner("a", "error", "budget_exceeded"), False),
        ({"corner_id": "a", "status": "error"}, True),
        ({"corner_id": "a"}, False),
        ({"corner_id": "a", "diagnostics": []}, False),
    ],
)
def test_ran_and_errored_covers_a_timeout_and_nothing_that_never_ran(corner, expected):
    assert retry.ran_and_errored(corner) is expected


def test_errored_ids_keeps_order_and_skips_other_statuses():
    corners = [
        _corner("a", "pass"),
        _corner("b", "error", "timeout"),
        _corner("c", "fail"),
    ]
    assert retry.errored_ids(corners) == ["b"]


def test_note_collected_names_job_units_and_count(capsys):
    ids = [f"tt_1.800_{index}" for index in range(6)]
    corners = [_corner(unit, "error", "timeout") for unit in ids]
    corners += [_corner("ok", "pass"), _corner("lost", "error", "lost_shard")]

    assert retry.note_collected("klt-sim-job", corners) == 6

    err = capsys.readouterr().err
    assert err.count("\n") == 1
    line = err.strip()
    assert line.startswith("klt sim: batch job klt-sim-job returned 6 corners (")
    assert "tt_1.800_0, tt_1.800_1, tt_1.800_2, tt_1.800_3, ... (+2 more)" in line
    assert "that ran and errored" in line
    assert "a plain --resume reuses them as they are" in line
    assert "--retry-errored" in line


def test_note_collected_is_silent_without_errored_units(capsys):
    assert retry.note_collected("klt-sim-job", [_corner("a", "pass")]) == 0
    assert retry.note_collected("klt-sim-job", []) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ({}, {}),
        ({"retry_attempts": "many"}, {}),
        ({"retry_attempts": {"a": 1, "b": 2}}, {"a": 1, "b": 2}),
        ({"retry_attempts": {"a": True, "b": 0, "c": -1, "d": "1", "e": 2}}, {"e": 2}),
        (None, {}),
    ],
)
def test_attempts_in_reads_only_positive_integer_counts(document, expected):
    assert retry.attempts_in(document) == expected


def test_covers_admits_only_units_the_ledger_reopened():
    units = {"a", "b", "c"}
    assert retry.covers(units, units, {})
    assert retry.covers({"a", "b"}, units, {"c": 1})
    assert not retry.covers({"a", "b"}, units, {})
    assert not retry.covers({"a", "b", "d"}, units, {"c": 1})


def test_checkpoint_keeps_the_ledger_across_flush_load_and_clear(tmp_path):
    path = tmp_path / "checkpoint.json"
    checkpoint = _Checkpoint(str(path), "fp")
    checkpoint.record("a", _corner("a"), "46")
    assert "retry_attempts" not in json.loads(path.read_text())

    checkpoint.retried_units = {"b": 1}
    checkpoint.flush()
    assert json.loads(path.read_text())["retry_attempts"] == {"b": 1}
    assert _load_checkpoint(str(path), "fp")[6] == {"b": 1}
    assert _load_checkpoint(str(path), "other")[6] == {}

    checkpoint.clear()
    assert checkpoint.retried_units == {}
    assert not path.exists()


def test_reopen_moves_errored_units_out_and_records_the_ledger(tmp_path, capsys):
    points = _points(4)
    ids = [point.corner_id for point in points]
    pre_completed = _completed(
        _corner(ids[0], "pass"),
        _corner(ids[1], "error", "timeout"),
        _corner(ids[2], "fail"),
        _corner(ids[3], "error", "sim_failed"),
    )
    checkpoint = _checkpoint(tmp_path)
    checkpoint.completed = dict(pre_completed)
    checkpoint.worker_models_lib = {unit: "sha" for unit in ids}

    assert retry.reopen(
        True,
        False,
        pre_completed=pre_completed,
        checkpoint=checkpoint,
        corner_points=points,
    ) == [ids[1], ids[3]]

    assert list(pre_completed) == [ids[0], ids[2]]
    assert list(checkpoint.completed) == [ids[0], ids[2]]
    assert checkpoint.worker_models_lib == {ids[0]: "sha", ids[2]: "sha"}
    assert checkpoint.retried_units == {ids[1]: 1, ids[3]: 1}
    document = json.loads((tmp_path / "checkpoint.json").read_text())
    assert document["retry_attempts"] == {ids[1]: 1, ids[3]: 1}
    assert set(document["completed"]) == {ids[0], ids[2]}
    err = capsys.readouterr().err
    assert "--retry-errored re-runs 2 corners (" in err
    assert f"{ids[1]}, {ids[3]}" in err
    assert "attempt 1 of 1" in err
    assert "already retried" not in err


def test_reopen_is_bounded_and_names_what_it_leaves(tmp_path, capsys):
    points = _points(3)
    ids = [point.corner_id for point in points]
    corners = [_corner(unit, "error", "timeout") for unit in ids]
    pre_completed = _completed(*corners)
    checkpoint = _checkpoint(tmp_path, {ids[0]: 1})
    checkpoint.retried_units[ids[1]] = retry.MAX_ATTEMPTS

    assert retry.reopen(
        True,
        False,
        pre_completed=pre_completed,
        checkpoint=checkpoint,
        corner_points=points,
    ) == [ids[2]]

    assert list(pre_completed) == [ids[0], ids[1]]
    assert checkpoint.retried_units == {ids[0]: 1, ids[1]: 1, ids[2]: 1}
    err = capsys.readouterr().err
    assert f"re-runs 1 corner ({ids[2]})" in err
    assert (
        f"2 corners ({ids[0]}, {ids[1]}) already retried are reused as they are" in err
    )

    # Repeating the command re-bills nothing: every errored unit is at the bound.
    capsys.readouterr()
    assert (
        retry.reopen(
            True,
            False,
            pre_completed=pre_completed,
            checkpoint=checkpoint,
            corner_points=points,
        )
        == []
    )
    listed = ", ".join(ids[:2])
    assert capsys.readouterr().err == (
        f"klt sim: 2 corners ({listed}) already retried are reused as they are\n"
    )


def test_reopen_without_the_flag_or_with_nothing_errored_writes_nothing(tmp_path):
    points = _points(2)
    pre_completed = _completed(
        *[_corner(p.corner_id, "error", "timeout") for p in points]
    )
    checkpoint = _checkpoint(tmp_path)
    checkpoint.completed = dict(pre_completed)

    assert not retry.reopen(
        False,
        False,
        pre_completed=pre_completed,
        checkpoint=checkpoint,
        corner_points=points,
    )
    assert not (tmp_path / "checkpoint.json").exists()
    assert (
        retry.reopen(
            True,
            False,
            pre_completed=pre_completed,
            checkpoint=None,
            corner_points=points,
        )
        == []
    )

    passing = _completed(*[_corner(p.corner_id, "pass") for p in points])
    assert (
        retry.reopen(
            True,
            False,
            pre_completed=passing,
            checkpoint=checkpoint,
            corner_points=points,
        )
        == []
    )
    assert not (tmp_path / "checkpoint.json").exists()


def test_reopen_is_refused_on_a_single_jobs_receipt_alone(tmp_path):
    points = _points(2)
    (tmp_path / "batch-receipt.json").write_text("{}")
    checkpoint = _checkpoint(tmp_path)

    with pytest.raises(SimError, match="has nothing to re-open") as err:
        retry.reopen(
            True,
            False,
            pre_completed={},
            checkpoint=checkpoint,
            corner_points=points,
        )

    assert err.value.carried == (str(tmp_path),)
    assert "batch-receipt.json" in str(err.value)
    assert "drop --resume" in str(err.value)
    assert not (tmp_path / "checkpoint.json").exists()

    # A map, a record or a reused unit gives the flag something to act on.
    (tmp_path / "batch-complete.json").write_text("{}")
    assert (
        retry.reopen(
            True,
            False,
            pre_completed={},
            checkpoint=checkpoint,
            corner_points=points,
        )
        == []
    )
    (tmp_path / "batch-complete.json").unlink()
    assert (
        retry.reopen(
            True,
            False,
            pre_completed=_completed(_corner(points[0].corner_id, "pass")),
            checkpoint=checkpoint,
            corner_points=points,
        )
        == []
    )


def test_known_units_keeps_a_reopened_unit_from_being_harvested_again():
    checkpoint = _Checkpoint("/nonexistent", "fp")
    checkpoint.retried_units = {"b": 1, "d": 1}
    # ``b`` is re-opened and not yet re-run: its old job must stay skipped.
    # ``d`` was re-opened and re-collected; ``a`` was never retried.
    assert retry.known_units(checkpoint, {"a": {}, "d": {}}) == frozenset("abd")
    assert retry.known_units(_checkpoint(Path("/nonexistent")), {"a": {}}) == frozenset(
        "a"
    )


def test_reopen_drops_the_units_from_the_completion_record(tmp_path):
    points = _points(3)
    ids = [point.corner_id for point in points]
    record = tmp_path / "batch-complete.json"
    corners = [
        _corner(ids[0], "error", "timeout"),
        _corner(ids[1], "error", "timeout"),
        _corner(ids[2], "pass"),
    ]
    record.write_text(
        json.dumps(
            {
                "corners": corners,
                "worker_models_lib_sha256": {unit: "sha" for unit in ids},
                "remote": {"fleet": [{"job_id": "klt-sim-old"}]},
            }
        )
    )
    pre_completed = _completed(*corners)
    checkpoint = _checkpoint(tmp_path)

    retry.reopen(
        True,
        False,
        pre_completed=pre_completed,
        checkpoint=checkpoint,
        corner_points=points,
    )

    document = json.loads(record.read_text())
    assert [corner["corner_id"] for corner in document["corners"]] == ids[2:]
    assert document["retry_attempts"] == {ids[0]: 1, ids[1]: 1}
    assert document["worker_models_lib_sha256"] == {ids[2]: "sha"}
    assert document["remote"] == {"fleet": [{"job_id": "klt-sim-old"}]}


def test_reopen_stops_before_anything_is_submitted_when_the_record_cannot_move(
    tmp_path, monkeypatch
):
    points = _points(2)
    ids = [point.corner_id for point in points]
    record = tmp_path / "batch-complete.json"
    record.write_text(json.dumps({"corners": [_corner(ids[0], "error", "timeout")]}))
    monkeypatch.setattr(sim_batch_complete, "_write", lambda path, document: False)
    checkpoint = _checkpoint(tmp_path)

    with pytest.raises(SimError) as err:
        retry.reopen(
            True,
            False,
            pre_completed=_completed(_corner(ids[0], "error", "timeout")),
            checkpoint=checkpoint,
            corner_points=points,
        )

    assert err.value.code == retry.RECORD_CODE
    assert str(record) in str(err.value)
    assert "nothing was submitted" in str(err.value)
    assert err.value.carried == (str(record),)
    assert not (tmp_path / "checkpoint.json").exists()


def test_reopen_refuses_an_unreadable_record_by_name(tmp_path):
    points = _points(1)
    record = tmp_path / "batch-complete.json"
    record.write_text("{not json")

    with pytest.raises(SimError) as err:
        retry.reopen(
            True,
            False,
            pre_completed=_completed(_corner(points[0].corner_id, "error")),
            checkpoint=_checkpoint(tmp_path),
            corner_points=points,
        )

    assert err.value.code == retry.RECORD_CODE
    assert "unreadable" not in str(err.value)
    assert "cannot record the retry" in str(err.value)


def test_environment_echoes_this_runs_units_and_the_whole_ledger():
    checkpoint = _Checkpoint("/nonexistent", "fp")
    checkpoint.retried_units = {"b": 1, "a": 1}
    assert retry.environment(False, ["b"], checkpoint) == {}
    assert retry.environment(True, ["b"], checkpoint) == {
        "units": ["b"],
        "attempts": {"a": 1, "b": 1},
    }
    assert retry.environment(True, [], None) == {"units": [], "attempts": {}}


@pytest.mark.parametrize(
    ("resume", "backend", "attach", "submit_only", "message"),
    [
        (False, "batch", None, False, "only applies with --resume"),
        (True, "local", None, False, "applies only to the batch backend (got 'local')"),
        (True, "batch", "klt-sim-1", False, "does not apply with --attach"),
        (True, "batch", None, True, "does not apply with --submit-only"),
    ],
)
def test_refuse_misuse_names_the_flag(resume, backend, attach, submit_only, message):
    resolved = SimpleNamespace(resume=resume, backend=backend)
    with pytest.raises(SimError, match=re.escape(message)):
        retry.refuse_misuse(True, resolved, attach, submit_only)


def test_refuse_misuse_is_silent_without_the_flag():
    retry.refuse_misuse(
        False, SimpleNamespace(resume=False, backend="local"), "j", True
    )
    retry.refuse_misuse(
        True, SimpleNamespace(resume=True, backend="batch"), None, False
    )


def test_reopen_skips_a_dry_run(tmp_path):
    points = _points(1)
    pre_completed = _completed(_corner(points[0].corner_id, "error", "timeout"))

    assert retry.reopen(True, True, pre_completed, _checkpoint(tmp_path), points) == []
    assert len(pre_completed) == 1
    assert not (tmp_path / "checkpoint.json").exists()


# --- the completion record --------------------------------------------------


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
    assert loaded[5] == {ids[0]: 1}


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
    assert history is None

    sharded = sim_batch_record_resume.ReusedRecord(
        "46", {"fleet": [{"job_id": "a"}, {"job_id": "b"}]}, {}, 1
    )
    assert sim_batch_record_resume.carry(sharded, None, None) == (
        "46",
        {"fleet": [{"job_id": "a"}, {"job_id": "b"}]},
        None,
    )
    assert sim_batch_record_resume.carry(None, "47", {"job_id": "x"}) == (
        "47",
        {"job_id": "x"},
        None,
    )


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
    ) == (None, {"job_id": "old", "fleet": [{"job_id": "old"}]}, None)

    assert list(pre_completed) == [ids[0], ids[2]]
    assert checkpoint.retried_units == {ids[1]: 1}
    err = capsys.readouterr().err
    assert "reused 2 of 3 unit(s)" in err
    assert "1 re-opened unit(s) stay outstanding" in err
