"""A capped shard's capacity-wait budget starts with its own launch (issue #8558).

``capacity_wait_s`` was one deadline measured from the start of the run
(#4018, written for all-shards-at-once fan-out). A run capped by
``batch.max_concurrent_jobs`` dispatches its shards one at a time, so once
that deadline was spent every later shard that met a fleet-cap refusal made a
single no-wait attempt and came back ``lost_shard``: nothing on stderr said
so, the launch summary could read ``0 pending``, and the dispatch moved on.
Under a cap the budget now starts when the shard's own launch does; uncapped
fan-out keeps the run-wide deadline. Every refusal that ends a shard's launch
is named on stderr, and the end-of-run summary counts the shards that never
launched.

Fakes come from ``test_sim_batch``; the launch-aware runner and the ``_fleet``
helper from ``test_sim_batch_capacity_retry``. Also the capacity wait a shard
reports (issue #9729): the budget as configured, never its remaining share.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

import test_sim_batch_capacity_retry as retry_tests
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_capacity import CapacityWait
from test_sim_batch import (
    FAKE_BUCKET,
    _config,
    _corner_points,
    _FakeClock,
    _FakeRunner,
    _grade_shard_reports,
    _measurements_spec,
    _provision_script,
    _SbTime,
    _shard_resume_fixture,
    _sharded_set_request,
    _unlaunch,
    _write_body,
)
from test_sim_batch_capacity_retry import (
    _NO_CAPACITY,
    _fleet,
    _LaunchAwareRunner,
    _lost,
    _watch_lines,
)

#: ``klt sim: shard <i> (<job>): launch refused [<code>] -- <reason>; ...``,
#: with the refusal's limit in a group of its own after the code when the
#: refusal carries one (issue #10848); ``None`` when it does not.
_REFUSAL_LINE = re.compile(
    r"^klt sim: shard (\d+) \((klt-sim-[0-9a-f]+)\): launch refused "
    r"\[(\w+)\](?: \(([^)]*)\))? -- (.+); shard left submitted, not launched, "
)


def _refusal_lines(lines: list[str]) -> list[tuple[str, str, str, str | None, str]]:
    found = []
    for line in lines:
        match = _REFUSAL_LINE.match(line)
        if match:
            found.append(match.groups())
    return found


def _shard_map(tmp_path) -> dict[int, dict]:
    shards = json.loads((tmp_path / "artifacts" / "batch-shards.json").read_text())
    return {entry["index"]: entry for entry in shards["shards"]}


# --------------------------------------------------------------------------- #
# The budget clock: per shard under a cap, run-wide for fan-out
# --------------------------------------------------------------------------- #


def _long_session(monkeypatch, clock: _FakeClock, *, jump_s: float) -> None:
    """Jump ``clock`` by ``jump_s`` once the first shard's outputs are
    collected: a session whose run-wide budget is long spent by the time its
    one worker reaches the next shard."""

    class _JumpRunner(_LaunchAwareRunner):
        jumped = False

        def __call__(self, argv, timeout_s):
            if (
                not self.jumped
                and "outputs/" in " ".join(argv)
                and "--recursive" in argv
            ):
                self.jumped = True
                clock.now += jump_s
            return super().__call__(argv, timeout_s)

    monkeypatch.setattr(retry_tests, "_LaunchAwareRunner", _JumpRunner)


def _refuse_the_second_launch(runner) -> None:
    runner.queue("launch", fake_completed())
    runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))


def test_a_capped_shard_launched_past_the_run_wide_budget_still_waits_out_a_refusal(
    tmp_path, monkeypatch
):
    # Three shards on one worker, --wait-for-capacity 600: shard 0 is collected
    # at t=700 s and shard 1's launch is refused once right then.
    clock = _FakeClock()
    _long_session(monkeypatch, clock, jump_s=700.0)
    lines, _ = _watch_lines(monkeypatch, clock)

    runner, _, (corners, _, environment) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=3,
        wait_s=600,
        clock=clock,
        setup=_refuse_the_second_launch,
    )

    assert clock.now >= 700.0  # the session outlived the run-wide budget
    assert _lost(corners) == [False, False, False]
    assert not environment.get("unlaunched_shards")
    assert len(runner.argvs_matching("launch")) == 4  # shard 1: refused, relaunched
    assert [s for s in clock.sleeps if s >= 15.0] == [30.0]  # one backoff
    assert any("waiting for capacity" in line for line in lines)


def _fleet_run(tmp_path, monkeypatch, clock, *, hosts, max_concurrent, wait_s):
    """A ``_BatchFleetRun`` built directly, nothing dispatched: its watch
    lines collected and ``sim_batch``'s clock on ``clock``."""
    lines, _ = _watch_lines(monkeypatch, clock)
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    fleet = sb._BatchFleetRun(
        config=_config(
            tmp_path, capacity_wait_s=wait_s, max_concurrent_jobs=max_concurrent
        ),
        manifest=None,
        shards=sim._shard_corner_points(_corner_points(hosts), hosts),
        netlist_path="body.spice",
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path),
        request={},
        measurements_spec=_measurements_spec(),
        request_dir=None,
    )
    return fleet, lines


@pytest.mark.parametrize(
    ("max_concurrent", "per_shard"),
    [(1, True), (2, True), (3, False), (None, False)],
)
def test_the_budget_clock_is_per_shard_only_when_the_cap_queues_shards(
    tmp_path, monkeypatch, max_concurrent, per_shard
):
    clock = _FakeClock()
    fleet, _ = _fleet_run(
        tmp_path, monkeypatch, clock, hosts=3, max_concurrent=max_concurrent, wait_s=600
    )

    clock.now = 250.0
    assert fleet.shard_config().capacity_wait_s == (600.0 if per_shard else 350.0)

    clock.now = 700.0  # the run-wide deadline is spent
    assert fleet.shard_config().capacity_wait_s == (600.0 if per_shard else 0.0)
    assert fleet.budget_spent.is_set() is (not per_shard)


def test_a_shards_launch_budget_never_rewrites_the_configured_one(
    tmp_path, monkeypatch
):
    # Issue #9729: an uncapped shard launched 250 s into the run may wait only
    # the 350 s left, but the capacity wait it reports is the configured 600 s.
    clock = _FakeClock()
    fleet, _ = _fleet_run(
        tmp_path, monkeypatch, clock, hosts=3, max_concurrent=None, wait_s=600
    )
    fleet.config = replace(fleet.config, capacity_wait=CapacityWait(600.0, "flag"))

    clock.now = 250.0
    shard_config = fleet.shard_config()

    assert shard_config.capacity_wait_s == 350.0
    assert shard_config.capacity_wait == CapacityWait(600.0, "flag")


@pytest.mark.parametrize("max_concurrent", [1, None])
def test_no_capacity_wait_is_still_a_single_attempt(
    tmp_path, monkeypatch, max_concurrent
):
    clock = _FakeClock()
    fleet, _ = _fleet_run(
        tmp_path, monkeypatch, clock, hosts=3, max_concurrent=max_concurrent, wait_s=0
    )

    clock.now = 700.0
    assert fleet.shard_config().capacity_wait_s == 0.0
    assert not fleet.budget_spent.is_set()


def test_a_retry_pass_under_a_cap_gives_each_queued_shard_its_own_budget(
    tmp_path, monkeypatch
):
    # One worker, --wait-for-capacity 100: both shards are refused for the
    # whole of pass 1 and the retry pass, so each must spend its own 100 s
    # budget in each pass (a run-wide deadline would leave the second shard a
    # no-wait attempt in both).
    clock = _FakeClock()
    _, _, (corners, _, _) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=2,
        refusals=[_NO_CAPACITY] * 20,
        retries=1,
        wait_s=100,
        clock=clock,
    )

    assert _lost(corners) == [True, True]
    # Two shards x two passes, each backing off for 70 s of its own 100 s
    # budget (its last attempt keeps 30 s to answer, #12243), plus the retry
    # pass's 5 s backoff (poll sleeps are 0 s).
    assert sum(clock.sleeps) == pytest.approx(285.0)


# --------------------------------------------------------------------------- #
# Every refusal that ends a shard's launch is named on stderr
# --------------------------------------------------------------------------- #


def test_a_refusal_with_no_budget_names_the_shard_its_job_and_the_code(
    tmp_path, monkeypatch
):
    clock = _FakeClock()
    lines, _ = _watch_lines(monkeypatch, clock)

    _, _, (corners, _, environment) = _fleet(
        tmp_path, monkeypatch, hosts=2, refusals=[_NO_CAPACITY], clock=clock
    )

    assert _lost(corners) == [True, False]
    assert environment["unlaunched_shards"] == 1
    ((index, job_id, code, limit, reason),) = _refusal_lines(lines)
    assert (index, code) == ("0", "batch_no_capacity")
    assert reason == "no capacity wait budget (one attempt)"
    assert limit == "limit spot_pools"
    assert job_id == _shard_map(tmp_path)[0]["job_id"]


def test_a_refusal_waited_out_then_exhausted_is_named_too(tmp_path, monkeypatch):
    clock = _FakeClock()
    lines, _ = _watch_lines(monkeypatch, clock)

    _, _, (corners, _, _) = _fleet(
        tmp_path,
        monkeypatch,
        hosts=2,
        refusals=[_NO_CAPACITY] * 20,
        wait_s=100,
        clock=clock,
    )

    assert _lost(corners) == [True, True]
    assert [(i, c, e, r) for i, _, c, e, r in _refusal_lines(lines)] == [
        (
            "0",
            "batch_no_capacity",
            "limit spot_pools",
            "capacity wait budget of 100s exhausted",
        ),
        (
            "1",
            "batch_no_capacity",
            "limit spot_pools",
            "capacity wait budget of 100s exhausted",
        ),
    ]
    jobs = {job for _, job, _, _, _ in _refusal_lines(lines)}
    assert jobs == {
        _shard_map(tmp_path)[0]["job_id"],
        _shard_map(tmp_path)[1]["job_id"],
    }
    # The in-progress line is still there for the waits themselves.
    assert any("waiting for capacity" in line for line in lines)


def _refuse_launch(monkeypatch) -> None:
    """Every shard's job fails at its launch with a capacity refusal; the
    status probe a lost shard's reason carries answers ``unknown``."""

    def _refused(**_kwargs):
        raise sb.BatchError(
            "error: no capacity in any of the 30 pools", code="batch_no_capacity"
        )

    monkeypatch.setattr(sb, "_run_batch_job", _refused)
    runner = _FakeRunner()
    runner.default = fake_completed(returncode=1, stderr="NoSuchKey")
    monkeypatch.setattr(sb, "_run_subprocess", runner)


def test_a_refusal_after_the_run_wide_deadline_names_that_deadline(
    tmp_path, monkeypatch
):
    # Uncapped fan-out keeps the run-wide deadline: a shard reached once it is
    # spent launches once, without waiting.
    clock = _FakeClock()
    fleet, lines = _fleet_run(
        tmp_path, monkeypatch, clock, hosts=2, max_concurrent=None, wait_s=600
    )
    _refuse_launch(monkeypatch)
    clock.now = 700.0
    (shard_1,) = sim._shard_corner_points(_corner_points(2), 2)[1:]

    (corner,), _, _ = fleet.run_shard_points(shard_1)

    assert corner["status"] == "error"
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "lost_shard"
    assert diagnostic["cause_code"] == "batch_no_capacity"
    assert "run-wide capacity wait budget of 600s exhausted" in diagnostic["message"]
    ((index, job_id, code, limit, reason),) = _refusal_lines(lines)
    assert (index, code) == ("1", "batch_no_capacity")
    assert reason == "run-wide capacity wait budget of 600s exhausted"
    # This refusal was raised in memory, unclassified: it carries no limit,
    # and the line reads as it did before one was printed.
    assert limit is None
    # The id is the job this run minted for the shard, with or without a shard
    # map -- the same one the lost-shard diagnostic carries.
    assert f"[remote job {job_id}:" in diagnostic["message"]


# --------------------------------------------------------------------------- #
# End of run: the summary counts what never launched, the exit is non-zero
# --------------------------------------------------------------------------- #


def test_the_end_of_run_summary_counts_shards_that_never_launched(
    tmp_path, monkeypatch, capsys
):
    clock = _FakeClock()
    lines, _ = _watch_lines(monkeypatch, clock)

    _, _, (_, _, environment) = _fleet(
        tmp_path, monkeypatch, hosts=2, refusals=[_NO_CAPACITY], clock=clock
    )

    assert environment["unlaunched_shards"] == 1
    summaries = [line for line in lines if "never launched" in line]
    assert summaries == [
        "klt sim: shards 1/2 launched, 0 launching, 0 pending, 1 never launched, "
        "1 collected"
    ]
    err = capsys.readouterr().err
    assert "1 of 2 batch job(s) were submitted but never launched" in err
    assert f"shard map: {tmp_path / 'artifacts' / 'batch-shards.json'}" in err


def test_the_summary_is_not_repeated_when_every_shard_launched(tmp_path, monkeypatch):
    clock = _FakeClock()
    lines, _ = _watch_lines(monkeypatch, clock)

    _, _, (corners, _, _) = _fleet(
        tmp_path, monkeypatch, hosts=2, refusals=[_NO_CAPACITY], wait_s=600, clock=clock
    )

    assert _lost(corners) == [False, False]
    assert not [line for line in lines if "never launched" in line]


def test_a_run_that_leaves_a_shard_unlaunched_exits_non_zero_naming_the_shard(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main
    from klayout_tools.cli.sim_cmd import EXIT_CORNER_ERRORED

    runner, _, _ = _shard_resume_fixture(tmp_path, monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    _write_body(tmp_path)
    path = _sharded_set_request(tmp_path, "req.json")

    # ``--capacity-retries 0`` keeps the refusal final; the default (#9725)
    # would recover the shard in a retry pass.
    assert (
        main(["sim", path, "--capacity-retries", "0", "--format", "json"])
        == EXIT_CORNER_ERRORED
    )

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    lost = [c for c in report["corners"] if c["status"] == "error"]
    assert len(lost) == 2  # one two-unit shard
    assert all(c["diagnostics"][0]["code"] == "lost_shard" for c in lost)
    ((index, job_id, code, limit, _),) = _refusal_lines(captured.err.splitlines())
    assert index in {"0", "1"} and code == "batch_no_capacity" and job_id
    assert limit == "limit spot_pools"
    assert "1 of 2 batch job(s) were submitted but never launched" in captured.err


# --------------------------------------------------------------------------- #
# A resumed run: the progress view can finish before a refusal lands
# --------------------------------------------------------------------------- #

_FINAL_PROGRESS = "klt sim: shards 2/2 launched, 0 launching, 0 pending, 1 collected"
_NEVER_LAUNCHED = (
    "klt sim: shards 1/2 launched, 0 launching, 0 pending, 1 never launched, "
    "1 collected"
)


def _resume_two_launched_shards(tmp_path, monkeypatch, *, expire_shard_1, refuse):
    """Both shards of a finished two-shard run reset to ``launched`` and
    resumed under a cap of one, so shard 0 re-attaches and collects before
    shard 1 starts. ``expire_shard_1`` takes shard 1's job out of the bucket
    (resume submits a replacement); ``refuse`` makes the fleet refuse that
    launch for capacity. Returns ``(lines, environment)`` of the resume."""
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    fleet()
    _unlaunch(manifest_path, 0, "launched")
    old_job = _unlaunch(manifest_path, 1, "launched")
    if expire_shard_1:
        runner.queue(
            f"{old_job}/job.json", fake_completed(returncode=1, stderr="NoSuchKey")
        )
    if refuse:
        runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    lines, _ = _watch_lines(monkeypatch, _FakeClock())
    request = {
        "netlist": "body.spice",
        "batch": {
            "bucket": FAKE_BUCKET,
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
            "max_concurrent_jobs": 1,
            "capacity_retries": 0,  # a refused replacement stays unlaunched
        },
    }
    _, _, environment = fleet(resume=True, request=request)
    return lines, environment


def test_the_summary_counts_a_replacement_refused_after_the_progress_view_finished(
    tmp_path, monkeypatch
):
    lines, environment = _resume_two_launched_shards(
        tmp_path, monkeypatch, expire_shard_1=True, refuse=True
    )

    assert environment["unlaunched_shards"] == 1
    # Shard 0's collect read as "nothing pending" -- shard 1 was still seeded
    # ``launched`` -- so the final progress line printed before the refusal.
    final = [i for i, line in enumerate(lines) if line.startswith(_FINAL_PROGRESS)]
    assert len(final) == 1
    assert [line for line in lines if "never launched" in line] == [_NEVER_LAUNCHED]
    assert final[0] < lines.index(_NEVER_LAUNCHED)


def test_a_healthy_resume_prints_no_never_launched_summary(tmp_path, monkeypatch):
    lines, environment = _resume_two_launched_shards(
        tmp_path, monkeypatch, expire_shard_1=False, refuse=False
    )

    assert not environment.get("unlaunched_shards")
    assert not [line for line in lines if "never launched" in line]


def test_the_watch_summary_reads_the_end_states_not_whether_the_final_line_printed():
    lines: list[str] = []
    watch = sb._CapacityWatch(2, emit=lines.append)
    watch.seed(0, "launched")
    watch.seed(1, "launched")
    watch.finished(0)  # shard 0 collected: nothing pending, the final line prints
    assert lines[-1].startswith(_FINAL_PROGRESS)
    watch.phase(1, "launching")  # shard 1's replacement ...
    watch.phase(1, "launch_refused")  # ... is refused: back to ``submitted``
    watch.finished(1)

    watch.summary()

    assert lines[-1] == _NEVER_LAUNCHED
