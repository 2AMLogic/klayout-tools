"""``klt sim --job-status`` and ``--cancel`` are time-bounded (issue #12243).

Hangs are injected through the runner on a fake clock: a hung command takes its
whole timeout and raises, so the clock shows what a user would have waited.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch_async as sba
from klayout_tools import sim_batch_cancel as sbc
from klayout_tools import sim_batch_oneshot as oneshot
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeClock,
    _FakeRunner,
    _status,
)

JOB = "klt-sim-deadbeef"

_NOTHING = (
    f"error: job {JOB} has no pending or running instance -- nothing to cancel, "
    "nothing written"
)
_CREDENTIALS = (
    "Connect timeout on endpoint URL: http://169.254.169.254/latest/api/token"
)


@pytest.fixture(autouse=True)
def fleet_job_store(tmp_path):
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )


@pytest.fixture
def clock(monkeypatch):
    fake = _FakeClock()
    monkeypatch.setattr(oneshot, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


class _Hanging(_FakeRunner):
    """Commands whose argv contains a ``hang`` needle never answer."""

    def __init__(self, clock: _FakeClock, *hang: str) -> None:
        super().__init__()
        self.clock, self.hang = clock, hang
        self.timeouts: list[float] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        self.timeouts.append(timeout_s)
        if any(needle in " ".join(argv) for needle in self.hang):
            self.calls.append(list(argv))
            self.clock.now += timeout_s
            raise subprocess.TimeoutExpired(argv, timeout_s)
        return super().__call__(argv, timeout_s)


def _status_of(tmp_path, runner):
    return sba.read_job_status(_batch_request(tmp_path), JOB, runner=runner)


def _cancel(tmp_path, runner):
    return sbc.cancel_job_with_destination(
        _batch_request(tmp_path), JOB, runner=runner
    )[0]


def test_a_spent_budget_runs_nothing_more(clock):
    ran: list[float] = []

    def run(argv, limit):
        ran.append(limit)
        return fake_completed()

    bounded = oneshot.BoundedRunner(run, 20.0)

    bounded(["aws"], 900.0)
    clock.now = 14.0
    bounded(["aws"], 900.0)
    clock.now = 20.0
    with pytest.raises(subprocess.TimeoutExpired):
        bounded(["aws"], 900.0)

    assert ran == [oneshot.CORE_READ_TIMEOUT_S, 6.0]


@pytest.mark.parametrize(
    "hang", [("status.json",), ("status.json", "head-object")], ids=["core", "all"]
)
def test_a_status_read_that_hangs_ends_with_the_state_unknown(tmp_path, clock, hang):
    runner = _Hanging(clock, *hang)
    runner.default = fake_completed("{}")

    with pytest.raises(sim.SimError) as err:
        _status_of(tmp_path, runner)

    assert err.value.code == oneshot.BATCH_STATUS_UNREADABLE_CODE
    assert JOB in str(err.value) and "got no answer in time" in str(err.value)
    assert clock.now <= 40.0


@pytest.mark.parametrize(
    ("state", "hang"),
    [("failed", "report.json"), ("running", "job.json -"), ("done", "head-object")],
    ids=["exit-reason", "stale-threshold", "identity"],
)
def test_a_hung_optional_read_leaves_a_successful_status(
    tmp_path, clock, capsys, state, hang
):
    runner = _Hanging(clock, hang)
    runner.queue(
        "status.json -",
        fake_completed(
            _status(state, detail="executing", exit_code=3, updated_at="2020-01-01")
        ),
    )

    payload = _status_of(tmp_path, runner)

    assert payload["state"] == state
    assert clock.now <= 40.0
    assert max(runner.timeouts[1:]) <= oneshot.OPTIONAL_READ_TIMEOUT_S
    err = capsys.readouterr().err
    assert JOB in err and "did not answer in time" in err


def test_status_unreadable_with_missing_descriptor_preserves_the_read_error(tmp_path):
    runner = _FakeRunner()
    for _ in range(2):
        runner.queue(
            "status.json",
            fake_completed(
                returncode=1,
                stderr="An error occurred (SlowDown) when calling GetObject",
            ),
        )
    runner.queue("head-object", fake_completed(returncode=1, stderr="404"))
    with pytest.raises(sim.SimError) as err:
        _status_of(tmp_path, runner)
    assert err.value.code == "batch_status_unreadable"
    assert "SlowDown" in str(err.value) and f"--job-status {JOB}" in str(err.value)


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize(
    "raw",
    [
        "failed to read https://example.invalid/?Signature=private-marker",
        "An error occurred (private-marker) when calling GetObject",
    ],
)
def test_recovery_error_omits_unrecognized_provider_text(tmp_path, cancel, raw):
    runner = _FakeRunner()
    runner.default = fake_completed(returncode=27, stderr=raw)
    if cancel:
        runner.queue(" cancel ", subprocess.TimeoutExpired("cancel", 45))
    with pytest.raises(sim.SimError) as err:
        (_cancel if cancel else _status_of)(tmp_path, runner)
    assert "exit 27" in str(err.value)
    assert "private-marker" not in str(err.value)


def test_denied_optional_read_preserves_core_status_with_warning(tmp_path, capsys):
    runner = _FakeRunner()
    runner.queue("status.json", fake_completed(_status("failed", exit_code=3)))
    runner.queue("head-object", fake_completed('{"Metadata":{}}'))
    runner.queue(
        "report.json",
        fake_completed(
            returncode=1,
            stderr="An error occurred (AccessDenied): private-marker",
        ),
    )
    status = _status_of(tmp_path, runner)
    assert status["state"] == "failed" and "exit_reason" not in status
    captured = capsys.readouterr()
    assert JOB in captured.err and "AccessDenied" in captured.err
    assert "private-marker" not in captured.err and not captured.out


def test_credential_replays_stay_inside_the_status_budget(tmp_path, clock, monkeypatch):
    monkeypatch.setattr("klayout_tools.sim_batch_transport.sleep", clock.sleep)
    runner = _Hanging(clock)
    runner.default = fake_completed(returncode=255, stderr=_CREDENTIALS)

    with pytest.raises(sim.SimError) as err:
        _status_of(tmp_path, runner)

    assert err.value.code == "batch_launch_credentials"
    assert clock.now <= 40.0


def test_a_hung_cancel_is_unconfirmed_and_not_sent_again(tmp_path, clock):
    runner = _Hanging(clock, " cancel ")
    runner.queue("status.json", fake_completed(_status("cancelled")))

    with pytest.raises(sim.SimError) as err:
        _cancel(tmp_path, runner)

    assert err.value.code == oneshot.BATCH_CANCEL_UNCONFIRMED_CODE
    message = str(err.value)
    assert JOB in message and "may or may not have been applied" in message
    assert "status.json now reads state 'cancelled'" in message
    assert len(runner.argvs_matching(" cancel ")) == 1
    assert runner.timeouts[0] == oneshot.CANCEL_COMMAND_TIMEOUT_S
    assert clock.now <= 60.0


def test_a_hung_cancel_and_a_hung_status_read_stay_inside_the_bound(tmp_path, clock):
    runner = _Hanging(clock, " cancel ", "status.json")

    with pytest.raises(sim.SimError) as err:
        _cancel(tmp_path, runner)

    assert err.value.code == oneshot.BATCH_CANCEL_UNCONFIRMED_CODE
    assert "got no answer in time" in str(err.value)
    assert clock.now <= 60.0


def test_hung_follow_up_reads_leave_the_refusal_without_a_hint(tmp_path, clock):
    runner = _Hanging(clock, "status.json", "head-object")
    runner.queue(" cancel ", fake_completed(returncode=1, stderr=_NOTHING))

    with pytest.raises(sbc.BatchCancelNothingToCancel) as err:
        _cancel(tmp_path, runner)

    assert err.value.hint is None
    assert clock.now <= 60.0


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (fake_completed(returncode=1, stderr="boom"), "may have been partly applied"),
        (OSError("no such file"), "nothing was sent"),
    ],
    ids=["failed", "not-spawned"],
)
def test_a_failed_cancel_names_the_job_and_what_is_known(tmp_path, answer, said):
    runner = _FakeRunner()
    runner.queue(" cancel ", answer)

    with pytest.raises(sim.SimError) as err:
        _cancel(tmp_path, runner)

    assert err.value.code is None
    assert f"cancel of job {JOB}" in str(err.value) and said in str(err.value)
    assert len(runner.calls) == 1


def test_a_sets_queued_withdrawal_keeps_its_own_limit(tmp_path, monkeypatch):
    seen: list[float] = []

    def fleet(argv, timeout_s):
        seen.append(timeout_s)
        return fake_completed(json.dumps({"job_id": JOB, "state": "cancelled"}))

    monkeypatch.setattr("klayout_tools.sim_batch._run_subprocess", fleet)
    sbc.withdraw_queued_job(_batch_request(tmp_path), JOB)

    assert seen == [sbc._CANCEL_TIMEOUT_S]


def _status_answer(tmp_path, *answers):
    """``--job-status`` of a submitted job whose ``status.json`` reads answer
    ``answers``, and its ``job.json`` reads a descriptor."""
    runner = _FakeRunner()
    for answer in answers:
        runner.queue("status.json", answer)
    runner.queue("job.json", fake_completed(stdout=json.dumps({"job_id": JOB})))
    return runner, lambda: _status_of(tmp_path, runner)


@pytest.mark.parametrize(
    "record",
    [{}, {"state": None}, {"state": ""}, {"state": 3}],
    ids=["empty", "null", "blank", "number"],
)
def test_a_status_record_naming_no_state_is_no_answer(tmp_path, record):
    answer = fake_completed(stdout=json.dumps(record))
    runner, read = _status_answer(tmp_path, answer, answer)

    with pytest.raises(sim.SimError) as err:
        read()

    assert err.value.code == "batch_status_unreadable"
    assert "names no state" in str(err.value)
    assert len(runner.argvs_matching("status.json")) == 2


def test_a_state_this_client_does_not_know_is_still_an_answer(tmp_path):
    _, read = _status_answer(tmp_path, fake_completed(stdout='{"state": "a-new-one"}'))

    assert read()["state"] == "a-new-one"


_MISSING = "fatal error: An error occurred (404) when calling the HeadObject operation"
_DENIED = "fatal error: An error occurred (AccessDenied) when calling GetObject"


@pytest.mark.parametrize(
    "stderr", [f"{_MISSING}\n{_DENIED}", f"{_DENIED}\n{_MISSING}"], ids=["after", "1st"]
)
def test_a_404_beside_another_error_does_not_show_the_job_is_pending(tmp_path, stderr):
    answer = fake_completed(returncode=1, stderr=stderr)
    _, read = _status_answer(tmp_path, answer, answer)

    with pytest.raises(sim.SimError) as err:
        read()

    assert err.value.code == "batch_status_unreadable"


def test_a_404_beside_a_warning_still_shows_the_job_is_pending(tmp_path):
    stderr = f"urllib3 warning: something\n{_MISSING}: Not Found"
    _, read = _status_answer(tmp_path, fake_completed(returncode=1, stderr=stderr))

    assert read()["state"] == "pending"
