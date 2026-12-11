"""``--capacity-retries`` on by default for a sharded request, end to end
through ``--batch-set`` (issue #9725).

Split from ``test_sim_batch_capacity_retry.py`` to keep it under the
file-size ceiling; the fake fleet and fixtures are imported from there and
from ``test_sim_batch``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from test_sim_batch import (
    _batch_request,
    _FakeClock,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _fleet, _LaunchAwareRunner

_REFUSED = 2

_real_sleep = time.sleep


def _one_unit_per_shard_set(tmp_path, monkeypatch, *, retries):
    """Run a one-member set shaped like the issue's: three units split into
    three one-unit shards, the first two launches refused for capacity, and
    no ``--capacity-retries`` on the set."""
    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    sleeps: list[float] = []
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: sleeps.append)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["corners"] = {"temperature_c": [25, 27, 39]}
    if retries is not None:
        request["batch"]["capacity_retries"] = retries
    for _ in range(_REFUSED):
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    out = tmp_path / "out"
    paths = [str(_write_request(tmp_path, request))]
    envelope = sim_set.run_sim_set(paths, outdir=str(out), max_units_per_job=1)
    (entry,) = envelope["requests"]
    report = json.loads(Path(entry["report"]).read_text())
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    return runner, sleeps, entry, report, manifest


@pytest.mark.parametrize(
    ("retries", "lost", "sleeps"),
    [(None, 0, [5.0]), (0, _REFUSED, [])],
    ids=["default", "opt-out"],
)
def test_a_sharded_member_recovers_refused_shards_unless_it_opts_out(
    tmp_path, monkeypatch, retries, lost, sleeps
):
    runner, seen_sleeps, entry, report, manifest = _one_unit_per_shard_set(
        tmp_path, monkeypatch, retries=retries
    )

    lost_count = sum(
        bool(c["diagnostics"]) and c["diagnostics"][0]["code"] == "lost_shard"
        for c in report["corners"]
    )
    assert lost_count == lost
    assert report["errored"] == lost
    assert report["passed"] == 3 - lost
    assert sum(shard["last_state"] == "done" for shard in entry["shards"]) == 3 - lost
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == 5 - lost
    # The set's own re-submit stays off: the member ran once either way.
    assert [member["attempts"] for member in manifest["requests"]] == [1]


def _cli_one_unit_per_shard_set(
    tmp_path,
    monkeypatch,
    capsys,
    flags,
    *,
    refusals=0,
    refuse_for_s=None,
    stubborn=False,
):
    """``klt sim --batch-set`` over a three-unit, one-unit-per-shard member,
    through the real CLI. ``refusals`` queues that many launch refusals;
    ``refuse_for_s`` refuses the first launched job for that many real
    seconds from its first launch (the fleet's capacity clearing mid-run)."""
    from klayout_tools.cli import main

    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    sleeps: list[float] = []
    if refuse_for_s is None:
        monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: sleeps.append)
    else:
        # A refusal in force for real seconds: sleep for real, but briefly.
        monkeypatch.setattr(sim_set, "CAPACITY_RETRY_BACKOFF_S", 0.01)
        monkeypatch.setattr(
            sb, "_abortable_sleep", lambda abort: lambda s: _real_sleep(min(s, 0.01))
        )
        first: list[float] = []

        def _in_force() -> bool:
            if not first:
                first.append(time.monotonic())
            return time.monotonic() - first[0] < refuse_for_s

        runner.flaky_count, runner.refuse_while = 1, _in_force
    if stubborn:
        runner.stubborn_message = _NO_CAPACITY
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["corners"] = {"temperature_c": [25, 27, 39]}
    for _ in range(refusals):
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    path = str(_write_request(tmp_path, request))
    argv = ["sim", "--batch-set", path, "--max-units-per-job", "1", *flags]
    code = main([*argv, "-o", str(tmp_path / "out"), "--format", "json"])
    envelope = json.loads(capsys.readouterr().out)
    (entry,) = envelope["requests"]
    report = json.loads(Path(entry["report"]).read_text()) if entry["report"] else None
    return code, runner, sleeps, entry, report


def test_a_set_member_waiting_out_a_refusal_is_not_stalled_while_a_retry_is_due(
    tmp_path, monkeypatch, capsys
):
    """A shard whose launch budget ran out on a capacity refusal is awaiting
    its retry pass, not stalled: the set must not finalize the member as
    ``not_launched`` while that pass can still recover it (issue #9725)."""
    code, runner, _, entry, report = _cli_one_unit_per_shard_set(
        tmp_path,
        monkeypatch,
        capsys,
        ["--wait-for-capacity", "0.5"],
        refuse_for_s=0.6,
    )

    assert entry["error"] is None
    assert entry["status"] == "not_checked"  # no measurement checks, no verdict
    assert report["passed"] == 3
    assert report["errored"] == 0
    # ``not_checked`` (no measurement checks) exits 4 by design; the point is
    # that the member's own report is in the aggregate, not ``report: null``.
    assert code == entry["exit_code"]
    assert sum(shard["last_state"] == "done" for shard in entry["shards"]) == 3


def _lost_corners(report):
    return sum(
        bool(c["diagnostics"]) and c["diagnostics"][0]["code"] == "lost_shard"
        for c in report["corners"]
    )


@pytest.mark.parametrize(
    ("flags", "lost", "launches", "sleeps"),
    [
        ([], 0, 5, [5.0]),
        (["--capacity-retries", "0"], _REFUSED, 3, []),
    ],
    ids=["omitted", "explicit-zero"],
)
def test_an_explicit_cli_zero_opts_a_set_member_out_of_the_retry_passes(
    tmp_path, monkeypatch, capsys, flags, lost, launches, sleeps
):
    """``--capacity-retries 0`` on ``--batch-set`` is not the omitted flag:
    the CLI's own single-pass opt-out reaches the sharded member too
    (issue #9725), as the request file's ``capacity_retries: 0`` does."""
    code, runner, seen_sleeps, entry, report = _cli_one_unit_per_shard_set(
        tmp_path, monkeypatch, capsys, flags, refusals=_REFUSED
    )

    assert _lost_corners(report) == lost
    assert report["errored"] == lost
    assert report["passed"] == 3 - lost
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == launches
    assert code == entry["exit_code"]


@pytest.mark.parametrize(
    ("flags", "launches", "sleeps"),
    [([], 6, [5.0, 10.0, 20.0]), (["--capacity-retries", "1"], 4, [5.0])],
    ids=["default-three", "explicit-one"],
)
def test_an_explicit_cli_count_is_the_set_members_number_of_passes(
    tmp_path, monkeypatch, capsys, flags, launches, sleeps
):
    """One shard stays refused for good: the run makes exactly as many retry
    passes as the CLI asked for, not the request default."""
    _, runner, seen_sleeps, entry, report = _cli_one_unit_per_shard_set(
        tmp_path, monkeypatch, capsys, flags, stubborn=True
    )

    assert _lost_corners(report) == 1
    assert seen_sleeps == sleeps
    assert len(runner.argvs_matching("launch")) == launches
    assert entry["error"] is None


@pytest.mark.parametrize(
    ("retries", "waited_s"), [(0, 30.0), (None, 155.0)], ids=["off", "default"]
)
def test_the_added_wait_of_the_default_passes_under_a_concurrency_cap(
    tmp_path, monkeypatch, retries, waited_s
):
    """Three shards refused for good, ``max_concurrent_jobs: 1``,
    ``capacity_wait_s: 10``. Under a cap each shard has its own wait budget,
    and a pass re-launches its shards one wave at a time, so the default's
    three passes add ``5 + 10 + 20`` s of backoff plus three waves of three
    10 s budgets each: 125 s, not three budgets (the figure the docs and the
    changelog state, issue #9725)."""

    def refused_for_good(runner):
        runner.flaky_count, runner.refuse_while = 3, lambda: True

    clock = _FakeClock()
    _, _, (corners, _, _) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=3,
        retries=retries,
        wait_s=10,
        max_concurrent=1,
        clock=clock,
        setup=refused_for_good,
    )

    assert all(corner["diagnostics"] for corner in corners)
    assert clock.now == waited_s


def test_a_job_awaiting_its_capacity_retry_is_not_stalled_until_it_launches():
    from klayout_tools.sim_set_runtime import _ShardTracker

    now = [0.0]
    tracker = _ShardTracker(clock=lambda: now[0])
    tracker.on_job("job-1")
    tracker.on_awaiting_retry("job-1", True)
    now[0] = 100.0

    assert tracker.stalled_job(10.0) is None
    assert tracker.pending_job() == "job-1"  # still pending, just not stalled
    tracker.on_awaiting_retry("job-1", False)  # launched: its window restarts
    assert tracker.stalled_job(10.0) is None
    now[0] = 111.0
    assert tracker.stalled_job(10.0) == "job-1"
    assert "awaiting_retry" not in tracker.summary(None)[0]
    tracker.on_awaiting_retry("unknown-job", True)  # never raises


def test_a_run_without_retry_passes_has_no_retry_to_await():
    from klayout_tools.sim_batch_observer import (
        JobObserver,
        observe_batch_jobs,
        retry_observer,
    )

    observer = JobObserver("member", on_awaiting_retry=lambda *_: None)
    with observe_batch_jobs(observer):
        assert retry_observer(3) is observer
        assert retry_observer(0).on_awaiting_retry is None
    assert retry_observer(0) is None
