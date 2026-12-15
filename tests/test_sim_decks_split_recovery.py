"""Recovery across invocations of the split deck-list batch client."""

from __future__ import annotations

import json
import subprocess
from functools import partial
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_decks_split_manifest import INPUT_DIGEST_KEY
from test_sim_batch import _FakeClock
from test_sim_decks import write_request, write_stub_engine
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_capacity import (
    _REAL_LAUNCH_JOB,
    _decks_of,
    _refusing_launches,
)
from test_sim_decks_split_submit import _MAP, _entries, _install


def _failing_launches(monkeypatch, fleet, fail):
    """Drive the real ``launch_job`` against the fake fleet. ``fail(argv)``
    runs before each launch command and may raise what the command raises;
    returns the job ids whose launch command ran."""
    launched: list[str] = []

    def run(argv, _timeout_s):
        if "launch" in argv and "--apply" in argv:
            fail(argv)
            job_id = argv[argv.index("--job") + 1]
            launched.append(job_id)
            fleet.launched.add(job_id)
            return fake_completed()
        return deck_fleet_read(argv, fleet.specs)

    monkeypatch.setattr(sb, "launch_job", partial(_REAL_LAUNCH_JOB, runner=run))
    return launched


def test_submit_reuses_the_pending_slices_of_a_blocking_resume(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)
    write_stub_engine(tmp_path)
    request = _request(
        tmp_path, max_units_per_job=2, max_concurrent_jobs=1, capacity_wait_s=0
    )
    _run(tmp_path, {**request, "decks": request["decks"][:1]})
    refused = True
    attempts = _refusing_launches(
        monkeypatch,
        fleet,
        _FakeClock(),
        lambda job_id, _: refused and _decks_of(fleet, job_id) == ["d3", "d4"],
    )

    blocking = _run(tmp_path, request, resume=True)

    assert blocking["environment"]["resume"]["resumed_ids"] == ["d0"]
    doc, entries = _entries(tmp_path / "out")
    assert doc["deck_slices"] == [["d1", "d2"], ["d3", "d4"]]
    assert [entry["state"] for entry in entries] == ["collected", "submitted"]
    ids = [entry["job_id"] for entry in entries]
    refused = False
    calls.clear()

    submitted = _run(tmp_path, request, submit_only=True)

    assert submitted["unit_count"] == 4
    assert [shard["job_id"] for shard in submitted["shards"]] == ids
    assert calls == []
    assert attempts == {ids[0]: 1, ids[1]: 2}
    current, entries = _entries(tmp_path / "out")
    assert current["deck_slices"] == doc["deck_slices"]
    assert [entry["state"] for entry in entries] == ["collected", "launched"]
    assert [_staged_ids(fleet.specs[job_id]) for job_id in ids] == doc["deck_slices"]

    monkeypatch.setattr(sb, "poll_status", fleet.poll)
    attached = _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))

    assert attached["status"] == "pass"
    assert attached["unit_count"] == 5
    assert [unit["id"] for unit in attached["units"]] == [f"d{i}" for i in range(5)]
    assert [unit["resumed"] for unit in attached["units"]] == [True] + [False] * 4
    assert attached["environment"]["resume"] == {
        "resumed_units": 1,
        "resumed_ids": ["d0"],
    }
    assert [s["job_id"] for s in attached["environment"]["remote"]["shards"]] == ids


def test_attach_reports_a_deck_that_no_shard_or_record_covers(tmp_path, monkeypatch):
    fleet, _ = _install(monkeypatch)
    write_stub_engine(tmp_path)
    request = _request(tmp_path, max_units_per_job=2, capacity_wait_s=0)
    _run(tmp_path, {**request, "decks": request["decks"][:1]})
    _run(tmp_path, request, resume=True)
    monkeypatch.setattr(sb, "poll_status", fleet.poll)
    assert _entries(tmp_path / "out")[0]["deck_slices"] == [["d1", "d2"], ["d3", "d4"]]
    (tmp_path / "out" / "d0" / "unit.json").unlink()

    attached = _run(tmp_path, request, attach_job_id=str(tmp_path / "out" / _MAP))

    assert attached["status"] == "error"
    assert attached["unit_count"] == 5
    assert [unit["id"] for unit in attached["units"]] == [f"d{i}" for i in range(5)]
    assert [unit["status"] for unit in attached["units"]] == ["error"] + ["pass"] * 4
    (diagnostic,) = attached["units"][0]["diagnostics"]
    assert diagnostic["code"] == "batch_deck_not_submitted"
    assert "d0" in diagnostic["message"]
    assert attached["errored"] == 1 and attached["passed"] == 4


@pytest.mark.parametrize("resume_flags", [[], ["--resume"]])
def test_cli_recovers_capacity_refusal_with_resume_in_request(
    tmp_path, monkeypatch, capsys, resume_flags
):
    fleet, calls = _install(monkeypatch)
    request = _request(
        tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1, capacity_wait_s=0
    )
    request["options"]["resume"] = True
    out = tmp_path / "out"
    command = [
        "sim",
        str(write_request(tmp_path, request)),
        "--backend",
        "batch",
        "-o",
        str(out),
        "--format",
        "json",
        *resume_flags,
    ]
    refused = True
    attempts = _refusing_launches(
        monkeypatch,
        fleet,
        _FakeClock(),
        lambda job_id, _: refused and _decks_of(fleet, job_id) == ["d1"],
    )

    assert main([*command, "--submit-only"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "submit_only_unsupported"
    assert attempts == {}
    assert calls == []

    assert main(command) == 4
    output = capsys.readouterr()
    assert "--submit-only" in output.err
    _, entries = _entries(out)
    assert [entry["state"] for entry in entries] == ["collected", "submitted"]
    ids = [entry["job_id"] for entry in entries]

    attach = [*command, "--attach", str(out / _MAP)]
    assert main([*attach, "--collect-partial"]) == 4
    partial_report = json.loads(capsys.readouterr().out)
    assert [unit["status"] for unit in partial_report["units"]] == ["pass", "error"]
    assert partial_report["environment"]["remote"]["unfinished_shards"] == [
        {"index": 1, "job_id": ids[1], "state": "unlaunched", "unit_ids": ["d1"]}
    ]
    assert attempts == dict.fromkeys(ids, 1)

    refused = False
    calls.clear()
    assert main([*command, "--submit-only"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert attempts == {ids[0]: 1, ids[1]: 2}
    assert calls == []

    assert main(attach) == 0
    report = json.loads(capsys.readouterr().out)
    assert [unit["id"] for unit in report["units"]] == ["d0", "d1"]
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]


def test_output_path_conflict_blocks_all_submissions(tmp_path, monkeypatch):
    _, calls = _install(monkeypatch)
    request = _request(tmp_path, max_units_per_job=2)
    (tmp_path / "out" / _MAP).mkdir(parents=True)

    with pytest.raises(sim.SimError, match="shard map .* is unreadable"):
        _run(tmp_path, request, submit_only=True)

    assert calls == []


@pytest.mark.parametrize(
    ("failed_phase", "last_saved_phase", "upload_count", "launch_count"),
    [
        ("pending", None, 0, 0),
        ("submitted", "pending", 1, 0),
        ("launching", "submitted", 1, 0),
        ("launched", "launching", 1, 1),
    ],
)
def test_map_write_failure_reaches_caller_before_more_work(
    tmp_path, monkeypatch, failed_phase, last_saved_phase, upload_count, launch_count
):
    fleet, calls = _install(monkeypatch)
    attempts = _refusing_launches(monkeypatch, fleet, _FakeClock(), lambda *_: False)
    request = _request(tmp_path, max_units_per_job=2, max_concurrent_jobs=1)
    write = sim_batch_receipt.write_atomically
    path = tmp_path / "out" / _MAP

    def fail_one_phase(filename, document):
        if Path(filename) == path and document["shards"][0]["state"] == failed_phase:
            assert len(document["shards"]) == 3
            raise OSError("disk is full")
        write(filename, document)

    monkeypatch.setattr(sim_batch_receipt, "write_atomically", fail_one_phase)
    with pytest.raises(
        sim.SimError, match="could not write batch shard map .*disk is full"
    ):
        _run(tmp_path, request, submit_only=True)

    assert calls.count("submit") == upload_count
    assert sum(attempts.values()) == launch_count
    if last_saved_phase is None:
        assert not path.exists()
    else:
        _, entries = _entries(tmp_path / "out")
        assert [entry["state"] for entry in entries] == [
            last_saved_phase,
            "pending",
            "pending",
        ]


def test_retry_refuses_changed_inputs_before_uploading_a_deferred_shard(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)
    fleet.status = {"state": "running"}
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)
    deck = tmp_path / request["decks"][0]["deck"]
    original = deck.read_bytes()
    with pytest.raises(sim.SimError, match="no free launch slots"):
        _run(tmp_path, request, submit_only=True)
    doc, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]

    deck.write_bytes(original + b"\n* revision B\n")
    fleet.status = {"state": "done", "exit_code": "0"}
    calls.clear()
    with pytest.raises(sim.SimError, match="staged inputs changed") as err:
        _run(tmp_path, request, submit_only=True)

    assert err.value.code == "batch_deck_inputs_changed"
    assert ids[1] in str(err.value)
    assert calls == []
    updated, updated_entries = _entries(tmp_path / "out")
    assert updated_entries[0].pop("finished_at")
    assert updated == doc

    deck.write_bytes(original)
    receipt = _run(tmp_path, request, submit_only=True)
    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert receipt["request_sha256"] == doc["request_sha256"]
    assert calls == ["submit", "launch"]


def test_source_changed_during_submission_is_refused_before_transport(
    tmp_path, monkeypatch
):
    submit_job = sb.submit_job
    _install(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1, max_concurrent_jobs=1)

    def forbidden_transport(*args):
        pytest.fail(f"changed inputs reached the batch transport: {args[0]}")

    def edit_then_submit(config, job_id, spec):
        deck = tmp_path / request["decks"][0]["deck"]
        deck.write_bytes(deck.read_bytes() + b"\n* changed after planning\n")
        submit_job(config, job_id, spec, runner=forbidden_transport)

    monkeypatch.setattr(sb, "submit_job", edit_then_submit)
    with pytest.raises(sim.SimError, match="changed before upload"):
        _run(tmp_path, request, submit_only=True)
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["pending", "pending"]


def test_legacy_map_can_launch_an_upload_but_cannot_upload_new_bytes(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)
    request = _request(tmp_path, count=3, max_units_per_job=1, capacity_wait_s=0)
    clock = _FakeClock()
    _refusing_launches(
        monkeypatch, fleet, clock, lambda job_id, _: _decks_of(fleet, job_id) != ["d0"]
    )
    with pytest.raises(sim.SimError, match="2 of 3 deck shard"):
        _run(tmp_path, request, submit_only=True)
    path = tmp_path / "out" / _MAP
    doc, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]
    for entry in entries:
        entry.pop(INPUT_DIGEST_KEY)
    entries[2]["state"] = "pending"
    entries[2]["submitted_at"] = None
    del fleet.specs[ids[2]]
    path.write_text(json.dumps(doc), encoding="utf-8")
    attempts = _refusing_launches(monkeypatch, fleet, clock, lambda *_: False)
    calls.clear()

    with pytest.raises(
        sim.SimError, match="earlier shard map lacks staged input digests"
    ) as err:
        _run(tmp_path, request, submit_only=True)

    assert ids[2] in str(err.value)
    assert attempts == {ids[1]: 1}
    assert calls == []
    _, current = _entries(tmp_path / "out")
    assert [entry["job_id"] for entry in current] == ids
    assert [entry["state"] for entry in current] == ["launched", "launched", "pending"]


def test_retry_preserves_and_reports_runner_version_holds(tmp_path, monkeypatch):
    fleet, calls = _install(monkeypatch)
    fleet.status = {"state": "failed", "exit_code": "87"}
    request = _request(tmp_path, max_units_per_job=1, max_concurrent_jobs=1)
    refusal = "worker klt version is too old for decks"

    def collect(config, job_id, local_dir, **kwargs):
        envelope = {"code": sb.BATCH_RUNNER_MISMATCH_CODE, "message": refusal}
        (Path(local_dir) / sb.BATCH_REPORT_FILENAME).write_text(
            json.dumps({"schema_version": 1, "error": envelope})
        )

    monkeypatch.setattr(sb, "collect_outputs", collect)
    blocking = _run(tmp_path, request)
    assert blocking["status"] == "error"
    original, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["collected", *["failed"] * 4]
    held = entries[1:]
    assert all(entry["launched_at"] is None for entry in held)
    calls.clear()

    with pytest.raises(sim.SimError, match="4 of 5 deck shard") as err:
        _run(tmp_path, request, submit_only=True)

    assert err.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    for entry in held:
        assert f"shard {entry['index']} ({entry['job_id']})" in str(err.value)
        assert entry["runner_version_refusal"] in str(err.value)
    assert not calls
    assert _entries(tmp_path / "out")[0] == original


def test_receipt_uses_the_shard_with_the_greatest_time_bound(tmp_path, monkeypatch):
    _install(monkeypatch)
    request = _request(tmp_path, count=3, max_units_per_job=2)
    request["decks"][2]["timeout_s"] = 600

    receipt = _run(tmp_path, request, submit_only=True)

    assert receipt["job_ceiling"]["job_bound_s"] == 720


def test_a_launch_that_could_not_spawn_retries_under_the_same_job_ids(
    tmp_path, monkeypatch
):
    fleet, _ = _install(monkeypatch)
    broken = True

    def fail(argv):
        if broken:
            raise PermissionError(13, "Permission denied", argv[0])

    launched = _failing_launches(monkeypatch, fleet, fail)
    request = _request(tmp_path, max_units_per_job=3)

    with pytest.raises(sim.SimError, match="could not be spawned") as raised:
        _run(tmp_path, request, submit_only=True)

    _, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]
    assert [entry["state"] for entry in entries] == ["submitted", "submitted"]
    assert "2 of 2 deck shard(s) not launched" in str(raised.value)
    assert "re-run the same --submit-only" in str(raised.value)
    assert launched == []
    assert set(fleet.specs) == set(ids)

    broken = False
    receipt = _run(tmp_path, request, submit_only=True)

    assert [shard["job_id"] for shard in receipt["shards"]] == ids
    assert [shard["state"] for shard in receipt["shards"]] == ["launched"] * 2
    assert sorted(launched) == sorted(ids)
    assert set(fleet.specs) == set(ids)
    assert [e["state"] for e in _entries(tmp_path / "out")[1]] == ["launched"] * 2


def test_a_launch_that_timed_out_stays_unknown_and_is_never_repeated(
    tmp_path, monkeypatch
):
    fleet, _ = _install(monkeypatch)
    fleet.status = {}
    hung = True

    def fail(argv):
        if hung:
            raise subprocess.TimeoutExpired(argv, 600)

    launched = _failing_launches(monkeypatch, fleet, fail)
    request = _request(tmp_path, max_units_per_job=3)
    with pytest.raises(sim.SimError, match="timed out"):
        _run(tmp_path, request, submit_only=True)
    _, entries = _entries(tmp_path / "out")
    assert [entry["state"] for entry in entries] == ["launching", "launching"]

    hung = False
    with pytest.raises(sim.SimError) as raised:
        _run(tmp_path, request, submit_only=True)

    assert raised.value.code == "batch_launch_outcome_unknown"
    for entry in entries:
        assert f"shard {entry['index']} ({entry['job_id']})" in str(raised.value)
    assert "2 of 2 deck shard(s) not launched" in str(raised.value)
    assert launched == []
    assert [e["state"] for e in _entries(tmp_path / "out")[1]] == ["launching"] * 2


def test_retry_recognizes_workers_after_launch_acknowledgement_times_out(
    tmp_path, monkeypatch
):
    fleet, calls = _install(monkeypatch)
    attempts: list[str] = []

    def accept_then_timeout(argv):
        attempts.append(argv[argv.index("--job") + 1])
        raise subprocess.TimeoutExpired(argv, 600)

    _failing_launches(monkeypatch, fleet, accept_then_timeout)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    with pytest.raises(sim.SimError, match="timed out"):
        _run(tmp_path, request, submit_only=True)
    _, entries = _entries(tmp_path / "out")
    ids = [entry["job_id"] for entry in entries]
    assert [entry["state"] for entry in entries] == ["launching"] * 2

    fleet.statuses[ids[0]] = {"state": "running"}
    # Cancellation alone does not establish that a worker ever ran.
    fleet.statuses[ids[1]] = {"state": "cancelled"}
    calls.clear()
    with pytest.raises(sim.SimError, match=r"1 of 2 deck shard\(s\) not launched"):
        _run(tmp_path, request, submit_only=True)
    assert [e["state"] for e in _entries(tmp_path / "out")[1]] == [
        "launched",
        "cancelled",
    ]

    fleet.statuses.update(
        {job_id: {"state": "done", "exit_code": "0"} for job_id in ids}
    )
    attached = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    assert attached["status"] == "pass"
    entries = _entries(tmp_path / "out")[1]
    assert [e["state"] for e in entries] == ["collected", "collected"]
    fleet.statuses.pop(ids[1])
    calls.clear()

    receipt = _run(tmp_path, request, submit_only=True)
    assert [s["job_id"] for s in receipt["shards"]] == ids
    assert [s["state"] for s in receipt["shards"]] == ["collected", "collected"]
    assert all(entry["launched_at"] for entry in entries)
    assert sorted(attempts) == sorted(ids)
    assert calls == []

    attached_again = _run(
        tmp_path,
        request,
        attach_job_id=str(tmp_path / "out" / _MAP),
        collect_partial=True,
    )
    assert attached_again["units"][1]["diagnostics"][0]["code"] == (
        "batch_shard_unfinished"
    )
