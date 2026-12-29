"""The batch path records a collected set with one checkpoint write (#9507).

`_record_batch_checkpoint` used to call `_Checkpoint.record` once per
collected corner, and every `record` call rewrites the whole `completed`
mapping, so a `--resume` batch campaign of N units serialised about N^2/2
unit-records: after its fleet job read `done`, a 9,000-unit client appended
roughly 3 units a second. The batch collection already holds the whole
returned set, so it now records it through `record_many` -- one lock, one
flush -- while `record` keeps its per-call flush for the local backends,
whose corners complete one at a time. A `--resume` harvest records each
collected shard that way as it is collected (issue #11772), then the set.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools import sim_batch_resume as sbr
from klayout_tools import sim_checkpoint
from klayout_tools.sim_checkpoint_file import FINGERPRINT_SCHEME_KEY, INIT_KEYED
from test_sim_batch import (
    _checkpoint_file,
    _install_fake_batch,
    _resume_request,
    _run,
)
from test_sim_batch_resume_harvest_run import _harvest_run_fixture

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


class _WriteCounter:
    """Counts a checkpoint's writes: the `_flush_locked` calls, the
    `os.replace` that publishes each one to ``path``, and -- for a
    checkpoint handed to :meth:`watch` -- its lock acquisitions."""

    def __init__(self, monkeypatch, path: str) -> None:
        self.path = path
        self.locks = 0
        self.flushes = 0
        self.replacements = 0
        real_flush = sim_checkpoint._Checkpoint._flush_locked
        real_replace = os.replace

        def flush(checkpoint):
            self.flushes += 1
            return real_flush(checkpoint)

        def replace(src, dst, *args, **kwargs):
            if dst == path:
                self.replacements += 1
            return real_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr(sim_checkpoint._Checkpoint, "_flush_locked", flush)
        monkeypatch.setattr(os, "replace", replace)

    def watch(self, checkpoint):
        """Swap the checkpoint's lock for one that counts its acquisitions."""
        inner = checkpoint._lock
        counter = self

        class _CountingLock:
            def __enter__(self):
                counter.locks += 1
                return inner.__enter__()

            def __exit__(self, *exc):
                return inner.__exit__(*exc)

        checkpoint._lock = _CountingLock()
        return checkpoint


def _corner(index: int, *, code: str | None = None) -> dict:
    """A collected corner report; ``code`` makes it a unit that never ran."""
    corner = {
        "corner_id": f"c{index}",
        "status": "pass",
        "measurements": [],
        "diagnostics": [],
    }
    if code is not None:
        corner["status"] = "error"
        corner["diagnostics"] = [{"severity": "error", "code": code, "message": code}]
    return corner


def _document(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _ran(corners: list[dict]) -> list[dict]:
    return [corner for corner in corners if not sbr._is_unrun_batch_corner(corner)]


# --- `_record_batch_checkpoint` -----------------------------------------------


def test_record_batch_checkpoint_writes_the_whole_collected_set_once(
    tmp_path, monkeypatch
):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    writes = _WriteCounter(monkeypatch, path)
    writes.watch(checkpoint)
    corners = [
        _corner(i, code="lost_shard" if i % 10 == 0 else None) for i in range(200)
    ]

    sbr._record_batch_checkpoint(checkpoint, "batch", corners, "46")

    assert writes.locks == 1
    assert writes.flushes == 1
    assert writes.replacements == 1
    document = _document(path)
    assert list(document["completed"]) == [c["corner_id"] for c in _ran(corners)]
    assert document["engine_version"] == "46"
    assert checkpoint.engine_version == "46"


@pytest.mark.parametrize("code", sorted(sbr.NEVER_RAN_CODES))
def test_record_batch_checkpoint_still_leaves_every_unrun_code_out(
    tmp_path, monkeypatch, code
):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    writes = _WriteCounter(monkeypatch, path)
    corners = [_corner(0, code=code), _corner(1), _corner(2, code=code), _corner(3)]

    sbr._record_batch_checkpoint(checkpoint, "batch", corners, "46")

    assert writes.flushes == 1
    assert list(_document(path)["completed"]) == ["c1", "c3"]
    assert checkpoint.completed == {"c1": corners[1], "c3": corners[3]}


@pytest.mark.parametrize("engine_version", ["46", None])
def test_batched_checkpoint_file_equals_the_per_record_file(tmp_path, engine_version):
    """The one-flush path writes what N `record` calls wrote: the same
    `completed`, the same `engine_version`, unrun corners still excluded, and
    the same top-level keys (no format change)."""
    corners = [
        _corner(i, code="batch_job_failed" if i in (3, 7) else None) for i in range(20)
    ]
    batched_path = str(tmp_path / "batched" / "checkpoint.json")
    per_record_path = str(tmp_path / "per-record" / "checkpoint.json")

    batched = sim_checkpoint._Checkpoint(batched_path, "fp-1")
    sbr._record_batch_checkpoint(batched, "batch", corners, engine_version)

    reference = sim_checkpoint._Checkpoint(per_record_path, "fp-1")
    for corner in _ran(corners):
        reference.record(corner["corner_id"], corner, engine_version)

    document = _document(batched_path)
    assert document == _document(per_record_path)
    assert set(document) == {
        "fingerprint",
        FINGERPRINT_SCHEME_KEY,
        "engine_version",
        "completed",
        INIT_KEYED,
    }
    assert document["fingerprint"] == "fp-1"
    assert document["engine_version"] == engine_version
    assert list(document["completed"]) == [
        f"c{i}" for i in range(20) if i not in (3, 7)
    ]
    assert batched.completed == reference.completed
    assert batched.engine_version == reference.engine_version


def test_all_unrun_corners_record_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    writes = _WriteCounter(monkeypatch, path)
    writes.watch(checkpoint)
    corners = [_corner(i, code="batch_poll_timeout") for i in range(5)]

    sbr._record_batch_checkpoint(checkpoint, "batch", corners, "46")

    assert writes.flushes == 0
    assert writes.replacements == 0
    assert not os.path.exists(path)
    assert not os.path.exists(path + ".tmp")
    assert checkpoint.completed == {}
    assert checkpoint.engine_version is None


@pytest.mark.parametrize(
    "checkpoint, backend",
    [
        (None, "batch"),
        (object(), "local"),
        (object(), "local-parallel"),
        (object(), "remote"),
    ],
    ids=["no-checkpoint", "local", "local-parallel", "remote"],
)
def test_noop_without_a_checkpoint_or_off_batch(
    tmp_path, monkeypatch, checkpoint, backend
):
    """The bare `object()` stands where a checkpoint would: any recording
    call on it would raise."""
    path = str(tmp_path / "checkpoint.json")
    writes = _WriteCounter(monkeypatch, path)

    sbr._record_batch_checkpoint(checkpoint, backend, [_corner(0), _corner(1)], "46")

    assert writes.flushes == 0
    assert not os.path.exists(path)


# --- `_Checkpoint.record_many` beside `record` --------------------------------


def test_record_flushes_per_call_and_record_many_once(tmp_path, monkeypatch):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    writes = _WriteCounter(monkeypatch, path)
    writes.watch(checkpoint)
    reports = [(f"c{i}", {"corner_id": f"c{i}"}) for i in range(50)]

    checkpoint.record("a", {"corner_id": "a"}, "46")
    checkpoint.record("b", {"corner_id": "b"}, None)
    checkpoint.record_many(reports, "47")
    checkpoint.record_many([], "48")

    assert writes.locks == 4
    assert writes.flushes == 3
    assert writes.replacements == 3
    document = _document(path)
    assert list(document["completed"]) == ["a", "b"] + [c for c, _ in reports]
    assert document["engine_version"] == "47"


def test_record_many_takes_the_last_engine_version_given(tmp_path, monkeypatch):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    _WriteCounter(monkeypatch, path)

    checkpoint.record_many([("c0", {"corner_id": "c0"})], "46")
    checkpoint.record_many([("c1", {"corner_id": "c1"})], None)

    assert _document(path)["engine_version"] == "46"


def test_record_many_of_a_generator_records_every_corner(tmp_path, monkeypatch):
    path = str(tmp_path / "checkpoint.json")
    checkpoint = sim_checkpoint._Checkpoint(path, "fp-1")
    writes = _WriteCounter(monkeypatch, path)
    writes.watch(checkpoint)

    checkpoint.record_many(((f"c{i}", {"corner_id": f"c{i}"}) for i in range(30)), "46")

    assert writes.flushes == 1
    assert len(_document(path)["completed"]) == 30


# --- through `run_sim` --------------------------------------------------------


def test_run_sim_batch_resume_writes_the_checkpoint_once_per_collected_set(
    tmp_path, monkeypatch
):
    """The call site after dispatch: a three-unit batch job whose shard for
    one unit was lost records its two ran corners with one flush, not one
    per corner, and the retained file still holds exactly those two."""
    path = _resume_request(tmp_path)
    _install_fake_batch(monkeypatch)
    ids = [corner["corner_id"] for corner in _run(path, tmp_path)["corners"]]

    _install_fake_batch(monkeypatch, lost_ids={ids[1]})
    writes = _WriteCounter(monkeypatch, str(_checkpoint_file(tmp_path)))
    _run(path, tmp_path)

    assert writes.flushes == 1
    assert writes.replacements == 1
    checkpoint = _document(str(_checkpoint_file(tmp_path)))
    assert set(checkpoint["completed"]) == {ids[0], ids[2]}
    assert checkpoint["engine_version"] == "46"


def test_run_sim_resume_harvest_records_each_collected_shard_once(
    tmp_path, monkeypatch
):
    """The `--resume` harvest of a retained shard map records a shard as soon
    as it is collected, so a session stopped part-way through keeps that
    progress (issue #11772), then the whole set once more with the engine
    version map order settles on: one flush per shard and one for the set --
    two here, for one shard -- and never one per corner, where the per-corner
    path wrote two (issue #9507). The dispatched set finishes the sweep, so
    it is saved in the completion record and never flushed to a checkpoint
    that the same run clears (issue #10546)."""
    _, run, _, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, max_launch_attempts=2
    )
    first = run()
    lost = sorted(
        corner["corner_id"] for corner in first["corners"] if corner["status"] != "pass"
    )
    assert len(lost) == 2

    writes = _WriteCounter(monkeypatch, str(artifacts / "checkpoint.json"))
    second = run(resume=True)

    assert writes.flushes == 2  # the harvested shard, then the set
    assert writes.replacements == 2
    assert second["environment"]["resume"]["resumed_corners"] == 2
    assert second["environment"]["resume"]["checkpoint_retained"] is False
    assert len(_document(str(artifacts / "batch-complete.json"))["corners"]) == 4
    assert all(corner["status"] == "pass" for corner in second["corners"])
