"""The harvest's silent skips (issue #7115): a killed client leaves a shard
map whose `launched`/`collected_at: null` entries can point at jobs the
fleet already finished, and a resume that skips them without a word re-runs
those units. The tests here record which skip path each reproduction takes
-- a transiently unreadable status read, a permanently unreadable one, an
unrecoverable grouping -- and pin the notice contract: every skip of a
launched, not-already-known entry says why on stderr, and a transiently
unreadable status is re-read before it is trusted as `unknown`. A
never-launched (`pending`/`submitted`) entry is skipped before any probe
(#8441). Split out of test_sim_batch_resume_harvest.py to keep both under
the per-file size ratchet."""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_harvest as sbh
from test_sim_batch import _corner_points, _split_runner, job_id_of
from test_sim_batch_async import _submit_shards
from test_sim_batch_resume_harvest import _harvest, _harvest_fixture, _report_ids
from test_sim_batch_shard_attach import _states

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


def _status_read_jobs(runner):
    """Job ids whose ``status.json`` was read at all (harvest probe or the
    attach's own read)."""
    return {job_id_of(" ".join(argv)) for argv in runner.argvs_matching("status.json")}


def _failing_status(monkeypatch, job_ids, *, failures):
    """Make each ``job_ids``'s ``status.json`` read fail (non-zero exit, so
    ``_read_status`` sees an unreadable read) until it has failed
    ``failures`` times, then pass through; every other call goes to the fake
    fleet. Returns the per-job failure count."""
    inner = sb._run_subprocess
    counts = {job_id: 0 for job_id in job_ids}

    def _wrapped(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -"):
            for job_id in job_ids:
                if job_id in joined and counts[job_id] < failures:
                    counts[job_id] += 1
                    return fake_completed("", returncode=1)
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _wrapped)
    return counts


def test_transiently_unreadable_status_is_reread_and_harvested(
    tmp_path, monkeypatch, capsys
):
    """Case (a), the reporter's shape: map entries ``launched`` with
    ``collected_at: null`` for remotely-``done`` jobs whose one status read
    fails transiently. Without the re-read that failure read as ``unknown``
    and the shard's units were re-dispatched -- the re-billed resume of the
    report -- so the harvest retries an unreadable read instead of trusting
    the first failure."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    before = json.loads(open(payload["manifest_path"]).read())
    assert all(
        shard.get("state") == "launched" and not shard.get("collected_at")
        for shard in before["shards"]
    )
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    failures = _failing_status(monkeypatch, [jobs[0]], failures=1)
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert failures[jobs[0]] == 1  # exactly the one transient failure
    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(10)}
    assert len(runner.argvs_matching("launch")) == launches  # never launches
    after = json.loads(open(payload["manifest_path"]).read())
    assert all(shard["state"] == "collected" for shard in after["shards"])
    assert "did not harvest" not in capsys.readouterr().err


def test_permanently_unreadable_status_skips_with_a_notice(
    tmp_path, monkeypatch, capsys
):
    """Case (b), also the reporter's outcome: a status read that never
    succeeds skips the shard (its units stay outstanding for the dispatch),
    but no longer silently -- one notice names the shard, its job and
    ``status unreadable`` -- and the shards that do read are still
    harvested."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    failures = _failing_status(monkeypatch, [jobs[0]], failures=99)
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert failures[jobs[0]] == sbh._STATUS_READ_ATTEMPTS  # bounded retries
    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert len(runner.argvs_matching("launch")) == launches
    assert (
        f"klt sim: notice: --resume did not harvest shard 0 (job {jobs[0]}): "
        "status unreadable" in capsys.readouterr().err
    )
    after = json.loads(open(payload["manifest_path"]).read())
    assert after["shards"][0]["state"] != "collected"
    assert after["shards"][1]["state"] == "collected"


def test_non_terminal_remote_state_skips_with_a_notice(tmp_path, monkeypatch, capsys):
    """A still-``running`` remote job stays a skip, never an error -- but an
    announced one, so it is distinguishable from an unreadable status or a
    lost grouping."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    _states(monkeypatch, {jobs[1]: "running"})
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in (0, 1, 2, 3, 7, 8, 9)}
    assert len(runner.argvs_matching("launch")) == launches
    assert (
        f"klt sim: notice: --resume did not harvest shard 1 (job {jobs[1]}): "
        "remote state running" in capsys.readouterr().err
    )


def test_unrecoverable_grouping_skips_with_a_notice(tmp_path, monkeypatch, capsys):
    """Case (c), the reporter's outcome on a legacy map: ``units`` absent and
    a ``units_sha256`` no partition slice reproduces loses the grouping, the
    shard's units stay outstanding for the dispatch, and the notice says so
    instead of silence."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    document = json.loads(open(payload["manifest_path"]).read())
    document["shards"][0].pop("units", None)
    document["shards"][0]["units_sha256"] = "0" * 64
    open(payload["manifest_path"], "w").write(json.dumps(document))
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert len(runner.argvs_matching("launch")) == launches
    assert (
        f"klt sim: notice: --resume did not harvest shard 0 (job {jobs[0]}): "
        "shard grouping not recoverable" in capsys.readouterr().err
    )
    after = json.loads(open(payload["manifest_path"]).read())
    assert after["shards"][0]["state"] != "collected"
    assert after["shards"][1]["state"] == "collected"


@pytest.mark.parametrize("recoverable", [True, False])
def test_submitted_and_known_shards_stay_silent(
    tmp_path, monkeypatch, capsys, recoverable
):
    """A ``submitted`` (never launched) shard and one whose units the
    checkpoint already holds are deliberate skips: no notice, no launch."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    document = json.loads(open(payload["manifest_path"]).read())
    submitted = document["shards"][0]
    submitted["state"] = "submitted"
    if not recoverable:
        submitted.pop("units")
        submitted["units_sha256"] = "0" * 64
    open(payload["manifest_path"], "w").write(json.dumps(document))
    # Shard 2's units (7-9) are exactly what the checkpoint already holds.
    known = [p.corner_id for p in _corner_points(10)][7:]
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request, known=known)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in (4, 5, 6)}
    assert len(runner.argvs_matching("launch")) == launches
    assert "did not harvest" not in capsys.readouterr().err


def test_pending_shards_are_not_probed_before_dispatch(tmp_path, monkeypatch, capsys):
    """Issue #8441, the reporter's shape: a sharded run stopped with
    unreached shards leaves them `pending` (id minted, never submitted, so
    no `status.json` exists). The harvest must not walk each through the
    unreadable-status retry loop -- about 12 idle minutes on the reporter's
    83-pending map before the first launch: only the 15 launched shards get
    a status read, and no notice names a never-launched one. The count is
    taken at the transport boundary, so it covers the harvest's own probe
    *and* the attach's poll -- exactly one read per launched shard."""
    runner, _ = _split_runner(monkeypatch)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    request, payload = _submit_shards(tmp_path, units=490, cap=5)
    path = payload["manifest_path"]
    document = json.loads(open(path).read())
    assert len(document["shards"]) == 98
    pending = document["shards"][15:]
    for entry in pending:  # the shape `_prerecord_shards` leaves them in
        entry.update(
            state="pending",
            submitted_at=None,
            launch_started_at=None,
            launched_at=None,
            collected_at=None,
        )
    open(path, "w").write(json.dumps(document))
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    failures = _failing_status(
        monkeypatch, [entry["job_id"] for entry in pending], failures=99
    )
    launches = len(runner.argvs_matching("launch"))
    earlier_reads = len(runner.argvs_matching("status.json"))  # the submit phase's

    corners, _, _ = _harvest(tmp_path, request, units=490)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(75)}
    launched = [entry["job_id"] for entry in document["shards"][:15]]
    reads = runner.argvs_matching("status.json")[earlier_reads:]
    read_jobs = [job_id_of(" ".join(argv)) for argv in reads]
    assert len(reads) == 15  # not 98, and not 15 probes + 15 collection polls
    assert sorted(read_jobs) == sorted(launched)  # one read per launched shard
    assert not any(failures.values())  # ... and none of the 83 pending ones
    assert len(runner.argvs_matching("launch")) == launches
    assert "did not harvest" not in capsys.readouterr().err
    after = json.loads(open(path).read())
    assert [entry["state"] for entry in after["shards"][15:]] == ["pending"] * 83
    assert all(entry["state"] == "collected" for entry in after["shards"][:15])


def test_pending_shard_with_unrecoverable_grouping_stays_silent(
    tmp_path, monkeypatch, capsys
):
    """A `pending` shard is never probed whatever its grouping: the skip
    comes before the grouping is even recovered, so an unrecoverable one
    draws no notice either -- its units simply stay outstanding."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    document = json.loads(open(payload["manifest_path"]).read())
    pending = document["shards"][0]
    pending["state"] = "pending"
    pending.pop("units")
    pending["units_sha256"] = "0" * 64
    open(payload["manifest_path"], "w").write(json.dumps(document))
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert _status_read_jobs(runner) == set(jobs[1:])  # shards 1, 2 only
    assert len(runner.argvs_matching("launch")) == launches
    assert "did not harvest" not in capsys.readouterr().err


def test_capacity_refused_submitted_shard_is_not_probed(tmp_path, monkeypatch, capsys):
    """A capacity refusal returns `launching` to `submitted` without
    clearing `launch_started_at`: the skip keys on the state, never on the
    timestamp, so such a shard is not probed either."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    document = json.loads(open(payload["manifest_path"]).read())
    refused = document["shards"][0]
    refused.update(
        state="submitted",
        launch_started_at="2026-12-01T00:00:00+00:00",
        launched_at=None,
    )
    open(payload["manifest_path"], "w").write(json.dumps(document))

    corners, _, _ = _harvest(tmp_path, request)

    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert _status_read_jobs(runner) == set(jobs[1:])  # shards 1, 2 only
    assert "did not harvest" not in capsys.readouterr().err


@pytest.mark.parametrize("state", ["launching", "collected"])
def test_launching_and_collected_shards_are_still_probed(
    tmp_path, monkeypatch, capsys, state
):
    """`launching` means `launch` started and the outcome is unknown, and a
    `collected` entry whose units the checkpoint does not hold may still be
    re-read: both keep probing -- harvested when `done`, announced when
    unreadable -- never carried forward unprobed like a never-launched one."""
    runner, request, payload = _harvest_fixture(tmp_path, monkeypatch)
    jobs = [s["job_id"] for s in payload["shards"]]
    document = json.loads(open(payload["manifest_path"]).read())
    for entry in document["shards"][:2]:
        entry["state"] = state
        entry["collected_at"] = "2026-12-01T00:00:00+00:00"
    open(payload["manifest_path"], "w").write(json.dumps(document))
    monkeypatch.setattr(sbh, "_STATUS_READ_BACKOFF_S", 0.0)
    failures = _failing_status(monkeypatch, [jobs[0]], failures=99)
    launches = len(runner.argvs_matching("launch"))

    corners, _, _ = _harvest(tmp_path, request)

    assert failures[jobs[0]] == sbh._STATUS_READ_ATTEMPTS
    assert _report_ids(corners) == {f"tt_1.800_{i}" for i in range(4, 10)}
    assert _status_read_jobs(runner) == set(jobs[1:])  # shard 0 never read OK
    assert len(runner.argvs_matching("launch")) == launches
    assert (
        f"klt sim: notice: --resume did not harvest shard 0 (job {jobs[0]}): "
        "status unreadable" in capsys.readouterr().err
    )
