"""The per-hold reservation rows of ``klt sim --list-jobs`` (issue #11897).

The provisioner is a recorded transport. Its row shape and its refusal to
cancel a finished job are those of 2am's ``batch-fleet-provision.sh``
(``cmd_status_json``, ``cmd_cancel``).
"""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from test_sim_batch import FAKE_BUCKET, _FakeRunner, _install_fake_batch_transport
from test_sim_batch_async import _stderr_json
from test_sim_batch_fleet_status import (
    EARLY,
    LIST,
    instance,
    inventory,
    reservations,
    waiting,
)
from test_sim_job_status_requestless import _requestless_batch_env

TEXT = ["sim", "--list-jobs", "--format", "text"]
NOTE = (
    "  [job finished] is the job's status only, not proof that its hold is "
    "leaked: the request may still be in flight, or belong to a later launch "
    "of the job."
)


def hold(id_, kind, job, **fields):
    """A young, admitted hold as the provisioner writes its row."""
    row = dict(
        id=id_,
        kind=kind,
        vcpu=32,
        written_at="2026-11-24T11:30:00Z",
        job_id=job,
        waiting=False,
        job_state=None,
        gate=None,
    )
    return row | fields


def request_hold(job_state="done", **fields):
    return hold("request-r1", "request", "job-r", job_state=job_state, **fields)


def listing(*rows):
    """An inventory whose reservation figures are those of ``rows``."""
    queued = [row for row in rows if row["waiting"]]
    figures = waiting(
        reservations(sum(row["vcpu"] for row in rows), len(rows), None),
        sum(row["vcpu"] for row in queued),
        len(queued),
    )
    return (
        inventory(instance("i-example", "job-a", EARLY))
        | figures
        | dict(reservations=list(rows))
    )


ROWS = (
    hold("2026-11-24T11:30:00Z.7", "dated", "job-waiting", waiting=True),
    request_hold(written_at="2026-11-24T09:46:00Z", gate="armed"),
    hold("request-r2", "request", "job-elsewhere", job_state="unknown"),
    hold("unseen-i-accepted00", "unseen", "job-unseen", written_at=None),
)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    fake = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=fake)
    _requestless_batch_env(tmp_path, monkeypatch)
    return fake


def listed(runner, capsys, document):
    runner.default = fake_completed(json.dumps(document))
    assert main(LIST) == 0
    result = json.loads(capsys.readouterr().out)
    assert [job["job_id"] for job in result["jobs"]] == ["job-a"]
    return result["fleet"]


def text_lines(runner, capsys, document):
    runner.default = fake_completed(json.dumps(document))
    assert main(TEXT) == 0
    return capsys.readouterr().out.splitlines()


def test_json_carries_the_rows_as_sent(runner, capsys):
    assert listed(runner, capsys, listing(*ROWS))["reservations"] == list(ROWS)


def test_row_without_gate_stays_without_it(runner, capsys):
    """A provisioner between 2am#10258 and #10263 sends no `gate`."""
    row = request_hold()
    del row["gate"]
    assert listed(runner, capsys, listing(row))["reservations"] == [row]


def test_unknown_row_field_is_not_forwarded(runner, capsys):
    row = request_hold()
    fleet = listed(runner, capsys, listing(row | {"added_later": "x"}))
    assert fleet["reservations"] == [row]


@pytest.mark.parametrize(
    "held, expected",
    [
        (reservations(0, 0, None), None),
        (reservations(0, 0, None) | dict(reservations=None), None),
        (reservations(0, 0, None) | dict(reservations=[]), []),
        # A provisioner that reports the figures but lists no rows.
        (reservations(32, 1, EARLY), None),
        (reservations(32, 1, EARLY) | dict(reservations=None), None),
        # Rows beside unknown totals describe nothing and are dropped.
        (dict(reservations=[]), None),
        (dict(reservations=[request_hold()]), None),
    ],
    ids=str,
)
def test_omitted_or_null_rows_stay_distinct_from_empty(runner, capsys, held, expected):
    document = inventory(instance("i-example", "job-a", EARLY)) | held
    assert listed(runner, capsys, document)["reservations"] == expected


def _without(field):
    row = request_hold()
    del row[field]
    return row


@pytest.mark.parametrize(
    "rows",
    [
        {},
        "none",
        0,
        ["request-r1"],
        [None],
        *[
            [_without(field)]
            for field in (
                "id",
                "kind",
                "vcpu",
                "written_at",
                "job_id",
                "waiting",
                "job_state",
            )
        ],
        *[
            [request_hold() | invalid]
            for invalid in (
                dict(id=""),
                dict(kind=3),
                dict(job_id=None),
                dict(vcpu=-1),
                dict(vcpu="32"),
                dict(vcpu=True),
                dict(waiting=None),
                dict(waiting=1),
                dict(written_at="yesterday"),
                dict(written_at="2026-11-24T11:00:00"),
                dict(written_at=0),
                dict(job_state=""),
                dict(job_state=1),
                dict(gate=""),
                dict(gate=1),
            )
        ],
        # The rows are exactly the holds counted.
        [],
        [request_hold(), request_hold()],
    ],
    ids=str,
)
def test_malformed_rows_are_a_typed_error(runner, capsys, rows):
    document = inventory() | reservations(32, 1, None) | dict(reservations=rows)
    runner.default = fake_completed(json.dumps(document))
    assert main(LIST) == 1
    assert _stderr_json(capsys)["error"]["code"] == "batch_fleet_status_unreadable"


def test_text_names_the_job_behind_each_hold(runner, capsys):
    lines = text_lines(runner, capsys, listing(*ROWS))
    assert [line for line in lines if line.startswith("  Held by job ")] == [
        "  Held by job job-waiting: 32 vCPU, dated hold (waiting), 30 min old "
        "(2026-11-24T11:30:00Z.7)",
        "  Held by job job-r: 32 vCPU, request hold, 2 h 14 min old, "
        "job state done, gate armed (request-r1)  [job finished]",
        "  Held by job job-elsewhere: 32 vCPU, request hold, 30 min old, "
        "job state unknown (request-r2)",
        "  Held by job job-unseen: 32 vCPU, unseen hold, age not reported "
        "(unseen-i-accepted00)",
    ]
    assert lines.count(NOTE) == 1


@pytest.mark.parametrize("job_state", ["done", "failed", "timeout"])
def test_text_marks_a_finished_request_without_calling_it_leaked(
    runner, capsys, job_state
):
    lines = text_lines(runner, capsys, listing(request_hold(job_state)))
    assert (
        "  Held by job job-r: 32 vCPU, request hold, 30 min old, "
        f"job state {job_state} (request-r1)  [job finished]"
    ) in lines
    assert NOTE in lines


@pytest.mark.parametrize(
    "row",
    [
        *[
            request_hold(state)
            for state in ("unknown", "pending", "running", "interrupted", "cancelled")
        ],
        # Only a request row carries its job's state.
        hold("unseen-i-1", "unseen", "job-r", job_state="done"),
    ],
    ids=str,
)
def test_text_does_not_show_an_unfinished_or_unknown_job_as_finished(
    runner, capsys, row
):
    lines = text_lines(runner, capsys, listing(row))
    assert any(line.startswith("  Held by job job-r: ") for line in lines)
    assert not any("finished]" in line or line == NOTE for line in lines)


@pytest.mark.parametrize("released", [True, False])
def test_cancel_of_a_finished_job_fails_without_a_code(
    runner, tmp_path, capsys, released
):
    """The refusal lacks the "nothing to cancel" marker, so it carries no
    ``batch_cancel_nothing_to_cancel``; it says what was released."""
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )
    outcome = (
        "; 1 stranded durable request(s) holding 32 vCPU released (2am#10251)"
        if released
        else ", nothing written"
    )
    refusal = (
        "job job-r already finished ('done') — its outcome stands, nothing "
        f"cancelled{outcome}"
    )
    runner.queue(
        "cancel", fake_completed("", returncode=1, stderr=f"error: {refusal}\n")
    )

    assert main(["sim", "--cancel", "job-r", "--format", "json"]) == 1

    error = _stderr_json(capsys)["error"]
    assert "code" not in error
    assert error["message"].endswith(refusal)
    assert runner.argvs_matching("cancel")[0][1:4] == ["cancel", "job-r", "--apply"]
