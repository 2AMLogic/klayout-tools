"""Split deck capacity reporting against a fake fleet and clock (issue #9976)."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from threading import Event

import pytest

from helpers.batch_memory_fakes import deck_fleet_read
from helpers.batch_owner_fakes import answers_heartbeats
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_observer
from klayout_tools.cli import main
from test_sim_batch import _CAP_REFUSAL, _fake_clock, _FakeClock, _FakeRunner
from test_sim_batch_capacity_provenance import _on_clock
from test_sim_batch_capacity_retry import _NO_CAPACITY
from test_sim_batch_fleet_status import inventory
from test_sim_decks import install_fake_batch, write_request
from test_sim_decks_batch_split import _MultiFleet, _request, _run, _staged_ids

_LAUNCH_JOB = sb.launch_job
_WATCH = sb._CapacityWatch
_UNCLASSIFIED = "error: only 2 instance type(s) configured, floor is 3"

_CAPACITY_LINE = re.compile(
    r"^klt sim: (?:waiting for capacity"
    r"|shard \d+ \(klt-sim-[0-9a-f]+\): launch refused)"
)
_EXHAUSTED = "capacity wait budget of 600s exhausted"
_NO_WAIT = "no capacity wait budget (one attempt)"


class _Launcher(_FakeRunner):
    """Answers a launch as ``refuse(job id, attempt)`` says: stderr, or ``None``."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse = lambda job, attempt: None
        self.refusal_exit_code = 1
        self.attempts: dict[str, int] = {}

    def __call__(self, argv, timeout_s):
        if "--apply" not in argv:
            return super().__call__(argv, timeout_s)
        job = argv[argv.index("--job") + 1]
        self.calls.append(list(argv))
        attempt = self.attempts.get(job, 0) + 1
        self.attempts[job] = attempt
        message = self.refuse(job, attempt)
        return fake_completed(
            returncode=self.refusal_exit_code if message else 0, stderr=message or ""
        )


class _Fleet(_MultiFleet):
    """Run the real launch with fake status and events for refused or settled shards."""

    def __init__(self, status: dict | None = None) -> None:
        super().__init__(status)
        self.launcher = _Launcher()
        self.reported: dict[int, Event] = defaultdict(Event)
        self.settled: dict[int, Event] = defaultdict(Event)

    @answers_heartbeats
    def read(self, argv, timeout_s):
        if argv[1] == "status":
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith("/status.json"):
            status = self.statuses.get(argv[-2].split("/")[-2])
            if status is None:
                return fake_completed(returncode=1, stderr="NoSuchKey")
            return fake_completed(json.dumps(status))
        if "launch" in argv:
            return self.launcher(argv, timeout_s)
        return deck_fleet_read(argv, self.specs)


def _fleet(monkeypatch, status: dict | None = None):
    """A real-launch deck fleet, and the fake clock it and the split watch use."""
    clock = _FakeClock()
    fleet = _Fleet(status)
    install_fake_batch(monkeypatch, fleet)
    monkeypatch.setattr(sb, "job_exists", lambda config, job_id, **kwargs: True)
    monkeypatch.setattr(sb, "launch_job", _LAUNCH_JOB)
    monkeypatch.setattr(sb, "_run_subprocess", fleet.read)
    _on_clock(monkeypatch, clock)

    def _watch(total):
        watch = _WATCH(total, monotonic=clock.monotonic)
        for name, events in (("refused", fleet.reported), ("finished", fleet.settled)):
            reported = getattr(watch, name)

            def then_set(index, *args, _reported=reported, _events=events, **kwargs):
                _reported(index, *args, **kwargs)
                _events[index].set()

            setattr(watch, name, then_set)
        return watch

    monkeypatch.setattr(sb, "_CapacityWatch", _watch)
    return fleet, clock


def _refuse_shard(fleet, decks, *, refusals=None, message=_NO_CAPACITY):
    """A launcher's ``refuse``: the job carrying ``decks`` is answered with
    ``message`` for its first ``refusals`` launches (every one when ``None``);
    any other job launches."""

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) != decks:
            return None
        return message if refusals is None or attempt <= refusals else None

    return refuse


def _shards(report):
    return report["environment"]["remote"]["shards"]


def _jobs(report):
    return [shard["job_id"] for shard in _shards(report)]


def _stderr(capsys) -> str:
    """The run's stderr; nothing may have reached stdout beside it."""
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _capacity_lines(err: str) -> list[str]:
    """The capacity lines in ``err``; the split notice is not one."""
    return [line for line in err.splitlines() if _CAPACITY_LINE.match(line)]


#: What each refusal's ``limit`` reads as on the capacity lines (issue
#: #10848): the launcher's ``no capacity in any of the`` stderr is a Spot
#: refusal; an unfamiliar exit-75 refusal names no limit.
_SPOT = "limit spot_pools"
_UNIDENTIFIED = "limit unidentified"


def _waiting(
    pending: str,
    *waiters: str,
    last: str = "batch_no_capacity",
    limit: str = _SPOT,
) -> str:
    return (
        f"klt sim: waiting for capacity: {pending} shards pending, "
        f"{len(waiters)} waiting on a launch (last refusal: {last}, {limit}); "
        f"waiting: {', '.join(waiters)}"
    )


def _waiter(
    index: int,
    job: str,
    code: str = "batch_no_capacity",
    budget=600,
    limit: str = _SPOT,
) -> str:
    return f"shard {index} ({job}) [{code}, {limit}, capacity wait budget {budget:g}s]"


def _abandoned(
    index: int, job: str, why: str, limit: str = _SPOT, *, blocking: bool = True
) -> str:
    return (
        f"klt sim: shard {index} ({job}): launch refused [batch_no_capacity] "
        f"({limit}) -- {why}; shard left submitted, not launched"
        + (", no further capacity retry pass this run" if blocking else "")
    )


def test_a_shard_waiting_for_capacity_is_named_until_it_launches(
    tmp_path, monkeypatch, capsys
):
    """The middle slice is refused at t = 0, 30 and 90 s and launches at
    t = 210 s: one line, as the set of waiters never changed."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"], refusals=3)
    request = _request(tmp_path, capacity_wait_s=600, max_concurrent_jobs=1)

    report = _run(tmp_path, request, max_units_per_job=2)

    job = _shards(report)[1]["job_id"]
    assert [shard["state"] for shard in _shards(report)] == ["collected"] * 3
    assert fleet.launcher.attempts[job] == 4 and clock.now == 210.0
    assert _capacity_lines(_stderr(capsys)) == [_waiting("2 of 3", _waiter(1, job))]


def test_the_budget_the_line_names_is_the_effective_one(tmp_path, monkeypatch, capsys):
    """``--wait-for-capacity 45`` over the request's 600 s: the line names the
    45 s the launch draws on."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"], refusals=1)
    request = _request(tmp_path, capacity_wait_s=600, max_concurrent_jobs=1)

    report = _run(tmp_path, request, max_units_per_job=2, capacity_wait_s=45)

    job = _shards(report)[1]["job_id"]
    # One 30 s backoff, in slices so that a stop can end it (issue #11158).
    assert clock.sleeps == [1.0] * 30
    assert _capacity_lines(_stderr(capsys)) == [
        _waiting("2 of 3", _waiter(1, job, budget=45))
    ]


def test_a_wait_that_outlives_its_budget_is_closed_with_one_terminal_line(
    tmp_path, monkeypatch, capsys
):
    """The middle slice is refused at t = 0, 30, 90, 210 and 450 s: the second
    heartbeat comes at 450 s, the first retry past the 300 s interval.
    The terminal refusal at 600 s closes the wait."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    request = _request(
        tmp_path, capacity_wait_s=600, max_concurrent_jobs=1, capacity_retries=0
    )

    report = _run(tmp_path, request, max_units_per_job=2)

    job = _shards(report)[1]["job_id"]
    assert [unit["status"] for unit in report["units"]] == [
        "pass",
        "pass",
        "error",
        "error",
        "pass",
    ]
    assert report["units"][2]["diagnostics"][0]["code"] == "batch_no_capacity"
    assert fleet.launcher.attempts[job] == 6 and clock.now == 600.0
    assert _capacity_lines(_stderr(capsys)) == [
        _waiting("2 of 3", _waiter(1, job)),
        _waiting("2 of 3", _waiter(1, job)),
        _abandoned(1, job, _EXHAUSTED),
    ]
    document = json.loads((tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).read_text())
    entry = document["shards"][1]
    assert entry["job_id"] == job and entry["state"] == "submitted"
    assert entry["launched_at"] is None and entry["submitted_at"]


@pytest.mark.parametrize(
    ("message", "exit_code", "limit"),
    [(_NO_CAPACITY, 1, _SPOT), ("spot capacity exhausted", 75, _UNIDENTIFIED)],
)
def test_a_refusal_with_no_budget_is_one_attempt_and_says_nothing_was_waited(
    tmp_path, monkeypatch, capsys, message, exit_code, limit
):
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"], message=message)
    fleet.launcher.refusal_exit_code = exit_code

    report = _run(
        tmp_path,
        _request(tmp_path, capacity_wait_s=0, capacity_retries=0),
        max_units_per_job=2,
    )

    job = _shards(report)[1]["job_id"]
    assert [shard["state"] for shard in _shards(report)] == [
        "collected",
        "failed",
        "collected",
    ]
    assert fleet.launcher.attempts[job] == 1 and clock.sleeps == []
    assert _capacity_lines(_stderr(capsys)) == [_abandoned(1, job, _NO_WAIT, limit)]


def test_two_shards_waiting_at_once_are_named_in_one_line(
    tmp_path, monkeypatch, capsys
):
    """Each slice is refused once, by its own code. Shard 1's refusal lands after
    shard 0's retry queued at the closed gate (#11975); shard 0 is still named."""
    fleet, clock = _fleet(monkeypatch)
    running, queued = Event(), Event()
    on_queued = lambda job, waiting: waiting and queued.set()  # noqa: E731
    monkeypatch.setattr(sim_batch_observer, "report_launch_queued", on_queued)

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) == ["d3", "d4"]:
            running.set()
            assert attempt > 1 or queued.wait(timeout=10)
            return _CAP_REFUSAL if attempt == 1 else None
        # Shard 0: refused once shard 1 is running, launches once it is refused.
        assert (running if attempt == 1 else fleet.reported[1]).wait(timeout=10)
        return _NO_CAPACITY if attempt == 1 else None

    fleet.launcher.refuse = refuse

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=3
    )

    job0, job1 = _jobs(report)
    assert [shard["state"] for shard in _shards(report)] == ["collected"] * 2
    assert _capacity_lines(_stderr(capsys)) == [
        _waiting("2 of 2", _waiter(0, job0)),
        _waiting(
            "2 of 2",
            _waiter(0, job0),
            _waiter(1, job1, "batch_concurrency_cap", limit="limit instance_cap"),
            last="batch_concurrency_cap",
            limit="limit instance_cap",
        ),
    ]


def test_a_launch_failure_that_is_not_a_capacity_refusal_prints_no_capacity_line(
    tmp_path, monkeypatch, capsys
):
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"], message=_UNCLASSIFIED)
    request = _request(tmp_path, capacity_wait_s=600, max_concurrent_jobs=1)

    report = _run(tmp_path, request, max_units_per_job=2)

    assert _capacity_lines(_stderr(capsys)) == []
    assert [unit["status"] for unit in report["units"]] == ["pass"] * 2 + ["error"] * 3
    diagnostic = report["units"][2]["diagnostics"][0]
    assert diagnostic["code"] == "batch_error"
    assert _UNCLASSIFIED in diagnostic["message"]
    # The fleet may have taken that launch, so its job keeps the one slot.
    assert report["units"][4]["diagnostics"][0]["code"] == "batch_concurrency_held"


def test_each_shard_waiting_under_a_cap_is_named_at_once(tmp_path, monkeypatch, capsys):
    """Three one-deck slices behind a cap of one, each refused once: the next
    slice starts waiting as soon as the one before it launched, so the count
    of waiting slices never changes and each is still named at once."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY if attempt == 1 else None
    request = _request(tmp_path, count=3, capacity_wait_s=600, max_concurrent_jobs=1)

    report = _run(tmp_path, request, max_units_per_job=1)

    job0, job1, job2 = _jobs(report)
    assert [shard["state"] for shard in _shards(report)] == ["collected"] * 3
    assert clock.now == 90.0 < sb.BATCH_HEARTBEAT_INTERVAL_S
    assert _capacity_lines(_stderr(capsys)) == [
        _waiting("3 of 3", _waiter(0, job0)),
        _waiting("2 of 3", _waiter(1, job1)),
        _waiting("1 of 3", _waiter(2, job2)),
    ]


def test_a_shard_held_back_by_a_runner_refusal_stops_counting_as_pending(
    tmp_path, monkeypatch, capsys
):
    """Only slice 1 is waiting when the refusal blocks its next launch."""
    fleet, clock = _fleet(monkeypatch, status={"state": "failed", "exit_code": "87"})
    launching, ordered = Event(), []

    def collect(config, job_id, local_dir, **kwargs):
        # Shard 0's refusal must not land before shard 1 is in its launch.
        ordered.append(launching.wait(timeout=10))
        error = dict(command="sim", code=sb.BATCH_RUNNER_MISMATCH_CODE, message="old")
        report = Path(local_dir) / sb.BATCH_REPORT_FILENAME
        report.write_text(json.dumps({"schema_version": 1, "error": error}))

    def refuse(job, attempt):
        if _staged_ids(fleet.specs[job]) == ["d1"]:
            launching.set()
            for index in (0, 2, 3):
                fleet.settled[index].wait(timeout=10)
            return _NO_CAPACITY
        return None

    monkeypatch.setattr(sb, "collect_outputs", collect)
    fleet.launcher.refuse = refuse
    request = _request(tmp_path, count=4, capacity_wait_s=600, max_concurrent_jobs=2)

    report = _run(tmp_path, request, max_units_per_job=1, capacity_retries=0)

    assert ordered == [True], "shard 0 was refused before shard 1 launched"
    assert [shard["state"] for shard in _shards(report)] == ["failed"] * 4
    assert _capacity_lines(_stderr(capsys)) == [
        _waiting("1 of 4", _waiter(1, _jobs(report)[1])),
    ]
    assert fleet.launcher.attempts[_jobs(report)[1]] == 1


def test_a_split_with_no_refusal_prints_nothing_but_its_notice(
    tmp_path, monkeypatch, capsys
):
    _fleet(monkeypatch)

    report = _run(
        tmp_path, _request(tmp_path, capacity_wait_s=600), max_units_per_job=2
    )

    assert report["status"] == "pass"
    err = _stderr(capsys)
    assert _capacity_lines(err) == []
    assert all(
        line.startswith("klt sim: notice: splitting ") for line in err.splitlines()
    )


def test_an_unsplit_deck_list_names_its_own_wait(tmp_path, monkeypatch, capsys):
    """One job, so no shards for the split path's watch to count: the
    single-job line (issue #10649) reports the refusal its launch waits out."""
    fleet, clock = _fleet(monkeypatch)
    fleet.launcher.refuse = lambda job, attempt: _NO_CAPACITY if attempt == 1 else None

    report = _run(tmp_path, _request(tmp_path, capacity_wait_s=600))

    job = report["environment"]["remote"]["job_id"]
    assert len(fleet.specs) == 1 and report["status"] == "pass"
    assert clock.sleeps == [30.0]
    assert _capacity_lines(_stderr(capsys)) == [
        f"klt sim: waiting for capacity: job {job}: launch refused "
        "[batch_no_capacity] -- batch-fleet-provision.sh launch failed (exit 1): "
        f"{_NO_CAPACITY} (image profile sim: no instance from the Spot pools; "
        "no per-pool error codes were printed); "
        "attempt 1, 600s of 600s capacity wait left"
    ]


def _normalized(text: str, directory: Path) -> str:
    """``text`` with the run's own directory and the stub engine's measured
    durations normalized away: the only two things that differ between two
    runs of the same request here."""
    text = text.replace(str(directory), "<run>")
    return re.sub(r'"duration_s": [0-9.]+', '"duration_s": 0', text)


def _run_cli(monkeypatch, capsys, directory: Path):
    """``klt sim`` on a split whose middle slice is refused for capacity, with
    fixed job ids and a repeatable wall clock. Return the exit code, normalized
    stdout and ``--report-out`` contents, and stderr."""
    directory.mkdir()
    fleet, _clock = _fleet(monkeypatch)
    fleet.launcher.refuse = _refuse_shard(fleet, ["d2", "d3"])
    ids = iter(range(3))
    monkeypatch.setattr(sb, "new_job_id", lambda: f"klt-sim-{next(ids):012x}")
    monkeypatch.setattr(sb, "_utc_now", _fake_clock())
    report_out = directory / "report.json"
    request = _request(directory, capacity_wait_s=600, capacity_retries=0)
    code = main(
        [
            "sim",
            str(write_request(directory, request)),
            "--backend",
            "batch",
            "--max-units-per-job",
            "2",
            "--max-concurrent-jobs",
            "1",
            "--format",
            "json",
            "-o",
            str(directory / "out"),
            "--report-out",
            str(report_out),
        ]
    )
    captured = capsys.readouterr()
    return (
        code,
        _normalized(captured.out, directory),
        _normalized(report_out.read_text(), directory),
        captured.err,
    )


def test_the_capacity_lines_change_neither_stdout_nor_the_report(
    tmp_path, monkeypatch, capsys
):
    """The same refused run twice through the CLI: once through the bare
    ``launch_job`` call the split path made before issue #9976, once with the
    launch wired to the watch."""

    def bare_launch(self, config, job_id, index, *, on_phase, attached, early):
        assert attached is None
        assert not early  # capacity_retries=0 never offers a shard early
        observed = _LAUNCH_JOB(config, job_id, on_phase=on_phase)
        return sb._utc_now(), observed

    wired_launch = _WATCH.launch
    monkeypatch.setattr(_WATCH, "launch", bare_launch)
    bare = _run_cli(monkeypatch, capsys, tmp_path / "bare")
    monkeypatch.setattr(_WATCH, "launch", wired_launch)
    wired = _run_cli(monkeypatch, capsys, tmp_path / "wired")

    assert wired[:3] == bare[:3]
    assert json.loads(wired[1])["status"] == "error"
    assert _capacity_lines(bare[3]) == []
    assert _capacity_lines(wired[3]) == [
        _waiting("2 of 3", _waiter(1, "klt-sim-000000000001")),
        _waiting("2 of 3", _waiter(1, "klt-sim-000000000001")),
        _abandoned(1, "klt-sim-000000000001", _EXHAUSTED),
    ]
