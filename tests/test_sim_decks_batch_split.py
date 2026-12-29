"""Issue #5378: a deck list splits into several batch jobs under
``max_units_per_job`` / ``max_concurrent_jobs``, writes a shard map, merges
the reports in request order, and ``--attach <map> [--collect-partial]``
collects it later."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

import pytest

from helpers.batch_memory_fakes import CLIENT_TIMESTAMP_FIELDS, assert_reattached_shards
from klayout_tools import sim, sim_decks, sim_decks_split
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shards as sbs
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    write_request,
    write_stub_engine,
)
from test_sim_decks_batch_feature_gate import PROBE, PROBE_ID, _predating


class _MultiFleet(_FakeFleet):
    """A fake fleet that keeps one spec per job id."""

    def __init__(self, status=None):
        super().__init__(status or {"state": "done", "exit_code": "0"})
        self.statuses: dict[str, dict] = {}

    def submit(self, config, job_id, spec, **kwargs):
        self.specs[job_id] = spec

    def poll(self, config, job_id, **kwargs):
        return dict(self.statuses.get(job_id, self.status))

    def collect(self, config, job_id, local_dir, **kwargs):
        worker = _FakeFleet(self.status, fail_collect=self.fail_collect)
        worker.submit(config, job_id, self.specs[job_id])
        worker.collect(config, job_id, local_dir, **kwargs)


def _install(monkeypatch, fleet):
    install_fake_batch(monkeypatch, fleet)
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id, *, runner=None: True)


def _request(tmp_path, count=5, **batch):
    request = batch_deck_request(tmp_path)
    base = request["decks"][0]
    request["decks"] = [
        {"id": f"d{i}", "deck": base["deck"], "outputs": [], "timeout_s": 30}
        for i in range(count)
    ]
    request["batch"].update(batch)
    return request


def _run(tmp_path, request, **kwargs):
    path = write_request(tmp_path, request)
    return sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        **kwargs,
    )


def _staged_ids(spec):
    worker = json.loads(
        next(i.content for i in spec.inputs if i.name == "request.json")
    )
    return [d["id"] for d in worker["decks"]]


def test_split_submits_balanced_jobs_and_merges_in_order(tmp_path, monkeypatch):
    # Let all three shards select their job before any fake worker reads its spec.
    collectors = Barrier(3, timeout=10)
    collect = _FakeFleet.collect

    def collect_together(self, config, job_id, local_dir, **kwargs):
        collectors.wait()
        return collect(self, config, job_id, local_dir, **kwargs)

    monkeypatch.setattr(_FakeFleet, "collect", collect_together)
    (tmp_path / ".git").mkdir()
    fleet = _install_and_fleet(monkeypatch)
    report = _run(tmp_path, _request(tmp_path), max_units_per_job=2)
    sizes = sorted(len(_staged_ids(s)) for s in fleet.specs.values())
    assert sizes == [1, 2, 2]
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["unit_count"] == 5 and report["status"] == "pass"
    remote = report["environment"]["remote"]
    assert remote["split"] and remote["shard_count"] == 3
    # Issue #5542: inside a git repo the deck split's shard_map is emitted
    # repo-relative, like every other shard_map emission.
    assert remote["shard_map"] == "out/batch-shards.json"
    doc = json.load(open(os.path.join(tmp_path / "out", sb.BATCH_SHARDS_FILENAME)))
    assert len(doc["shards"]) == 3 and doc["deck_slices"][0] == ["d0", "d1"]


def _install_and_fleet(monkeypatch):
    fleet = _MultiFleet()
    _install(monkeypatch, fleet)
    return fleet


def test_request_field_and_concurrency_bound(tmp_path, monkeypatch):
    fleet = _install_and_fleet(monkeypatch)
    report = _run(
        tmp_path,
        _request(tmp_path, count=4, max_units_per_job=1, max_concurrent_jobs=1),
    )
    assert len(fleet.specs) == 4
    assert report["environment"]["remote"]["shard_count"] == 4


@pytest.mark.parametrize(
    "kwargs", [{}, {"max_units_per_job": 5}, {"max_units_per_job": 50}]
)
def test_no_split_is_one_job_and_no_shard_map(tmp_path, monkeypatch, kwargs):
    fleet = _install_and_fleet(monkeypatch)
    report = _run(tmp_path, _request(tmp_path), **kwargs)
    assert len(fleet.specs) == 1
    assert not os.path.exists(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    assert "split" not in report["environment"]["remote"]


def test_single_deck_with_cap_one_job(tmp_path, monkeypatch):
    fleet = _install_and_fleet(monkeypatch)
    _run(tmp_path, _request(tmp_path, count=1), max_units_per_job=1)
    assert len(fleet.specs) == 1


def test_failed_shard_keeps_other_shards(tmp_path, monkeypatch):
    fleet = _install_and_fleet(monkeypatch)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kw):
        if _staged_ids(spec) == ["d0", "d1"]:
            raise sb.BatchError("boom", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kw)

    monkeypatch.setattr(sb, "submit_job", submit)
    request = _request(tmp_path, count=4, max_units_per_job=2, max_concurrent_jobs=1)
    report = _run(tmp_path, request)
    statuses = [u["status"] for u in report["units"]]
    assert statuses == ["error", "error", "pass", "pass"]
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["failed", "collected"]


@pytest.mark.parametrize(
    ("state", "exit_code", "runner_code", "expected_jobs"),
    [
        ("failed", "87", sb.BATCH_RUNNER_MISMATCH_CODE, 2),
        ("failed", "87", sb.BATCH_RUNNER_UNKNOWN_CODE, 5),
        ("failed", "1", None, 5),
        ("timeout", "124", None, 5),
    ],
)
def test_only_confirmed_runner_mismatch_holds_back_queued_shards(
    tmp_path, monkeypatch, state, exit_code, runner_code, expected_jobs
):
    fleet = _MultiFleet({"state": state, "exit_code": exit_code})
    _install(monkeypatch, fleet)
    submit = Mock(wraps=fleet.submit)
    first_wave = Barrier(2, timeout=10)

    def launch(config, job_id, **kwargs):
        if _staged_ids(fleet.specs[job_id])[0] in ("d0", "d1"):
            first_wave.wait()

    remedy = 'use uvx --from "klayout-tools==0.9.*" klt sim'

    def collect(config, job_id, local_dir, **kwargs):
        if runner_code is None:
            return
        envelope = {"command": "sim", "code": runner_code, "message": remedy}
        (Path(local_dir) / sb.BATCH_REPORT_FILENAME).write_text(
            json.dumps({"schema_version": 1, "error": envelope})
        )

    launch_spy = Mock(wraps=launch)
    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sb, "launch_job", launch_spy)
    monkeypatch.setattr(sb, "collect_outputs", collect)
    request = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=2)
    report = _run(tmp_path, request)

    assert submit.call_count == launch_spy.call_count == expected_jobs
    shards = report["environment"]["remote"]["shards"]
    submitted = {c.args[1] for c in submit.call_args_list}
    assert submitted == {s["job_id"] for s in shards[:expected_jobs]}
    assert submitted == {c.args[1] for c in launch_spy.call_args_list}
    assert report["status"] == "error" and report["errored"] == 5
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert all(s["state"] == "failed" for s in shards)
    diagnostics = [u["diagnostics"][0] for u in report["units"]]
    assert all(d.get("runner_code") == runner_code for d in diagnostics[:expected_jobs])
    map_path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    entries = json.loads(map_path.read_text())["shards"]
    for shard, entry, diagnostic in zip(
        shards[expected_jobs:],
        entries[expected_jobs:],
        diagnostics[expected_jobs:],
        strict=True,
    ):
        assert set(CLIENT_TIMESTAMP_FIELDS).isdisjoint(shard["remote"])
        assert entry["job_id"] == shard["job_id"] and entry["state"] == "failed"
        assert entry["submitted_at"] is None and entry["launched_at"] is None
        assert diagnostic["code"] == sb.BATCH_RUNNER_MISMATCH_CODE
        assert any(job_id in diagnostic["message"] for job_id in submitted)
        assert remedy in diagnostic["message"]

    if expected_jobs < len(shards):
        # A partial attach recovers the held shards from the map without polling them.
        def read_status(config, job_id, runner):
            assert job_id in submitted
            return fleet.status

        monkeypatch.setattr(sb, "_read_status", read_status)
        attached = _run(
            tmp_path, request, attach_job_id=str(map_path), collect_partial=True
        )
        assert attached["units"] == report["units"]
        assert_reattached_shards(shards, attached["environment"]["remote"]["shards"])


def _probe_split_request(tmp_path) -> dict:
    """Every unit uses the #9032 probe feature, under ``warn``."""
    request = _request(tmp_path, count=4, max_units_per_job=2)
    for index, deck in enumerate(request["decks"]):
        deck["id"] = f"{PROBE_ID}_{index}"
    request["batch"]["runner_version_check"] = "warn"
    return request


def test_split_report_keeps_the_prelaunch_diagnostic(tmp_path, monkeypatch):
    """Issue #9032: every slice is a submit, so the pre-launch ``warn``
    diagnostic a collected slice carries rides the merged report."""
    _predating(monkeypatch)
    _install_and_fleet(monkeypatch)
    report = _run(tmp_path, _probe_split_request(tmp_path))
    assert report["environment"]["remote"]["shard_count"] == 2
    (diagnostic,) = report["diagnostics"]
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert diagnostic["source"] == "manifest"
    assert diagnostic["features"] == [PROBE]


def test_failed_first_slice_does_not_drop_the_prelaunch_diagnostic(
    tmp_path, monkeypatch
):
    """A slice that failed before collection carries none; the merged report
    keeps the first slice's that does, as it does the pool diagnostic."""
    _predating(monkeypatch)
    fleet = _install_and_fleet(monkeypatch)
    real_submit = fleet.submit

    def submit(config, job_id, spec, **kw):
        if _staged_ids(spec)[0] == f"{PROBE_ID}_0":
            raise sb.BatchError("boom", code="batch_submit_failed")
        real_submit(config, job_id, spec, **kw)

    monkeypatch.setattr(sb, "submit_job", submit)
    report = _run(tmp_path, _probe_split_request(tmp_path))
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["failed", "collected"]
    assert report["diagnostics"][0]["source"] == "manifest"


def _submit_split(tmp_path, monkeypatch, count=4):
    fleet = _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=count)
    _run(tmp_path, request, max_units_per_job=2)
    return fleet, request


def test_attach_shard_map_collects_all(tmp_path, monkeypatch):
    fleet, request = _submit_split(tmp_path, monkeypatch)
    map_path = str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    path = write_request(tmp_path, request)
    report = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=map_path,
        max_units_per_job=2,
    )
    assert [u["id"] for u in report["units"]] == ["d0", "d1", "d2", "d3"]
    assert report["status"] == "pass"


@pytest.mark.parametrize(
    "legacy_map", [False, True], ids=["per-option", "whole-options"]
)
def test_attach_shard_map_repeats_max_workers(tmp_path, monkeypatch, legacy_map):
    _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=4, max_units_per_job=2)
    _run(tmp_path, request, max_workers=3)
    map_path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    if legacy_map:
        document = json.loads(map_path.read_text())
        sections = document["request_sections"]
        for key in list(sections):
            if key.startswith("options."):
                del sections[key]
        submitted_options = {**request["options"], "max_workers": 3}
        sections["options"] = sbs.legacy_request_sha256(submitted_options)[:12]
        map_path.write_text(json.dumps(document))

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, attach_job_id=str(map_path))
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    field = "options" if legacy_map else "options.max_workers"
    assert f"differing request field(s): {field})" in str(err.value)

    report = _run(tmp_path, request, attach_job_id=str(map_path), max_workers=3)
    assert report["status"] == "pass"


def test_attach_collect_partial_lists_unfinished(tmp_path, monkeypatch):
    fleet, request = _submit_split(tmp_path, monkeypatch)
    second = next(j for j in fleet.specs if "d2" in _staged_ids(fleet.specs[j]))
    fleet.statuses[second] = {"state": "running"}
    monkeypatch.setattr(
        sb, "_read_status", lambda config, job_id, runner: fleet.poll(config, job_id)
    )
    map_path = str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME)
    path = write_request(tmp_path, request)
    report = sim.run_sim(
        str(path),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=map_path,
        collect_partial=True,
        max_units_per_job=2,
    )
    assert [u["status"] for u in report["units"]] == ["pass", "pass", "error", "error"]
    remote = report["environment"]["remote"]
    assert remote["resumable"] is True
    assert remote["unfinished_shards"][0]["unit_ids"] == ["d2", "d3"]
    assert report["units"][2]["diagnostics"][0]["message"].startswith(
        "shard still unfinished"
    )


def test_attach_refuses_foreign_and_corrupt_map(tmp_path, monkeypatch):
    fleet, request = _submit_split(tmp_path, monkeypatch)
    map_path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    other = _request(tmp_path, count=4)
    other["decks"][0]["timeout_s"] = 31
    path = write_request(tmp_path, other)
    with pytest.raises(sim.SimError) as err:
        sim.run_sim(
            str(path),
            backend="batch",
            attach_job_id=str(map_path),
            max_units_per_job=2,
            artifacts_dir=str(tmp_path / "out"),
        )
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    map_path.write_text("{not json", encoding="utf-8")
    path = write_request(tmp_path, request)
    with pytest.raises(sim.SimError) as err:
        sim.run_sim(
            str(path),
            backend="batch",
            attach_job_id=str(map_path),
            max_units_per_job=2,
            artifacts_dir=str(tmp_path / "out"),
        )
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE


def test_submit_only_with_split_submits_one_job_per_slice(tmp_path, monkeypatch):
    """Refusing it by name ended with issue #9978; the submit and the attach
    that collects it are ``test_sim_decks_split_submit*.py``."""
    fleet = _install_and_fleet(monkeypatch)
    receipt = _run(tmp_path, _request(tmp_path), max_units_per_job=2, submit_only=True)
    assert (
        receipt["sharded"] is True and len(receipt["shards"]) == len(fleet.specs) == 3
    )


def test_collect_partial_without_attach_still_refused(tmp_path):
    write_stub_engine(tmp_path)
    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, _request(tmp_path), collect_partial=True)
    assert err.value.code == "collect_partial_requires_attach"


# --- `--attach <shard map>` basename refusal (issue #8503) -------------------

_OTHER_BASENAMES = ["member.batch-shards.json", "Batch-Shards.json", "shards.json"]


@pytest.mark.parametrize("basename", _OTHER_BASENAMES)
def test_attach_refuses_a_shard_map_under_another_basename(
    tmp_path, monkeypatch, basename
):
    """Issue #8503: a deck-list shard map whose basename is not exactly
    `batch-shards.json` is refused with a code of its own (it used to be
    reported as a fingerprint mismatch) and a message naming the required
    basename, the offending one and the fix."""
    _install_and_fleet(monkeypatch)
    request = _request(tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    wrong = archive / basename
    wrong.write_text("{}", encoding="utf-8")

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, attach_job_id=str(wrong), max_units_per_job=2)

    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE
    assert message.startswith(f"--attach {wrong}: ")
    assert sb.BATCH_SHARDS_FILENAME in message
    assert f"(got {basename!r})" in message
    assert f"copy or rename it to {archive / sb.BATCH_SHARDS_FILENAME}" in message
    assert "job id" in message


def test_load_shard_map_basename_refusal_precedes_reading_the_map(tmp_path):
    """A parent directory that does not exist gets the same filename refusal,
    not the "unreadable" one: the file is never opened. The control: the same
    bytes under the fixed name get past the basename check and fail on content
    with the code they always had."""
    request = _request(tmp_path)
    missing = tmp_path / "does-not-exist" / "member.batch-shards.json"
    with pytest.raises(sim.SimError) as err:
        sim_decks_split._load_shard_map(request, str(missing))
    assert err.value.code == sb.BATCH_SHARD_FILENAME_CODE

    named = tmp_path / sb.BATCH_SHARDS_FILENAME
    named.write_text("{}", encoding="utf-8")
    with pytest.raises(sim.SimError) as err:
        sim_decks_split._load_shard_map(request, str(named))
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "unreadable" in str(err.value)


def test_load_shard_map_raises_through_the_shared_basename_check(tmp_path, monkeypatch):
    """Issue #8503: one definition of the check and its message -- the
    deck-list path calls `sim_batch_shards.check_shard_map_filename` rather
    than carrying its own copy."""
    sentinel = sim.SimError("shared check", code=sb.BATCH_SHARD_FILENAME_CODE)

    def _refuse(manifest_path):
        raise sentinel

    monkeypatch.setattr(sbs, "check_shard_map_filename", _refuse)
    with pytest.raises(sim.SimError) as err:
        sim_decks_split._load_shard_map(_request(tmp_path), str(tmp_path / "m.json"))
    assert err.value is sentinel


@pytest.mark.parametrize(
    ("cap", "expected"), [(4, [["d0", "d1", "d2"]]), (2, [["d0", "d1"], ["d2"]])]
)
def test_blocking_batch_stages_only_submitted_units(
    tmp_path, monkeypatch, cap, expected
):
    write_stub_engine(tmp_path)
    fleet = _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=3, max_concurrent_jobs=1)
    stage = Mock(wraps=sim_decks.stage_deck_job)
    monkeypatch.setattr(sim_decks, "stage_deck_job", stage)
    report = _run(tmp_path, request, max_units_per_job=cap, resume=True)

    assert report["status"] == "pass"
    assert [
        [d["id"] for d in c.args[0]["decks"]] for c in stage.call_args_list
    ] == expected
    assert len(fleet.specs) == len(expected)

    stage.reset_mock()
    fleet.specs.clear()
    report = _run(tmp_path, request, max_units_per_job=cap, resume=True)
    assert all(unit["resumed"] for unit in report["units"])
    stage.assert_not_called()
    assert not fleet.specs


def test_late_invalid_unit_rejected_before_any_batch_submission(tmp_path, monkeypatch):
    fleet = _install_and_fleet(monkeypatch)
    request = _request(tmp_path, count=3)
    request["decks"][-1]["deck"] = "missing.sp"

    with pytest.raises(sim.SimError, match="missing.sp"):
        _run(tmp_path, request, max_units_per_job=1)
    assert not fleet.specs
