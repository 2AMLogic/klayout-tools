"""``running_seconds`` on a ``klt sim --job-status`` read (issue #12458).

The fleet harness samples ``elapsed_seconds`` when it writes ``status.json``.
It writes ``running`` / ``executing`` right before the job command and nothing
more until the command ends, so a job that ran for 48 minutes read
``elapsed_seconds: 4`` on every poll. ``running_seconds`` is the wall time
from the same ``started_at`` to the read; the runner's own fields stay as
written.

The fixture is the reported job: started 09:48:28Z, last written 09:48:32Z,
ten staged units, a 3300 s timeout.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from helpers.batch_status_fakes import freeze_status_clock
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
)
from test_sim_batch_async import _setup

_JOB = "klt-sim-deadbeef"
#: The record as the harness left it for the whole run.
_RECORD = {
    "detail": "executing",
    "started_at": "2027-01-01T09:48:28Z",
    "updated_at": "2027-01-01T09:48:32Z",
    "elapsed_seconds": 4,
}
_STATUS_READ = "/status.json -"
_SPEC_READ = "/job.json -"
_HEAD_READ = "head-object"
_PROGRESS = {"sim_time_s": 1.5e-6, "stop_time_s": 1e-5}
#: A field the harness did not write at all (``None`` is a written ``null``).
_ABSENT = object()


def _at(hour: int, minute: int, second: int) -> datetime:
    return datetime(2027, 1, 1, hour, minute, second, tzinfo=UTC)


class _Fleet(_FakeRunner):
    """The reported job's store, answering every read the same way: the
    frozen record, ten staged units on ``job.json`` and a 3300 s spec."""

    def __init__(self, state: str = "running", **fields) -> None:
        super().__init__()
        self.set_record(state, **fields)

    def set_record(self, state: str, **fields) -> None:
        record = json.loads(_status(state)) | _RECORD | fields
        record = {k: v for k, v in record.items() if v is not _ABSENT}
        self.default = fake_completed(json.dumps(record))

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        joined = " ".join(argv)
        if _HEAD_READ in joined:
            self.queue(_HEAD_READ, _head())
        elif joined.endswith(_SPEC_READ):
            self.queue(_SPEC_READ, _spec())
        return super().__call__(argv, timeout_s)


def _head() -> object:
    return fake_completed(json.dumps({"Metadata": {"unit-count": "10"}}))


def _spec() -> object:
    return fake_completed(json.dumps({"cmd": "true", "timeout_seconds": 3300}))


def _read(fleet: _Fleet, tmp_path, monkeypatch, now: datetime):
    """``(payload, commands)`` of one read through the reader at ``now``."""
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    before = len(fleet.calls)
    payload = sba.read_job_status(_batch_request(tmp_path), _JOB, now=now)
    return payload, [" ".join(argv) for argv in fleet.calls[before:]]


def _reads_of(commands: list[str]) -> dict[str, int]:
    """How many of each of the three objects one read fetched."""
    counts = {
        "status": sum(command.endswith(_STATUS_READ) for command in commands),
        "spec": sum(command.endswith(_SPEC_READ) for command in commands),
        "head": sum(_HEAD_READ in command for command in commands),
    }
    assert sum(counts.values()) == len(commands), commands
    return counts


# --- the reported job: a frozen record read twice, eight minutes apart -------


def test_running_seconds_advances_between_reads_of_a_frozen_record(
    tmp_path, monkeypatch
):
    fleet = _Fleet()

    first, first_commands = _read(fleet, tmp_path, monkeypatch, _at(10, 20, 28))
    second, second_commands = _read(fleet, tmp_path, monkeypatch, _at(10, 28, 28))

    assert first["running_seconds"] == 1920.0
    assert second["running_seconds"] == 2400.0
    for status in (first, second):
        assert status["schema_version"] == 1
        assert status["state"] == "running"
        assert status["terminal"] is False
        assert status["detail"] == "executing"
        # The runner's own fields are evidence of its last write: untouched.
        assert status["started_at"] == "2027-01-01T09:48:28Z"
        assert status["updated_at"] == "2027-01-01T09:48:32Z"
        assert status["elapsed_seconds"] == 4
        assert status["unit_count"] == 10
        assert "progress" not in status
        assert "stale" not in status
    # Additive: the new field is the one key that moved, and the only new one.
    assert first.keys() == second.keys()
    assert {key for key in first if first[key] != second[key]} == {"running_seconds"}
    # And it cost no read: status.json, the job.json head and the job spec.
    assert _reads_of(first_commands) == {"status": 1, "spec": 1, "head": 1}
    assert _reads_of(second_commands) == {"status": 1, "spec": 1, "head": 1}


def test_cli_job_status_reports_running_seconds_at_each_poll(
    tmp_path, monkeypatch, capsys
):
    fleet = _Fleet()
    path = _setup(tmp_path, monkeypatch, fleet)
    argv = ["sim", str(path), "--job-status", _JOB, "--format", "json"]
    polls = []
    for now in (_at(10, 20, 28), _at(10, 28, 28)):
        freeze_status_clock(monkeypatch, now)
        before = len(fleet.calls)
        assert main(argv) == 0
        polls.append(json.loads(capsys.readouterr().out))
        commands = [" ".join(call) for call in fleet.calls[before:]]
        assert _reads_of(commands) == {"status": 1, "spec": 1, "head": 1}

    assert [status["running_seconds"] for status in polls] == [1920.0, 2400.0]
    for status in polls:
        assert status["schema_version"] == 1
        assert status["state"] == "running"
        assert status["elapsed_seconds"] == 4
        assert status["updated_at"] == "2027-01-01T09:48:32Z"
        assert status["unit_count"] == 10
        assert "progress" not in status
        assert "stale" not in status


def test_cli_job_status_text_prints_running_seconds_beside_the_runner_figure(
    tmp_path, monkeypatch, capsys
):
    path = _setup(tmp_path, monkeypatch, _Fleet())
    freeze_status_clock(monkeypatch, _at(10, 20, 28))

    assert main(["sim", str(path), "--job-status", _JOB, "--format", "text"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "elapsed_seconds: 4" in lines
    assert "running_seconds: 1920.0" in lines
    assert "updated_at: 2027-01-01T09:48:32Z" in lines


def test_running_seconds_is_rounded_to_a_tenth(tmp_path, monkeypatch):
    now = _at(10, 20, 28) + timedelta(seconds=0.26)

    status, _ = _read(_Fleet(), tmp_path, monkeypatch, now)

    assert status["running_seconds"] == 1920.3


def test_running_seconds_and_stale_seconds_share_one_clock_sample(
    tmp_path, monkeypatch
):
    """On a clock that moves between samples, the two ages of one payload
    still differ by exactly the span the record states (``updated_at`` -
    ``started_at``)."""
    fleet = _Fleet(detail="fetching inputs")  # stale at 900 s, whatever the spec
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    freeze_status_clock(monkeypatch, _at(10, 20, 28), tick_s=100.0)

    status = sba.read_job_status(_batch_request(tmp_path), _JOB)

    assert status["running_seconds"] == 1920.0
    assert status["stale_seconds"] == 1916.0


# --- no usable start: the read succeeds and claims no duration ---------------


@pytest.mark.parametrize(
    "started_at",
    [
        pytest.param(_ABSENT, id="missing"),
        pytest.param(None, id="null"),
        pytest.param("", id="empty"),
        pytest.param("not-a-date", id="malformed"),
        pytest.param("2027-13-01T09:48:28Z", id="impossible-date"),
        pytest.param(1798796908, id="number"),
        pytest.param("2027-01-01T09:48:28+24:00", id="offset-hours-24"),
        pytest.param("2027-01-01T25:48:28Z", id="impossible-hour"),
        # ``datetime.fromisoformat`` accepts each of these, by filling in the
        # missing time or carrying the offset over: a start nobody recorded.
        pytest.param("2027-01-01", id="date-only"),
        pytest.param("2027-01-01Z", id="date-only-utc"),
        pytest.param("20270101", id="basic-date-only"),
        pytest.param("2027-01-01T09Z", id="hour-only"),
        pytest.param("2027-01-01T09:48Z", id="no-seconds"),
        pytest.param("2027-01-01T09:48:28+00:99", id="offset-minutes-99"),
        pytest.param("2027-01-01T09:48:28+0099", id="basic-offset-minutes-99"),
        pytest.param("2027-01-01T09:48:28+00:00:99", id="offset-seconds-99"),
        pytest.param("2027-01-01T10:20:29Z", id="one-second-ahead"),
        pytest.param("2027-01-02T09:48:28Z", id="a-day-ahead"),
    ],
)
def test_unusable_start_reads_without_a_running_duration(
    tmp_path, monkeypatch, started_at
):
    fleet = _Fleet(started_at=started_at)

    status, commands = _read(fleet, tmp_path, monkeypatch, _at(10, 20, 28))

    assert "running_seconds" not in status
    assert status["state"] == "running"
    assert status["elapsed_seconds"] == 4
    assert status["updated_at"] == "2027-01-01T09:48:32Z"
    assert status["unit_count"] == 10
    # The start is passed through as the runner wrote it, or not at all.
    assert status.get("started_at", _ABSENT) == started_at
    assert _reads_of(commands) == {"status": 1, "spec": 1, "head": 1}


def test_unusable_start_leaves_the_stale_verdict_alone(tmp_path, monkeypatch):
    """The two ages are judged apart: a start that gives no duration takes
    nothing from the verdict on ``updated_at``."""
    fleet = _Fleet(started_at="2027-01-01")

    status, _ = _read(fleet, tmp_path, monkeypatch, _at(10, 44, 3))

    assert "running_seconds" not in status
    assert status["stale"] is True
    assert status["stale_seconds"] == 3331.0


def test_start_at_the_moment_of_the_read_is_zero_not_absent(tmp_path, monkeypatch):
    fleet = _Fleet(started_at="2027-01-01T10:20:28Z")

    status, _ = _read(fleet, tmp_path, monkeypatch, _at(10, 20, 28))

    assert status["running_seconds"] == 0.0


@pytest.mark.parametrize(
    "started_at",
    [
        "2027-01-01T09:48:28",
        "2027-01-01 09:48:28",
        "2027-01-01T09:48:28.000Z",
        "2027-01-01T09:48:28+00:00",
        "2027-01-01T10:48:28+01:00",
        "2027-01-01T10:48:28+0100",
        "2027-01-01T10:48:28+01",
        "2027-01-01T04:18:28-05:30",
        "2027-01-02T09:47:28+23:59",
    ],
)
def test_start_without_a_zone_reads_as_utc_and_an_offset_is_honoured(
    tmp_path, monkeypatch, started_at
):
    fleet = _Fleet(started_at=started_at)

    status, _ = _read(fleet, tmp_path, monkeypatch, _at(10, 20, 28))

    assert status["running_seconds"] == 1920.0


# --- only a running job ticks -------------------------------------------------


@pytest.mark.parametrize("state", ["done", "failed", "timeout", "cancelled"])
def test_terminal_job_keeps_the_runner_duration_on_later_reads(
    tmp_path, monkeypatch, state
):
    fleet = _Fleet(state, updated_at="2027-01-01T10:36:32Z", elapsed_seconds=2884)

    first, _ = _read(fleet, tmp_path, monkeypatch, _at(10, 40, 0))
    later, _ = _read(fleet, tmp_path, monkeypatch, _at(22, 40, 0))

    assert first["terminal"] is True
    assert first["elapsed_seconds"] == 2884
    assert "running_seconds" not in first
    assert later == first


@pytest.mark.parametrize("state", ["interrupted", "pending", "provisioning", ""])
def test_a_record_that_is_not_running_gains_no_duration(tmp_path, monkeypatch, state):
    status, _ = _read(_Fleet(state), tmp_path, monkeypatch, _at(10, 20, 28))

    assert status["state"] == state
    assert "running_seconds" not in status
    assert status["elapsed_seconds"] == 4


def test_pending_job_with_no_status_record_gains_no_duration(tmp_path, monkeypatch):
    fleet = _Fleet()
    absent = "fatal error: An error occurred (404): Not Found"
    fleet.queue(_STATUS_READ, fake_completed(returncode=1, stderr=absent))

    status, _ = _read(fleet, tmp_path, monkeypatch, _at(10, 20, 28))

    assert status["state"] == "pending"
    assert "running_seconds" not in status
    assert "elapsed_seconds" not in status


def test_running_record_before_the_command_starts_reads_no_job_spec(
    tmp_path, monkeypatch
):
    """Any ``running`` record has a duration, not only ``executing``; a fresh
    one still costs no ``job.json`` spec read."""
    fleet = _Fleet(detail="fetching inputs")

    status, commands = _read(fleet, tmp_path, monkeypatch, _at(9, 50, 28))

    assert status["running_seconds"] == 120.0
    assert "stale" not in status
    assert _reads_of(commands) == {"status": 1, "spec": 0, "head": 1}


# --- what the field leaves alone ----------------------------------------------


def test_progress_is_passed_through_exactly_and_only_when_published(
    tmp_path, monkeypatch
):
    published, _ = _read(
        _Fleet(progress=_PROGRESS), tmp_path, monkeypatch, _at(10, 20, 28)
    )
    silent, _ = _read(_Fleet(), tmp_path, monkeypatch, _at(10, 20, 28))

    assert published["progress"] == _PROGRESS
    assert "progress" not in silent
    assert published["running_seconds"] == silent["running_seconds"] == 1920.0
    assert published.keys() - silent.keys() == {"progress"}


def test_stale_verdict_keeps_its_deadline_under_the_job_timeout(tmp_path, monkeypatch):
    """Stale once ``updated_at`` is older than the 3300 s timeout plus the
    harness's 30 s kill grace -- measured from the last write, while
    ``running_seconds`` goes on counting from the start."""
    fleet = _Fleet()

    inside, inside_commands = _read(fleet, tmp_path, monkeypatch, _at(10, 44, 2))
    past, past_commands = _read(fleet, tmp_path, monkeypatch, _at(10, 44, 3))

    assert "stale" not in inside
    assert "stale_seconds" not in inside
    assert inside["running_seconds"] == 3334.0
    assert past["stale"] is True
    assert past["stale_seconds"] == 3331.0
    assert past["running_seconds"] == 3335.0
    assert past["state"] == "running"
    assert past["elapsed_seconds"] == 4
    assert _reads_of(inside_commands) == {"status": 1, "spec": 1, "head": 1}
    assert _reads_of(past_commands) == {"status": 1, "spec": 1, "head": 1}
