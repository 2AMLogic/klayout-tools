"""``_CapacityWatch.start_retry_pass`` bookkeeping (issue #6535) and the
capacity heartbeat's named waiters (issue #9976).

``finished`` runs once per shard *attempt*, so ``--capacity-retries`` passes
used to count a retried shard done again and the ``K of M shards pending``
line went to 0 and then negative. The heartbeat throttled on the *number* of
waiting shards, so a shard that only replaced a waiter which had launched
could go unreported until a later retry; it now throttles on the *set* and
lists each waiter a run named, and the limit (with its pool error counts)
each refusal carries on both lines (issue #10848). Split from
``test_sim_batch.py`` (file-size ceiling), whose ``test_capacity_watch_*``
tests cover the rest of the class. The cadence tests inject ``monotonic`` to
control the 300s heartbeat throttle.
"""

from __future__ import annotations

import io
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_refusal import capacity_error
from test_sim_batch import _config

_REFUSED = sb.BatchError("refused", code="batch_no_capacity")
_HEARTBEAT = sb.BATCH_HEARTBEAT_INTERVAL_S


def _watch(total: int):
    now = [0.0]
    lines: list[str] = []
    watch = sb._CapacityWatch(total, monotonic=lambda: now[0], emit=lines.append)
    return watch, now, lines


def _pending(lines: list[str]) -> list[str]:
    """``"K of M"`` from each capacity-wait line, in emission order."""
    found = [re.search(r"(-?\d+ of \d+) shards pending", line) for line in lines]
    return [m.group(1) for m in found if m]


def test_capacity_watch_retry_passes_report_the_one_shard_still_pending():
    watch, now, lines = _watch(2)
    # Pass 1: shard 0 is refused and lost, shard 1 completes.
    watch.refused(0, _REFUSED)
    watch.finished(0)
    watch.finished(1)
    # Two retry passes in which shard 0 is refused again.
    for _ in range(2):
        now[0] += _HEARTBEAT
        watch.start_retry_pass([0])
        watch.refused(0, _REFUSED)
        watch.finished(0)

    assert _pending(lines) == ["2 of 2", "1 of 2", "1 of 2"]


def test_capacity_watch_retry_pass_counts_queued_shards_and_skips_siblings():
    watch, now, lines = _watch(4)
    for index in range(4):  # pass 1: shards 0-2 lost, shard 3 completed
        watch.finished(index)
    now[0] += _HEARTBEAT
    watch.start_retry_pass([0, 1, 2])  # all three queued, one worker running

    watch.refused(0, _REFUSED)  # only the running shard is waiting on a launch
    assert "3 of 4 shards pending, 1 waiting on a launch" in lines[-1]
    watch.finished(0)
    now[0] += _HEARTBEAT
    watch.refused(1, _REFUSED)
    assert "2 of 4 shards pending, 1 waiting on a launch" in lines[-1]
    watch.finished(1)
    now[0] += _HEARTBEAT
    watch.refused(2, _REFUSED)
    assert "1 of 4 shards pending, 1 waiting on a launch" in lines[-1]

    assert _pending(lines) == ["3 of 4", "2 of 4", "1 of 4"]


def test_capacity_watch_retry_pass_drops_stale_waiting_membership():
    watch, now, lines = _watch(3)
    watch.refused(0, _REFUSED)
    watch.refused(1, _REFUSED)
    assert "2 waiting on a launch" in lines[-1]
    watch.finished(2)
    now[0] += _HEARTBEAT
    # Shard 0 never reported back before the next pass began.
    watch.start_retry_pass([1])
    watch.refused(1, _REFUSED)

    # One shard outstanding, and shard 0's stale entry is not counted waiting.
    assert "1 of 3 shards pending, 1 waiting on a launch" in lines[-1]


def test_capacity_watch_retry_pass_keeps_the_heartbeat_throttle():
    watch, now, lines = _watch(2)
    watch.refused(0, _REFUSED)
    watch.finished(0)
    watch.finished(1)
    watch.start_retry_pass([0])

    now[0] += _HEARTBEAT - 1
    watch.refused(0, _REFUSED)  # same waiting count, interval not elapsed
    assert len(lines) == 1
    now[0] += 1
    watch.refused(0, _REFUSED)
    assert _pending(lines) == ["2 of 2", "1 of 2"]


def test_capacity_watch_retry_pass_leaves_progress_states_and_rate_alone():
    def drive(*, reset: bool) -> list[str]:
        watch, now, lines = _watch(3)
        watch.phase(0, "launching")
        watch.phase(0, "launched")
        watch.phase(1, "launching")
        now[0] += _HEARTBEAT
        watch.phase(1, "launched")
        watch.finished(0)
        watch.finished(1)
        watch.phase(2, "launching")
        watch.phase(2, "launch_refused")  # back to pending, as in a refusal
        watch.finished(2)
        now[0] += _HEARTBEAT
        if reset:
            watch.start_retry_pass([2])
        watch.phase(2, "launching")
        now[0] += _HEARTBEAT
        watch.phase(2, "launched")
        return lines

    with_reset = drive(reset=True)
    assert with_reset == drive(reset=False)
    assert "launch rate 0.2/min" in " ".join(with_reset)
    assert "3/3 launched" in with_reset[-1]


def test_capacity_watch_retry_pass_with_no_refused_shards_counts_all_finished():
    watch, now, lines = _watch(2)
    watch.finished(0)
    watch.finished(1)
    watch.start_retry_pass([])
    watch.refused(0, _REFUSED)
    assert _pending(lines) == ["0 of 2"]


_CAPPED = sb.BatchError("capped", code="batch_concurrency_cap")


def _heartbeat(pending: str, waiters: int, last: str, *named: str) -> str:
    """The capacity heartbeat; ``named`` are the waiters a run named."""
    tail = f"; waiting: {', '.join(named)}" if named else ""
    return (
        f"klt sim: waiting for capacity: {pending} shards pending, "
        f"{waiters} waiting on a launch (last refusal: {last}){tail}"
    )


def _waiter(index: int, code: str = "batch_no_capacity", *evidence: str) -> str:
    """``evidence`` is the waiter's limit and, for a Spot refusal, its pool
    error counts (issue #10848)."""
    return (
        f"shard {index} (klt-sim-{index}) [{', '.join((code, *evidence))}"
        ", capacity wait budget 600s]"
    )


def test_capacity_watch_names_a_waiter_that_replaces_one_which_launched():
    """Under a cap the next shard starts waiting right after the one before it
    launched: the number of waiting shards is unchanged, the set is not."""
    watch, now, lines = _watch(3)
    watch.refused(0, _REFUSED)
    watch.launched(0)
    watch.refused(1, _REFUSED)

    assert len(lines) == 2
    assert "1 waiting on a launch" in lines[1]
    watch.refused(1, _REFUSED)
    assert len(lines) == 2


def test_capacity_watch_lists_the_named_waiters_whenever_their_set_changes():
    """A waiter that launched leaves the list with the next refusal."""
    watch, now, lines = _watch(3)
    watch.refused(0, _REFUSED, job_id="klt-sim-0", capacity_wait_s=600)
    watch.refused(1, _CAPPED, job_id="klt-sim-1", capacity_wait_s=600)
    watch.launched(0)
    watch.refused(2, _REFUSED, job_id="klt-sim-2", capacity_wait_s=600)

    assert lines == [
        _heartbeat("3 of 3", 1, "batch_no_capacity", _waiter(0)),
        _heartbeat(
            "3 of 3",
            2,
            "batch_concurrency_cap",
            _waiter(0),
            _waiter(1, "batch_concurrency_cap"),
        ),
        _heartbeat(
            "3 of 3",
            2,
            "batch_no_capacity",
            _waiter(1, "batch_concurrency_cap"),
            _waiter(2),
        ),
    ]


def test_capacity_watch_keeps_the_corner_fleets_line_for_unnamed_waiters():
    """The corner fleet names no waiter: its line is what it was."""
    watch, now, lines = _watch(2)
    watch.refused(0, _REFUSED)
    watch.refused(1, _REFUSED)

    assert lines == [
        _heartbeat("2 of 2", 1, "batch_no_capacity"),
        _heartbeat("2 of 2", 2, "batch_no_capacity"),
    ]


def test_capacity_watch_forgets_a_named_waiter_once_its_shard_ends():
    """Shard 0's wait ended with it still unlaunched: shard 1's line names
    only shard 1."""
    watch, now, lines = _watch(2)
    watch.refused(0, _REFUSED, job_id="klt-sim-0", capacity_wait_s=600)
    now[0] += _HEARTBEAT
    watch.finished(0)
    watch.refused(1, _REFUSED, job_id="klt-sim-1", capacity_wait_s=600)

    assert lines == [
        _heartbeat("2 of 2", 1, "batch_no_capacity", _waiter(0)),
        _heartbeat("1 of 2", 1, "batch_no_capacity", _waiter(1)),
    ]


def test_simultaneous_terminal_refusals_and_heartbeat_print_complete_lines(
    monkeypatch, tmp_path
):
    class SlowStderr(io.StringIO):
        def write(self, text):
            size = super().write(text)
            if text != "\n":
                # Let another worker run before print writes its newline.
                time.sleep(0.01)
            return size

    stderr = SlowStderr()
    monkeypatch.setattr(sys, "stderr", stderr)
    config = _config(tmp_path, capacity_wait_s=0)
    watch = sb._CapacityWatch(3)
    start = Barrier(3)

    def report(index):
        start.wait(timeout=10)
        if index == 2:
            watch.refused(index, _REFUSED)
        else:
            watch.launch_abandoned(index, f"job-{index}", _REFUSED, config)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(report, range(3)))

    expected = [
        f"klt sim: shard {index} (job-{index}): launch refused [batch_no_capacity] "
        "-- no capacity wait budget (one attempt); shard left submitted, not launched"
        for index in range(2)
    ]
    expected.append(_heartbeat("3 of 3", 1, "batch_no_capacity"))
    assert sorted(stderr.getvalue().splitlines()) == sorted(expected)


# --------------------------------------------------------------------------- #
# A refusal's limit and pool error counts on both lines (issue #10848)
# --------------------------------------------------------------------------- #

_POOL_HEADER = "  pools that refused (this is diversification doing its job):"
_POOL_ROWS = f"""  attempt 1: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaaaaaa
    SpotInstanceCountLimitExceeded c7i.4xlarge/subnet-bbbbbbbb
  short by 1 — re-requesting in 5s
  attempt 2: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity m7i.4xlarge/subnet-aaaaaaaa
"""
_POOL_ERRORS = (
    "pool errors: InsufficientInstanceCapacity=2, SpotInstanceCountLimitExceeded=1"
)


def _refusal(limit: str, stdout: str = "") -> sb.BatchError:
    """A capacity refusal as a provisioner launch raises it, classified by
    ``capacity_error``: the limit and pool counts are its own, not the text's."""
    return capacity_error("error: refused", "sim", limit, stdout)


def _exhausted(exc: sb.BatchError) -> sb.BatchError:
    """What ``launch_job`` raises once the wait budget is spent: a new
    ``BatchError`` with no ``refusal`` of its own, chained to the refusal
    as ``raise ... from`` chains it."""
    wrapper = sb.BatchError(
        f"{exc} (capacity wait budget of 600s exhausted after 3 launch attempt(s))",
        code=exc.code,
    )
    wrapper.__cause__ = exc
    return wrapper


def _abandoned(
    index: int, why: str, *evidence: str, code: str = "batch_no_capacity"
) -> str:
    """``klt sim: shard <i> (<job>): launch refused [<code>] -- <why>; ...``
    with ``evidence`` in a parenthesized group of its own after the code."""
    limit = f" ({', '.join(evidence)})" if evidence else ""
    return (
        f"klt sim: shard {index} (klt-sim-{index}): launch refused [{code}]{limit}"
        f" -- {why}; shard left submitted, not launched"
    )


def test_launch_refused_line_names_the_limit_once_the_wait_budget_is_spent(tmp_path):
    """The budget-exhausted error has no ``refusal`` of its own: the limit is
    read through its cause."""
    watch, _, lines = _watch(2)
    config = _config(tmp_path, capacity_wait_s=600)

    watch.launch_abandoned(
        0, "klt-sim-0", _exhausted(_refusal("shared_vcpu_budget")), config
    )

    assert lines == [
        _abandoned(
            0, "capacity wait budget of 600s exhausted", "limit shared_vcpu_budget"
        )
    ]
    assert "pool errors" not in lines[0]


@pytest.mark.parametrize(
    ("wait_s", "limit", "code", "why"),
    [
        (
            0,
            "profile_vcpu_slice",
            "batch_no_capacity",
            "no capacity wait budget (one attempt)",
        ),
        (
            600,
            "instance_cap",
            "batch_concurrency_cap",
            "run-wide capacity wait budget of 600s exhausted",
        ),
    ],
)
def test_launch_refused_line_names_the_limit_when_nothing_can_be_waited(
    tmp_path, wait_s, limit, code, why
):
    """No retry follows: the run set no wait budget, or a shard reached after
    the run-wide one was spent makes a single attempt. Either raises the
    refusal itself; the instance cap's limit rides on its own code."""
    watch, _, lines = _watch(2)

    watch.launch_abandoned(
        0, "klt-sim-0", _refusal(limit), _config(tmp_path, capacity_wait_s=wait_s)
    )

    assert lines == [_abandoned(0, why, f"limit {limit}", code=code)]
    assert "pool errors" not in lines[0]


def test_launch_refused_line_carries_the_pool_error_counts_of_a_spot_refusal(tmp_path):
    watch, _, lines = _watch(2)
    exc = _exhausted(_refusal("spot_pools", _POOL_ROWS))

    watch.launch_abandoned(0, "klt-sim-0", exc, _config(tmp_path, capacity_wait_s=600))

    assert lines == [
        _abandoned(
            0,
            "capacity wait budget of 600s exhausted",
            "limit spot_pools",
            _POOL_ERRORS,
        )
    ]
    assert "subnet-" not in lines[0]


def test_launch_refused_line_omits_pool_errors_the_provisioner_did_not_print(tmp_path):
    """A Spot refusal whose final launch call printed no per-pool codes names
    the limit alone."""
    watch, _, lines = _watch(2)
    why = "no capacity wait budget (one attempt)"

    watch.launch_abandoned(
        0, "klt-sim-0", _refusal("spot_pools"), _config(tmp_path, capacity_wait_s=0)
    )

    assert lines == [_abandoned(0, why, "limit spot_pools")]


def test_waiting_line_names_the_limit_of_the_last_refusal():
    watch, now, lines = _watch(2)
    watch.refused(0, _refusal("shared_vcpu_budget"))
    now[0] += _HEARTBEAT
    watch.refused(0, _refusal("spot_pools", _POOL_ROWS))

    assert lines == [
        _heartbeat("2 of 2", 1, "batch_no_capacity, limit shared_vcpu_budget"),
        _heartbeat("2 of 2", 1, f"batch_no_capacity, limit spot_pools, {_POOL_ERRORS}"),
    ]
    assert "subnet-" not in lines[1]


def test_waiting_line_gives_each_named_waiter_its_own_limit():
    """Two slices wait on different limits: each entry carries its own, ahead
    of the budget its launch draws on."""
    watch, now, lines = _watch(3)
    watch.refused(
        0, _refusal("spot_pools", _POOL_ROWS), job_id="klt-sim-0", capacity_wait_s=600
    )
    now[0] += _HEARTBEAT
    watch.refused(
        1, _refusal("shared_vcpu_budget"), job_id="klt-sim-1", capacity_wait_s=300
    )

    spot = (
        f"shard 0 (klt-sim-0) [batch_no_capacity, limit spot_pools, {_POOL_ERRORS}"
        ", capacity wait budget 600s]"
    )
    assert lines == [
        _heartbeat(
            "3 of 3",
            1,
            f"batch_no_capacity, limit spot_pools, {_POOL_ERRORS}",
            spot,
        ),
        _heartbeat(
            "3 of 3",
            2,
            "batch_no_capacity, limit shared_vcpu_budget",
            spot,
            "shard 1 (klt-sim-1) [batch_no_capacity, limit shared_vcpu_budget"
            ", capacity wait budget 300s]",
        ),
    ]


def test_capacity_lines_read_as_before_for_a_refusal_with_no_evidence(tmp_path):
    """A refusal that carries no structured evidence leaves both lines as they
    were, wrapped in a budget-exhausted error or not: the ``launch refused
    [<code>] --`` and ``(last refusal: <code>`` prefixes gain nothing."""
    plain = sb.BatchError("refused", code="batch_no_capacity")
    watch, _, lines = _watch(2)

    watch.launch_abandoned(0, "klt-sim-0", plain, _config(tmp_path, capacity_wait_s=0))
    watch.launch_abandoned(
        1, "klt-sim-1", _exhausted(plain), _config(tmp_path, capacity_wait_s=600)
    )
    watch.refused(0, _exhausted(plain), job_id="klt-sim-0", capacity_wait_s=600)

    assert lines == [
        _abandoned(0, "no capacity wait budget (one attempt)"),
        _abandoned(1, "capacity wait budget of 600s exhausted"),
        _heartbeat("2 of 2", 1, "batch_no_capacity", _waiter(0)),
    ]
