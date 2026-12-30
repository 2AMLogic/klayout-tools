"""The stderr line for a single job's waited-out capacity refusal (issue #10649).

A one-job ``klt sim`` launch (``--submit-only``, the blocking corner path, a
deck list, a command list) retried a refused ``launch`` under
``--wait-for-capacity`` without printing anything. The provisioner's reason,
actionable from the first attempt, surfaced only once the whole budget was
spent, and never when a later retry succeeded. A sharded run has
``_CapacityWatch``'s heartbeat; a launch that ran alone had no reporter.
``launch_single_job`` now hands ``launch_job`` an ``on_refusal`` of its own
(``_SingleJobRefusal``) and prints one line per refusal it is about to wait
out -- ``klt sim: waiting for capacity: job <id>: launch refused [<code>] --
<reason>; attempt <n>, <left>s of <budget>s capacity wait left`` -- on the
first refusal, when the reason changes, and otherwise at the sharded
heartbeat's interval.

Fakes come from ``test_sim_batch`` (the runner and the clock), the deck-list
fleet from ``test_sim_decks_capacity_provenance`` and the command-list
transport from ``test_sim_commands``. The clock-level tests capture stderr
inside the sleep hook: the line precedes the backoff it announces.
"""

from __future__ import annotations

import errno
import io
import json
import os
import sys

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim import run_sim
from klayout_tools.sim_batch_capacity_watch import _SingleJobRefusal
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from klayout_tools.sim_batch_refusal import REASON_LIMIT as _REASON_LIMIT
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _queue_refusals,
    _SbTime,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_commands import _approvals, _request, _unit_outputs
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run

_HEARTBEAT = sb.BATCH_HEARTBEAT_INTERVAL_S

#: ``klt sim: waiting for capacity: job <id>: launch refused [<code>] --
#: <the provisioner's reason, as klt classified it>; attempt <n>, <left>s of
#: <budget>s capacity wait left``.
_WAIT_LINE = (
    "klt sim: waiting for capacity: job {job}: launch refused "
    "[batch_no_capacity] -- {reason}; attempt {attempt}, {left}s of {budget}s "
    "capacity wait left"
)


def _reason(stderr: str, limit: str | None = None) -> str:
    """A refusal as ``launch_job`` reports it: klt's label and the
    provisioner's stderr, with the limit a resolved image profile lets klt
    read it as (``None`` for a bare config)."""
    classified = f" (image profile sim: {limit})" if limit else ""
    return f"batch-fleet-provision.sh launch failed (exit 1): {stderr}{classified}"


_SPOT_LIMIT = "no instance from the Spot pools; no per-pool error codes were printed"
#: As a bare ``launch_job`` sees each refusal (no image profile to classify by).
_SPOT = _reason(_CAPACITY_REFUSAL)
_VCPU = _reason(_VCPU_REFUSAL)
#: As a ``klt sim`` launch sees it: classified against the ``sim`` profile.
_SPOT_REASON = _reason(_CAPACITY_REFUSAL, _SPOT_LIMIT)
_VCPU_REASON = _reason(_VCPU_REFUSAL, "shared vCPU budget exceeded")


def _wait_line(
    reason: str, attempt: int, left: int, *, job: str = "job-1", budget: int = 600
) -> str:
    return _WAIT_LINE.format(
        job=job, reason=reason, attempt=attempt, left=left, budget=budget
    )


def _wait_lines(err: str) -> list[str]:
    """The capacity lines of a stderr capture, in order."""
    return [line for line in err.splitlines() if "waiting for capacity" in line]


# --------------------------------------------------------------------------- #
# The reporter
# --------------------------------------------------------------------------- #


def test_a_refusal_prints_at_once_and_repeats_only_on_change_or_after_the_heartbeat():
    now = [0.0]
    lines: list[str] = []
    report = _SingleJobRefusal(
        "klt-sim-1", 600.0, monotonic=lambda: now[0], emit=lines.append
    )
    spot = sb.BatchError("no capacity in any of the 30 pools", code="batch_no_capacity")
    vcpu = sb.BatchError("exceeds BATCH_MAX_VCPU=224", code="batch_no_capacity")

    report(spot, 1)
    now[0] = 15.0
    report(spot, 2)  # same reason inside the interval
    now[0] = 45.0
    report(vcpu, 3)  # a changed reason, at the next attempt
    now[0] = 105.0
    report(vcpu, 4)  # same reason 60 s after the last line
    now[0] = 345.0
    report(vcpu, 5)  # same reason, the interval elapsed

    assert lines == [
        _wait_line("no capacity in any of the 30 pools", 1, 600, job="klt-sim-1"),
        _wait_line("exceeds BATCH_MAX_VCPU=224", 3, 555, job="klt-sim-1"),
        _wait_line("exceeds BATCH_MAX_VCPU=224", 5, 255, job="klt-sim-1"),
    ]


def test_a_multiline_provisioner_message_is_one_stderr_line(capsys):
    """The recovery hint, advice for an error that ended the run, stays out."""
    _SingleJobRefusal("klt-sim-2", 600.0)(
        sb.BatchError(
            "error: first line\n   second  line\n",
            code="batch_no_capacity",
            recovery_hint="Resubmit by hand.",
        ),
        1,
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        captured.err
        == _wait_line("error: first line second line", 1, 600, job="klt-sim-2") + "\n"
    )


def _reported_reason(detail: str) -> str:
    """``detail`` as the first refusal's line gives it."""
    lines: list[str] = []
    _SingleJobRefusal("job-1", 600.0, monotonic=lambda: 0.0, emit=lines.append)(
        sb.BatchError(detail, code="batch_no_capacity"), 1
    )
    [line] = lines
    before, after = _wait_line("@", 1, 600).split("@")
    assert line.startswith(before) and line.endswith(after)
    return line[len(before) : -len(after)]


def test_a_provisioner_message_cannot_drive_the_terminal():
    detail = "error:\x1b[2J no\x08\x07 capacity\x9b31m \u2014 caf\u00e9\x00"

    assert _reported_reason(detail) == "error: [2J no capacity 31m \u2014 caf\u00e9"


def test_a_long_provisioner_message_keeps_its_ends_and_counts_what_it_drops():
    half = _REASON_LIMIT // 2
    at_limit = "a" * half + "z" * half

    assert _reported_reason(at_limit) == at_limit
    assert _reported_reason("a" * half + "m" * 7 + "z" * half) == (
        "a" * half + " ... [7 characters omitted] ... " + "z" * half
    )


# --------------------------------------------------------------------------- #
# launch_single_job: launch_job with the reporter wired in
# --------------------------------------------------------------------------- #


def _launch(tmp_path, capsys, refusals: list[str], *, launch, **kwargs) -> list[str]:
    """``launch`` on ``refusals`` -- one provisioner message per refused
    attempt, then a launch that succeeds -- returning stderr as it stood at
    the start of each backoff: what a user sees by the time the sleep begins."""
    runner = _FakeRunner()
    clock = _FakeClock()
    at_backoff: list[str] = []

    def sleep(seconds: float) -> None:
        at_backoff.append(capsys.readouterr().err)
        clock.sleep(seconds)

    for stderr in refusals:
        runner.queue("launch", fake_completed(returncode=1, stderr=stderr))
    launch(
        _config(tmp_path, capacity_wait_s=600.0),
        "job-1",
        runner=runner,
        sleep=sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
        **kwargs,
    )
    return at_backoff


def test_launch_single_job_names_each_refusal_it_waits_out(tmp_path, capsys):
    # Backoffs of 15, 30, 60, 120, 240 s, then the 135 s the budget has left.
    at_backoff = _launch(
        tmp_path,
        capsys,
        refusals=[_CAPACITY_REFUSAL] * 2 + [_VCPU_REFUSAL] * 4,
        launch=sb.launch_single_job,
    )

    assert at_backoff == [
        _wait_line(_SPOT, 1, 600) + "\n",  # the first refusal, before any backoff
        "",  # the same reason 15 s later
        _wait_line(_VCPU, 3, 555) + "\n",  # a changed reason, at the next attempt
        "",  # 60 s on
        "",  # 180 s on
        _wait_line(_VCPU, 6, 135) + "\n",  # a heartbeat interval since the last line
    ]
    final = capsys.readouterr()
    assert final.out == ""
    assert final.err == ""


def test_launch_single_job_leaves_reporting_to_a_supplied_on_refusal(tmp_path, capsys):
    seen: list[int] = []

    at_backoff = _launch(
        tmp_path,
        capsys,
        refusals=[_CAPACITY_REFUSAL] * 2,
        launch=sb.launch_single_job,
        on_refusal=lambda exc, attempts: seen.append(attempts),
    )

    assert seen == [1, 2]  # a fleet shard's watch reports it; nothing is doubled
    assert at_backoff == ["", ""]


def test_launch_job_on_its_own_reports_nothing(tmp_path, capsys):
    """The callers that print nothing today (``klt drc``, ``klt lvs``, ...)
    keep printing nothing."""

    at_backoff = _launch(
        tmp_path, capsys, refusals=[_CAPACITY_REFUSAL] * 2, launch=sb.launch_job
    )

    assert at_backoff == ["", ""]


def test_a_refusal_that_ends_the_launch_is_not_announced_as_waited_out(
    tmp_path, capsys
):
    """The third refusal leaves no time for another attempt to answer (issue
    #12243): no backoff follows it, and the error envelope reports it."""
    runner = _FakeRunner()
    clock = _FakeClock()
    _queue_refusals(runner, 10)

    with pytest.raises(sb.BatchError, match="exhausted after 3 launch attempt"):
        sb.launch_single_job(
            _config(tmp_path, capacity_wait_s=100.0),
            "job-1",
            runner=runner,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
        )

    assert _wait_lines(capsys.readouterr().err) == [
        _wait_line(_SPOT, 1, 100, budget=100)
    ]


class _UnwritableForTheWait(io.StringIO):
    """A stderr on which every capacity line fails with ``error``. Like a
    capture it has no descriptor, so nothing real is pointed elsewhere."""

    def __init__(self, error: OSError) -> None:
        super().__init__()
        self.error = error
        self.refused = 0

    def write(self, text: str) -> int:
        if "waiting for capacity" in text:
            self.refused += 1
            raise self.error
        return super().write(text)


def _launch_through_refusals(tmp_path) -> int:
    """Three refusals, each with a new reason so each is reported, then a
    launch: the number of launch attempts made."""
    runner = _FakeRunner()
    clock = _FakeClock()
    for stderr in (_CAPACITY_REFUSAL, _VCPU_REFUSAL, _CAPACITY_REFUSAL):
        runner.queue("launch", fake_completed(returncode=1, stderr=stderr))
    sb.launch_single_job(
        _config(tmp_path, capacity_wait_s=600.0),
        "job-1",
        runner=runner,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )
    return len(runner.argvs_matching("launch"))


@pytest.mark.parametrize(
    "error",
    [BrokenPipeError(errno.EPIPE, "gone"), OSError(errno.ENOSPC, "full")],
    ids=["reader-gone", "disk-full"],
)
def test_a_line_that_cannot_be_written_does_not_stop_the_launch(
    tmp_path, monkeypatch, error
):
    stderr = _UnwritableForTheWait(error)
    monkeypatch.setattr(sys, "stderr", stderr)

    assert _launch_through_refusals(tmp_path) == 4
    assert stderr.refused == 3


def test_a_stderr_pipe_whose_reader_left_is_silenced_for_the_exit_flush(
    tmp_path, monkeypatch
):
    """The undelivered line stays buffered, and the interpreter's flush at
    exit would fail on it (exit 120): closing the stream flushes the same way."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    with (
        open(write_end, "w", buffering=1, encoding="utf-8") as stderr,
        monkeypatch.context() as patched,
    ):
        patched.setattr(sys, "stderr", stderr)
        assert _launch_through_refusals(tmp_path) == 4


# --------------------------------------------------------------------------- #
# Every klt sim path that launches one job
# --------------------------------------------------------------------------- #


def _on_fake_clock(monkeypatch, runner) -> None:
    """``sim_batch``'s transport and clock on the fakes: a capacity backoff
    never really sleeps and the budget a line names is exact."""
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb, "time", _SbTime(_FakeClock()))


def _submit_only(tmp_path, monkeypatch, capsys, runner: _FakeRunner, out: str):
    """The issue's command: returns the JSON receipt on stdout and stderr."""
    _on_fake_clock(monkeypatch, runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    argv = [
        "sim",
        str(path),
        "--backend",
        "batch",
        "--submit-only",
        "--wait-for-capacity",
        "600",
        "--format",
        "json",
        "-o",
        str(tmp_path / out),
    ]

    assert main(argv) == 0

    captured = capsys.readouterr()
    return json.loads(captured.out), captured.err


def test_submit_only_keeps_its_json_stdout_and_names_the_wait_on_stderr(
    tmp_path, monkeypatch, capsys
):
    clean, quiet = _submit_only(tmp_path, monkeypatch, capsys, _FakeRunner(), "clean")
    runner = _FakeRunner()
    _queue_refusals(runner, 2)

    waited, err = _submit_only(tmp_path, monkeypatch, capsys, runner, "waited")

    volatile = {"job_id", "job_uri", "launched_at"}  # a new job each time
    assert {k: v for k, v in waited.items() if k not in volatile} == {
        k: v for k, v in clean.items() if k not in volatile
    }
    assert len(runner.argvs_matching("launch")) == 3
    assert _wait_lines(quiet) == []
    # The second refusal repeated the first inside the heartbeat interval.
    assert _wait_lines(err) == [_wait_line(_SPOT_REASON, 1, 600, job=waited["job_id"])]


def test_submit_only_still_submits_when_stderrs_reader_leaves_during_the_wait(
    tmp_path, monkeypatch, capsys
):
    runner = _FakeRunner()
    _queue_refusals(runner, 2)
    stderr = _UnwritableForTheWait(BrokenPipeError(errno.EPIPE, "gone"))
    monkeypatch.setattr(sys, "stderr", stderr)

    receipt, _ = _submit_only(tmp_path, monkeypatch, capsys, runner, "out")

    assert receipt["status"] == "submitted"
    assert len(runner.argvs_matching("launch")) == 3
    assert stderr.refused == 1  # the repeat stayed inside the heartbeat interval


def test_a_blocking_single_job_run_names_its_wait(tmp_path, monkeypatch, capsys):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _queue_refusals(runner, 1)
    _on_fake_clock(monkeypatch, runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"]["capacity_wait_s"] = 3600

    report = sim.run_sim(str(_write_request(tmp_path, request)))

    assert [c["corner_id"] for c in report["corners"]] == ["tt_1.800_27"]
    job = report["environment"]["remote"]["job_id"]
    assert _wait_lines(capsys.readouterr().err) == [
        _wait_line(_SPOT_REASON, 1, 3600, job=job, budget=3600)
    ]


def test_a_deck_list_run_names_its_wait(tmp_path, monkeypatch, capsys):
    from test_sim_batch_capacity_retry import _NO_CAPACITY
    from test_sim_decks_batch_split import _request as _deck_request
    from test_sim_decks_batch_split import _run as _run_decks
    from test_sim_decks_capacity_provenance import _fleet

    fleet, _ = _fleet(monkeypatch, refusals=3)
    request = _deck_request(tmp_path, capacity_wait_s=600)

    report = _run_decks(tmp_path, request)

    job = report["environment"]["remote"]["job_id"]
    assert len(fleet.runner.argvs_matching("launch", "--apply")) == 4
    reason = _reason(_NO_CAPACITY, _SPOT_LIMIT)
    # Three refusals 30 s and 90 s apart: the two repeats stay inside the interval.
    assert _wait_lines(capsys.readouterr().err) == [_wait_line(reason, 1, 600, job=job)]


def test_a_command_list_run_names_its_wait(
    tmp_path, monkeypatch, capsys, fake, no_local_run
):
    refusals = [fake_completed(returncode=1, stderr=_VCPU_REFUSAL) for _ in range(2)]

    def run(argv, timeout_s):
        if "--apply" in argv and refusals:
            fake.calls.append(list(argv))
            return refusals.pop()
        return fake(argv, timeout_s)

    fake.outputs = _unit_outputs()
    _on_fake_clock(monkeypatch, run)
    monkeypatch.setenv(CAPACITY_WAIT_ENV, "600")  # a command list has no flag

    report = run_sim(
        _request(tmp_path), backend="batch", command_approvals=_approvals(tmp_path)
    )

    assert report["status"] == "pass"
    job = report["environment"]["remote"]["job_id"]
    assert len([c for c in fake.calls if "--apply" in c]) == 3
    assert _wait_lines(capsys.readouterr().err) == [
        _wait_line(_VCPU_REASON, 1, 600, job=job)
    ]
