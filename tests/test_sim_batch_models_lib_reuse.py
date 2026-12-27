"""``environment.resume.models_lib_reuse`` (issue #10653): pure-dict tests of
the block, its diagnostic and the checkpoint record it reads.

The end-to-end runs over the fake fleet live in
``test_sim_batch_resume_models_lib.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from klayout_tools import (
    sim,
    sim_batch_complete,
    sim_batch_observer,
    sim_batch_reuse,
    sim_checkpoint,
)
from klayout_tools import sim_batch_resume as sbr

_OLD = "c27f79cf" + "1" * 56
_NEW = "959d8a56" + "2" * 56
_IDS = ["a", "b", "c", "d"]
_FLEET = {
    "fleet": [
        {"corner_ids": _IDS[:2], "runner_models_lib_sha256": _OLD},
        {"corner_ids": _IDS[2:], "runner_models_lib_sha256": _NEW},
    ]
}


def _corner(corner_id: str, code: str | None = None) -> dict:
    return {"corner_id": corner_id, "diagnostics": [{"code": code}] if code else []}


def _corners(ids: list[str]) -> list[dict]:
    return [_corner(corner_id) for corner_id in ids]


def _point(corner_id: str, process: str | None = "tt") -> SimpleNamespace:
    """A corner point as :func:`sim.needs_models_lib` reads it."""
    return SimpleNamespace(corner_id=corner_id, process=process, process_sections=None)


def _run(**overrides) -> SimpleNamespace:
    """A resolved request as :func:`sim_batch_reuse.models_lib_reuse` reads
    it: a resume of four process corners that load ``models.lib``."""
    fields = {
        "resume": True,
        "request": {},
        "corner_points": [_point(corner_id) for corner_id in _IDS],
    }
    return SimpleNamespace(**{**fields, **overrides})


def _recorded(libraries: dict[str, str] | None) -> SimpleNamespace:
    """A checkpoint that recorded ``libraries``; ``None`` stands for no
    checkpoint at all."""
    return SimpleNamespace(worker_models_lib=libraries or {})


def _reuse(**overrides):
    """The block of a resume that reused the first two corners."""
    arguments: dict = {
        "run": _run(),
        "backend": "batch",
        "corners": _corners(_IDS),
        "reused": _IDS[:2],
        "remote_environment": _FLEET,
        "checkpoint": None,
    }
    arguments.update(overrides)
    return sim_batch_reuse.models_lib_reuse(**arguments)


def _library(digest: str | None, ids: list[str], reused: int) -> dict:
    return {"runner_models_lib_sha256": digest, "corner_ids": ids, "reused": reused}


def test_block_groups_the_corners_by_the_library_that_ran_them():
    block = _reuse()
    assert block == {
        "status": "mismatch",
        "libraries": [_library(_OLD, _IDS[:2], 2), _library(_NEW, _IDS[2:], 0)],
        "warning": block["warning"],
    }
    assert block["warning"] == (
        "this --resume report combines corners that ran under 2 different "
        "model libraries read by the batch workers from their own PDK: "
        f"2 corners (a, b) ran under sha256 {_OLD[:12]}, 2 reused; "
        f"2 corners (c, d) ran under sha256 {_NEW[:12]}, 0 reused. "
        "Results from different libraries may not be comparable. "
        "environment.resume.models_lib_reuse lists every corner by library; to "
        "simulate the whole request under one library, run it again without "
        "--resume in a new output directory"
    )


def test_block_is_absent_where_nothing_is_compared():
    assert _reuse(backend="local") is None
    assert _reuse(run=_run(resume=False)) is None
    assert _reuse(run=_run(request={"options": {"stage_model_inputs": True}})) is None
    processless = [_point(corner_id, process=None) for corner_id in _IDS]
    assert _reuse(run=_run(corner_points=processless)) is None
    assert _reuse(corners=[_corner(_IDS[0], "lost_shard")]) is None


def test_only_the_corners_that_load_the_library_are_compared():
    """One request can hold both kinds: a corner with no process axis never
    reads ``models.lib``, so its job's hash is no evidence about it."""
    points = [_point("a"), _point("b"), _point("c", None), _point("d", None)]
    assert _reuse(run=_run(corner_points=points)) == {
        "status": "match",
        "libraries": [_library(_OLD, _IDS[:2], 2)],
    }


def test_one_library_is_a_match_and_counts_the_reused_corners():
    every = dict.fromkeys(_IDS, _OLD)
    assert _reuse(remote_environment=None, checkpoint=_recorded(every)) == {
        "status": "match",
        "libraries": [_library(_OLD, _IDS, 2)],
    }
    # A corner this run dispatched beside a reused one, both under one
    # library: one entry, and the job block's word outranks the record's.
    same = {"corner_ids": _IDS[2:], "runner_models_lib_sha256": _OLD}
    block = _reuse(remote_environment={"fleet": [_FLEET["fleet"][0], same]})
    assert block == {"status": "match", "libraries": [_library(_OLD, _IDS, 2)]}
    block = _reuse(
        remote_environment=same, checkpoint=_recorded(dict.fromkeys(_IDS, _NEW))
    )
    assert block["libraries"] == [
        _library(_NEW, _IDS[:2], 2),
        _library(_OLD, _IDS[2:], 0),
    ]
    # A job block that reports no hash gives way to a recorded one.
    silent = {"corner_ids": _IDS[2:], "runner_models_lib_sha256": None}
    block = _reuse(
        remote_environment={"fleet": [_FLEET["fleet"][0], silent]},
        checkpoint=_recorded(every),
    )
    assert block == {"status": "match", "libraries": [_library(_OLD, _IDS, 2)]}


def test_a_unit_that_never_ran_takes_no_library():
    """A unit still unrun when the report is written has no result to
    attribute: it adds no library and does not make the block unverifiable."""
    block = _reuse(
        corners=[*_corners(_IDS[:3]), _corner(_IDS[3], "batch_job_failed")],
        remote_environment={
            "fleet": [
                _FLEET["fleet"][0],
                {"corner_ids": _IDS[2:], "runner_models_lib_sha256": None},
            ]
        },
        checkpoint=_recorded(dict.fromkeys(_IDS[:3], _OLD)),
    )
    assert block == {"status": "match", "libraries": [_library(_OLD, _IDS[:3], 2)]}


def test_a_checkpoint_that_recorded_no_library_leaves_the_reuse_unverified():
    block = _reuse(remote_environment=None)
    assert block == {
        "status": "not_comparable",
        "reason": "reused_identity_unavailable",
        "libraries": [_library(None, _IDS, 2)],
        "warning": block["warning"],
    }
    assert block["warning"] == (
        "this --resume report cannot say whether its corners ran under one "
        "model library: no worker library hash was recorded for 4 corners "
        "(a, b, c, d) reused from an earlier run, so they may not have run under "
        "the same library as each other. environment.resume.models_lib_reuse "
        "lists every corner by library"
    )


def test_a_job_that_reports_no_hash_leaves_its_corners_unverified():
    block = _reuse(
        remote_environment={"corner_ids": _IDS, "runner_models_lib_sha256": None}
    )
    assert block["status"] == "not_comparable"
    assert block["reason"] == "runner_hash_unavailable"
    assert block["libraries"] == [_library(None, _IDS, 2)]
    assert (
        "the batch job(s) that ran 4 corners (a, b, c, d) reported no models_lib "
        "hash (a runner image that predates it, or a job that failed before "
        "reporting), so they"
    ) in block["warning"]
    assert "recorded" not in block["warning"]


def test_an_unidentified_reused_corner_beside_an_identified_dispatched_one():
    block = _reuse(remote_environment=_FLEET["fleet"][1], checkpoint=_recorded({}))
    assert block["reason"] == "reused_identity_unavailable"
    assert (
        "no worker library hash was recorded for 2 corners (a, b)" in (block["warning"])
    )
    assert f"the other corners (sha256 {_NEW[:12]})" in block["warning"]
    block = _reuse(
        remote_environment={"corner_ids": _IDS[2:], "runner_models_lib_sha256": None},
        checkpoint=_recorded(dict.fromkeys(_IDS[:2], _OLD)),
    )
    assert block["reason"] == "runner_hash_unavailable"
    assert f"the other corners (sha256 {_OLD[:12]})" in block["warning"]


def test_each_unidentified_corner_is_named_under_its_own_cause():
    """Nothing was recorded for the reused corners and this run's job reported
    no hash: the job is not blamed for corners it never ran."""
    silent = {"corner_ids": _IDS[2:], "runner_models_lib_sha256": None}
    block = _reuse(remote_environment=silent, checkpoint=_recorded({}))
    assert block["reason"] == "runner_hash_unavailable"
    assert "the batch job(s) that ran 2 corners (c, d) reported no" in block["warning"]
    assert "hash was recorded for 2 corners (a, b) reused" in block["warning"]


def test_an_unidentified_library_beside_a_mismatch_still_reads_as_mismatch():
    """Two known libraries are the finding whatever a third corner's is; the
    unidentified corner keeps its own entry."""
    block = _reuse(
        remote_environment={
            "fleet": [
                {"corner_ids": ["c"], "runner_models_lib_sha256": _NEW},
                {"corner_ids": ["d"], "runner_models_lib_sha256": None},
            ]
        },
        checkpoint=_recorded(dict.fromkeys(_IDS[:2], _OLD)),
    )
    assert block["status"] == "mismatch"
    assert "reason" not in block
    assert [library["reused"] for library in block["libraries"]] == [2, 0, 0]
    assert "ran under 2 different model libraries" in block["warning"]
    assert (
        "1 corner (d) ran under an unidentified library, 0 reused" in (block["warning"])
    )


def test_one_library_partly_reused_and_partly_dispatched():
    every = {"corner_ids": _IDS, "runner_models_lib_sha256": _NEW}
    block = _reuse(remote_environment=every, checkpoint=_recorded({}))
    assert block == {"status": "match", "libraries": [_library(_NEW, _IDS, 2)]}
    ids = [f"c{i}" for i in range(7)]
    block = _reuse(
        run=_run(corner_points=[_point(corner_id) for corner_id in ids]),
        corners=_corners(ids),
        reused=ids,
        remote_environment=None,
    )
    assert "for 7 corners (c0, c1, c2, c3, ... (+3 more)) reused" in block["warning"]


def test_diagnostic_only_for_a_block_that_is_not_a_match(capsys):
    """``mismatch`` and ``not_comparable`` each raise one warning with their
    stderr line; a ``match`` and an absent block raise nothing."""
    diagnostic = sim_batch_reuse.diagnostic
    assert diagnostic(_reuse()) == {
        "code": "resume_models_lib_mixed",
        "severity": "warning",
        "message": _reuse()["warning"],
    }
    assert "klt sim: warning: this --resume report combines corners" in (
        capsys.readouterr().err
    )
    unverified = diagnostic(_reuse(remote_environment=None))
    assert unverified["code"] == "resume_models_lib_unverified"
    assert unverified["severity"] == "warning"
    assert capsys.readouterr().err.count("klt sim: warning:") == 1
    every = _recorded(dict.fromkeys(_IDS, _OLD))
    assert diagnostic(_reuse(remote_environment=None, checkpoint=every)) is None
    assert diagnostic(None) is None
    assert capsys.readouterr().err == ""


def test_worker_models_lib_by_corner_reads_each_job_block():
    single = {"corner_ids": ["a", "b"], "runner_models_lib_sha256": _OLD}
    by_corner = sim_batch_reuse.worker_models_lib_by_corner
    assert by_corner(single) == {"a": _OLD, "b": _OLD}
    fleet = {
        "fleet": [single, None, {"corner_ids": ["c"], "runner_models_lib_sha256": "zz"}]
    }
    assert by_corner(fleet) == {"a": _OLD, "b": _OLD}
    assert by_corner({"fleet": []}) == {}
    assert by_corner({"corner_ids": "ab", "runner_models_lib_sha256": _OLD}) == {}
    assert by_corner(None) == {}


def test_recorded_libraries_read_and_prune_the_checkpoint_key():
    key = sim_batch_reuse.RECORDED_LIBRARIES
    assert sim_batch_reuse.recorded_payload({"c0": _OLD}, {"c0": {}, "c1": {}}) == {
        key: {"c0": _OLD}
    }
    assert sim_batch_reuse.recorded_payload({"c9": _OLD}, {"c0": {}}) == {}
    assert sim_batch_reuse.recorded_libraries({key: {"c0": _OLD, "c1": 7}}) == {
        "c0": _OLD
    }
    assert sim_batch_reuse.recorded_libraries({key: [_OLD]}) == {}
    assert sim_batch_reuse.recorded_libraries({}) == {}


def test_checkpoint_keeps_the_library_of_the_corners_it_records(tmp_path):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    sbr._record_batch_checkpoint(
        checkpoint,
        "batch",
        [_corner("c0"), _corner("c1", "batch_job_failed"), _corner("c2")],
        "46",
        {"fleet": [{"corner_ids": ["c0", "c9"], "runner_models_lib_sha256": _OLD}]},
    )
    document = json.loads(Path(path).read_text())
    assert document[sim_batch_reuse.RECORDED_LIBRARIES] == {"c0": _OLD}

    reused, _, restored = sim.restore_checkpoint(path, "fp-1")

    assert set(reused) == {"c0", "c2"}
    assert restored.worker_models_lib == {"c0": _OLD}
    restored.clear()
    assert restored.worker_models_lib == {}
    legacy = str(tmp_path / "legacy.json")
    Path(legacy).write_text(json.dumps({"fingerprint": "fp", "completed": {}}))
    assert sim.restore_checkpoint(legacy, "fp")[2].worker_models_lib == {}
    malformed = str(tmp_path / "malformed.json")
    Path(malformed).write_text(
        json.dumps(
            {"fingerprint": "fp", "completed": {}, "worker_models_lib_sha256": [1]}
        )
    )
    assert sim.restore_checkpoint(malformed, "fp")[2].worker_models_lib == {}


def test_a_capacity_retry_records_the_libraries_of_the_units_it_keeps(tmp_path):
    """A retry carries the previous attempt's finished corners into the
    checkpoint from that attempt's report, with the library of each."""
    path = tmp_path / "checkpoint.json"
    previous = {
        "corners": [*_corners(_IDS[:3]), _corner("d", "batch_no_capacity")],
        "environment": {"engine_version": "46", "remote": _retry_fleet()},
    }
    completed: dict = {}
    observer = sim_batch_observer.JobObserver(label=None, retry_report=previous)
    with sim_batch_observer.observe_batch_jobs(observer):
        sim_batch_complete.reuse_or_harvest(
            resume=True,
            backend="batch",
            checkpoint=sim_checkpoint._Checkpoint(str(path), "fp-1"),
            dry_run=False,
            submit_only=False,
            attach_job_id=None,
            artifacts_dir=str(tmp_path),
            corner_points=[_point(corner_id) for corner_id in _IDS],
            pre_completed=completed,
            netlist_sha=None,
            request={},
        )
    assert list(completed) == _IDS[:3]
    document = json.loads(path.read_text())
    assert document[sim_batch_reuse.RECORDED_LIBRARIES] == {
        "a": _OLD,
        "b": _OLD,
        "c": _NEW,
    }


def _retry_fleet() -> dict:
    """:data:`_FLEET` with the job ids a retry reads."""
    jobs = [{**entry, "job_id": f"j{i}"} for i, entry in enumerate(_FLEET["fleet"])]
    return {"fleet": jobs}
