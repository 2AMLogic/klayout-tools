"""Issue #9904: ``--submit-only`` and ``--attach`` for a deck list the unit
cap splits, and the capacity-wait heartbeat of a shard it cannot launch.

A split deck list used to refuse ``--submit-only`` (``run it blocking``),
and a shard the fleet's profile was too full to launch waited in silence.
Now ``--submit-only`` submits and launches every shard without polling and
returns the corner path's sharded payload; a re-run reuses the shard map,
launching only what it left unlaunched; a shard waiting on capacity is
named on stderr with the budget it draws on.

The fake fleet is ``test_sim_decks_batch_split``'s (``_MultiFleet``: one
spec per job id, real worker). Where a launch must be refused, the real
:func:`sim_batch.launch_job` runs against a fake provision script on a fake
clock, as ``test_sim_batch_capacity_budget`` drives a corner fleet. No test
touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
import re
from unittest.mock import Mock

import pytest

import test_sim_decks
from helpers.batch_memory_fakes import deck_fleet_read
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.sim_cmd import _print_submitted_text
from test_sim_batch import _FakeClock
from test_sim_decks import write_request
from test_sim_decks_batch_split import _MultiFleet, _request, _run, _staged_ids

#: The real launch loop, captured before any test patches ``sb.launch_job``.
_REAL_LAUNCH_JOB = sb.launch_job
_NO_CAPACITY = "error: no capacity in any of the 30 pools"
_MAP = sb.BATCH_SHARDS_FILENAME


def _install(monkeypatch):
    """The split fake fleet (one spec per job id) behind both transport
    module's names, so the one-job path's submit is faked too; returns the
    fleet and the log of transport calls (``submit``, ``launch``, ...)."""
    fleet = _MultiFleet({"state": "done", "exit_code": "0"})
    return fleet, test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)


def _decks_of(fleet, job_id):
    """The deck ids of the job ``job_id`` (None before its upload)."""
    spec = fleet.specs.get(job_id)
    return _staged_ids(spec) if spec is not None else None


def _refusing_launches(monkeypatch, fleet, clock, refused):
    """Drive the real ``launch_job`` on ``clock``'s time against the fake
    fleet: the provision script refuses a launch while ``refused(job_id,
    attempt)`` holds. Returns the per-job launch attempt counts."""
    attempts: dict[str, int] = {}

    def run(argv, _timeout_s):
        joined = " ".join(argv)
        if "status.json" in joined and "cp" in argv:
            return fake_completed(json.dumps(fleet.status))
        if "launch" in argv and "--apply" in argv:
            job_id = argv[argv.index("--job") + 1]
            attempts[job_id] = attempts.get(job_id, 0) + 1
            if refused(job_id, attempts[job_id]):
                return fake_completed(returncode=1, stderr=_NO_CAPACITY)
            return fake_completed()
        return deck_fleet_read(argv, fleet.specs)

    def launch(config, job_id, **kwargs):
        return _REAL_LAUNCH_JOB(
            config,
            job_id,
            runner=run,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
            **kwargs,
        )

    monkeypatch.setattr(sb, "launch_job", launch)
    return attempts


def _watch_lines(monkeypatch, clock):
    """Collect the capacity watch's lines, on ``clock`` (the 300 s heartbeat
    throttle would otherwise hide every line after the first)."""
    lines: list[str] = []
    real = sb._CapacityWatch
    monkeypatch.setattr(
        sb,
        "_CapacityWatch",
        lambda total: real(total, monotonic=clock.monotonic, emit=lines.append),
    )
    return lines


def _spy(monkeypatch, name, wrapped):
    spy = Mock(wraps=wrapped)
    monkeypatch.setattr(sb, name, spy)
    return spy


def _entries(outdir):
    document = json.loads((outdir / _MAP).read_text())
    return document, document["shards"]


def _waiting(lines):
    return [line for line in lines if "waiting for capacity" in line]


# --------------------------------------------------------------------------- #
# Submit in one call, collect in another
# --------------------------------------------------------------------------- #


def test_submit_only_returns_the_sharded_payload_and_never_polls(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    poll = _spy(monkeypatch, "poll_status", fleet.poll)
    collect = _spy(monkeypatch, "collect_outputs", fleet.collect)
    request = _request(tmp_path)

    payload = _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert payload["status"] == "submitted" and payload["sharded"] is True
    assert "job_id" not in payload  # the sharded form has no single job
    assert [s["index"] for s in payload["shards"]] == [0, 1, 2]
    assert [s["unit_start"] for s in payload["shards"]] == [0, 2, 4]
    assert [s["unit_count"] for s in payload["shards"]] == [2, 2, 1]
    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3
    assert len({s["job_id"] for s in payload["shards"]}) == 3
    assert all(s["job_id"].startswith("klt-sim-") for s in payload["shards"])
    assert all("/jobs/" in s["job_uri"] for s in payload["shards"])
    assert payload["manifest_path"] == str(tmp_path / "out" / _MAP)
    assert payload["unit_count"] == 5 and payload["bucket"] == "fake-bucket"
    assert payload["job_ceiling"]["job_bound_s"] == 2 * 30 + 120
    document, entries = _entries(tmp_path / "out")
    assert document["request_sha256"] == payload["request_sha256"]
    assert document["deck_slices"] == [["d0", "d1"], ["d2", "d3"], ["d4"]]
    assert [e["job_id"] for e in entries] == [s["job_id"] for s in payload["shards"]]
    assert [e["state"] for e in entries] == ["launched"] * 3
    assert all(e["launched_at"] for e in entries)
    assert len(fleet.specs) == 3
    poll.assert_not_called()
    collect.assert_not_called()


def test_submit_only_without_outdir_writes_the_map_beside_the_request(
    tmp_path, monkeypatch
):
    """No ``-o``: the map goes where the blocking run writes it, under the
    default deck outdir, and ``--attach`` finds it there."""
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    path = write_request(tmp_path, request)
    payload = sim.run_sim(
        str(path), backend="batch", max_units_per_job=2, submit_only=True
    )
    default_out = tmp_path / ".klt" / "sim"
    assert payload["manifest_path"] == str(default_out / _MAP)
    report = sim.run_sim(
        str(path),
        backend="batch",
        max_units_per_job=2,
        attach_job_id=payload["manifest_path"],
    )
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"


def test_a_fresh_client_attaches_the_map_in_request_order(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    launch.reset_mock()

    report = _run(
        tmp_path, request, max_units_per_job=2, attach_job_id=submitted["manifest_path"]
    )

    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass" and report["backend"] == "batch"
    remote = report["environment"]["remote"]
    assert remote["split"] is True and remote["shard_count"] == 3
    assert [s["job_id"] for s in remote["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    assert [s["state"] for s in remote["shards"]] == ["collected"] * 3
    launch.assert_not_called()
    assert len(fleet.specs) == 3
    assert (tmp_path / "out" / report["units"][0]["stdout"]).is_file()


def test_attach_keeps_the_request_identity_check(tmp_path, monkeypatch):
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    other = _request(tmp_path)
    other["decks"][0]["timeout_s"] = 31
    with pytest.raises(sim.SimError) as err:
        _run(
            tmp_path,
            other,
            max_units_per_job=2,
            attach_job_id=submitted["manifest_path"],
        )
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "differing request field(s): decks" in str(err.value)


def test_text_output_gives_the_attach_command(tmp_path, monkeypatch, capsys):
    _install(monkeypatch)[0]
    path = str(write_request(tmp_path, _request(tmp_path)))
    out = tmp_path / "out"

    code = main(
        [
            "sim",
            path,
            "--backend",
            "batch",
            "--submit-only",
            "--max-units-per-job",
            "2",
            "-o",
            str(out),
            "--format",
            "text",
        ]
    )

    assert code == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "submitted: 3 shards  units: 5"
    entries = json.loads((out / _MAP).read_text())["shards"]
    assert [
        line.startswith(
            f"  shard {e['index']}: {e['job_id']}  units: {n}  job: s3://fake-bucket/"
        )
        for line, e, n in zip(lines[1:4], entries, [2, 2, 1], strict=True)
    ] == [True] * 3
    assert lines[4] == f"shard map: {out / _MAP}"
    assert lines[5] == f"collect with: klt sim <request> --attach {out / _MAP}"


def test_text_output_of_a_sharded_corner_submit_still_prints(capsys):
    """The corner path's sharded payload has no ``state`` per shard; the
    text form prints it the same way (it used to raise on ``job_id``)."""
    _print_submitted_text(
        {
            "status": "submitted",
            "sharded": True,
            "unit_count": 10,
            "shards": [
                {
                    "index": 0,
                    "job_id": "klt-sim-a",
                    "job_uri": "s3://b/jobs/klt-sim-a",
                    "unit_start": 0,
                    "unit_count": 5,
                }
            ],
            "manifest_path": "out/batch-shards.json",
        }
    )
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "submitted: 1 shards  units: 10"
    assert lines[1] == "  shard 0: klt-sim-a  units: 5  job: s3://b/jobs/klt-sim-a"
    assert lines[3] == "collect with: klt sim <request> --attach out/batch-shards.json"


def test_an_unsplit_deck_list_still_submits_one_job(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    payload = _run(tmp_path, _request(tmp_path), max_units_per_job=5, submit_only=True)
    assert "sharded" not in payload and "shards" not in payload
    assert payload["job_id"].startswith("klt-sim-") and payload["unit_count"] == 5
    assert len(fleet.specs) == 1
    assert not (tmp_path / "out" / _MAP).exists()


# --------------------------------------------------------------------------- #
# A shard waiting on slice capacity
# --------------------------------------------------------------------------- #


def _refuse_shard(fleet, decks, attempts):
    """Refuse the job carrying ``decks`` for its first ``attempts`` launches."""

    def refused(job_id, attempt):
        return _decks_of(fleet, job_id) == decks and attempt <= attempts

    return refused


def test_a_shard_refused_for_capacity_is_named_until_it_launches(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    attempts = _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d2", "d3"], 3)
    )

    payload = _run(
        tmp_path,
        _request(tmp_path, max_concurrent_jobs=1, capacity_wait_s=600),
        max_units_per_job=2,
        submit_only=True,
    )

    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3
    job = payload["shards"][1]["job_id"]
    assert attempts[job] == 4 and attempts[payload["shards"][0]["job_id"]] == 1
    assert clock.now >= 30 + 60 + 120  # three backoffs, then the launch
    assert _waiting(lines) == [
        f"klt sim: waiting for capacity: 2 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 1 ({job}); capacity wait budget 600s)"
    ]
    assert not [line for line in lines if "launch refused" in line]


def test_the_blocking_run_names_the_wait_the_same_way(tmp_path, monkeypatch):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 2))

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=2
    )

    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"
    job = report["environment"]["remote"]["shards"][2]["job_id"]
    (waiting,) = _waiting(lines)
    assert re.search(
        r"\d of 3 shards pending, 1 waiting on a launch "
        rf"\(last refusal: batch_no_capacity; waiting: shard 2 \({job}\); "
        "capacity wait budget 600s\\)",
        waiting,
    )
    assert any("shards 3/3 launched" in line for line in lines)


def test_a_wait_that_ends_unlaunched_is_reported_and_the_submit_fails(
    tmp_path, monkeypatch, capsys
):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    attempts = _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], attempts=99)
    )
    request = _request(tmp_path, max_concurrent_jobs=1, capacity_wait_s=600)

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["launched", "launched", "submitted"]
    job = entries[2]["job_id"]
    assert entries[2]["launched_at"] is None and entries[2]["submitted_at"]
    assert attempts[job] == 6 and clock.now == 600
    assert f"shard 2 ({job})" in str(err.value)
    assert "capacity wait budget of 600s exhausted" in str(err.value)
    assert "1 of 3 deck shard(s) not launched" in str(err.value)
    assert "re-run the same --submit-only command" in str(err.value)
    assert _waiting(lines) == [
        f"klt sim: waiting for capacity: 1 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 2 ({job}); capacity wait budget 600s)",
        f"klt sim: waiting for capacity: 1 of 3 shards pending, "
        "1 waiting on a launch (last refusal: batch_no_capacity; "
        f"waiting: shard 2 ({job}); capacity wait budget 600s)",
    ]
    assert [line for line in lines if "launch refused" in line] == [
        f"klt sim: shard 2 ({job}): launch refused [batch_no_capacity] -- "
        "capacity wait budget of 600s exhausted; shard left submitted, "
        "not launched"
    ]
    assert lines[-1] == (
        "klt sim: shards 2/3 launched, 0 launching, 0 pending, "
        "1 never launched, 0 collected"
    )


def test_the_blocking_run_reports_shards_left_unlaunched(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    lines = _watch_lines(monkeypatch, clock)
    _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d2", "d3"], attempts=99)
    )

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=2
    )

    assert [u["status"] for u in report["units"]] == [
        "pass",
        "pass",
        "error",
        "error",
        "pass",
    ]
    shards = report["environment"]["remote"]["shards"]
    assert [s["state"] for s in shards] == ["collected", "failed", "collected"]
    job = shards[1]["job_id"]
    diagnostic = report["units"][2]["diagnostics"][0]
    assert diagnostic["code"] == sb.BATCH_NO_CAPACITY_CODE
    assert "capacity wait budget of 600s exhausted" in diagnostic["message"]
    assert lines[-1] == (
        "klt sim: shards 2/3 launched, 0 launching, 0 pending, "
        "1 never launched, 2 collected"
    )
    notice = capsys.readouterr().err
    assert (
        "klt sim: 1 deck shard(s) were submitted but never launched; "
        "re-run the same request with --submit-only and the same -o"
    ) in notice
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["collected", "submitted", "collected"]
    assert entries[1]["job_id"] == job


# --------------------------------------------------------------------------- #
# Retry from a partially launched map
# --------------------------------------------------------------------------- #


def test_resubmitting_launches_only_what_the_map_left(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    _watch_lines(monkeypatch, clock)
    _refusing_launches(
        monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], attempts=99)
    )
    request = _request(tmp_path)
    map_path = str(tmp_path / "out" / _MAP)

    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert err.value.code == sb.BATCH_NO_CAPACITY_CODE
    _document, entries = _entries(tmp_path / "out")
    ids = [e["job_id"] for e in entries]
    assert [e["state"] for e in entries] == ["launched", "launched", "submitted"]

    monkeypatch.setattr(sb, "_read_status", lambda *_a, **_k: dict(fleet.status))
    partial = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        attach_job_id=map_path,
        collect_partial=True,
    )
    assert [u["status"] for u in partial["units"]] == [
        "pass",
        "pass",
        "pass",
        "pass",
        "error",
    ]
    remote = partial["environment"]["remote"]
    assert remote["unfinished_shards"] == [
        {"index": 2, "job_id": ids[2], "state": "unlaunched", "unit_ids": ["d4"]}
    ]
    assert (
        "re-run --submit-only with the same request and -o"
        in (partial["units"][4]["diagnostics"][0]["message"])
    )

    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    resubmitted = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        submit_only=True,
        capacity_wait_s=900,
    )
    assert [s["job_id"] for s in resubmitted["shards"]] == ids
    assert [s["state"] for s in resubmitted["shards"]] == ["launched"] * 3
    [call] = launch.call_args_list
    assert call.args[1] == ids[2]
    assert len(fleet.specs) == 3  # no second upload
    _document, entries = _entries(tmp_path / "out")
    assert [e["job_id"] for e in entries] == ids
    assert [e["state"] for e in entries] == ["launched"] * 3

    launch.reset_mock()
    again = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    assert [s["job_id"] for s in again["shards"]] == ids
    launch.assert_not_called()
    assert len(fleet.specs) == 3
    report = _run(tmp_path, request, max_units_per_job=2, attach_job_id=map_path)
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
    assert report["status"] == "pass"


def test_a_different_request_cannot_reuse_the_map(tmp_path, monkeypatch):
    _install(monkeypatch)[0]
    request = _request(tmp_path)
    _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    other = _request(tmp_path)
    other["decks"][0]["timeout_s"] = 31
    with pytest.raises(sim.SimError) as err:
        _run(tmp_path, other, max_units_per_job=2, submit_only=True)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert "--submit-only: shard map" in str(err.value)
    _document, entries = _entries(tmp_path / "out")
    assert [e["state"] for e in entries] == ["launched"] * 3


def test_a_resubmit_may_change_the_capacity_wait(tmp_path, monkeypatch):
    """``capacity_wait_s`` steers submission only: it is left out of the
    map's request identity, so the retry can wait longer than the first
    run did."""
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 1))
    request = _request(tmp_path, capacity_wait_s=0)
    with pytest.raises(sim.SimError):
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    payload = _run(
        tmp_path, request, max_units_per_job=2, submit_only=True, capacity_wait_s=600
    )
    assert [s["state"] for s in payload["shards"]] == ["launched"] * 3


def test_a_shard_stopped_mid_launch_is_not_relaunched(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    request = _request(tmp_path)
    submitted = _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    launch = _spy(monkeypatch, "launch_job", fleet.launch)
    _document, entries = _entries(tmp_path / "out")
    entries[1]["state"] = "launching"
    (tmp_path / "out" / _MAP).write_text(json.dumps({**_document, "shards": entries}))

    again = _run(tmp_path, request, max_units_per_job=2, submit_only=True)

    assert [s["job_id"] for s in again["shards"]] == [
        s["job_id"] for s in submitted["shards"]
    ]
    assert again["shards"][1]["state"] == "launching"
    launch.assert_not_called()
    assert "was being launched when an earlier submit stopped" in (
        capsys.readouterr().err
    )


def test_a_plain_attach_says_a_shard_was_never_launched(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch)[0]
    clock = _FakeClock()
    _watch_lines(monkeypatch, clock)
    _refusing_launches(monkeypatch, fleet, clock, _refuse_shard(fleet, ["d4"], 99))
    request = _request(tmp_path)
    with pytest.raises(sim.SimError):
        _run(tmp_path, request, max_units_per_job=2, submit_only=True)
    _document, entries = _entries(tmp_path / "out")
    capsys.readouterr()
    monkeypatch.setattr(sb, "poll_status", fleet.poll)

    report = _run(
        tmp_path,
        request,
        max_units_per_job=2,
        attach_job_id=str(tmp_path / "out" / _MAP),
    )

    err = capsys.readouterr().err
    assert (
        f"klt sim: notice: shard 2 ({entries[2]['job_id']}) was submitted but never "
        "launched; re-run --submit-only with the same request and -o"
    ) in err
    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(5)]
