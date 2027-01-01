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
    UNREPORTED,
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


def test_hold_rows_and_waiting_split_do_not_count_instances(runner, capsys):
    rows = [
        hold("a", "dated", "job-1", vcpu=16, waiting=True),
        hold("b", "dated", "job-2", vcpu=16, waiting=True),
        hold("c", "request", "job-3", vcpu=16),
    ]
    document = listing(*rows)
    fleet = listed(runner, capsys, document)
    assert fleet["instance_headroom"] is None
    assert fleet["vcpu_headroom"] == 32
    assert fleet["reservations"] == rows
    assert (fleet["waiting_launch_count"], fleet["vcpus_waiting"]) == (2, 32)

    lines = text_lines(runner, capsys, document)
    assert "Instance cap: 1 of 10 (remaining unknown)" in lines
    assert "Shared vCPU budget: 16 in use + 48 reserved of 96 (32 remaining)" in lines
    assert "  Waiting launches: 2 holding 32 vCPU" in lines
    assert any(
        line.startswith("  Other reservations: 1 holding 16 vCPU") for line in lines
    )
    assert len([line for line in lines if line.startswith("  Held by job ")]) == 3


@pytest.fixture
def fleet_inventory():
    rows = [instance(f"i-{i}", "job-a", EARLY) for i in range(24)]
    return inventory(*rows, budget=1024) | {"instance_cap": 64}


def test_empty_ledger_leaves_only_visible_usage(runner, capsys, fleet_inventory):
    document = fleet_inventory | reservations(0, 0, None) | {"reservations": []}
    fleet = listed(runner, capsys, document)
    assert fleet["reservation_status"] == "reported"
    assert fleet["instance_headroom"] == 40
    assert fleet["vcpu_headroom"] == 640
    lines = text_lines(runner, capsys, document)
    assert "Instance cap: 24 of 64 (40 remaining)" in lines
    assert "Launch reservations: none" in lines


def ledger_warning(reason):
    return (
        "WARNING: cannot read the launch reservations under "
        f"{FAKE_BUCKET}/_admission/inflight/ ({reason}) — vcpus_reserved, "
        "reservation_count, oldest_reservation_at, vcpus_waiting, "
        "waiting_launch_count and reservations are null\n"
    )


@pytest.mark.parametrize("args", [LIST, TEXT], ids=["json", "text"])
@pytest.mark.parametrize(
    "held, warning, status, explanation",
    [
        ({}, "", "omitted", "not reported by the fleet provisioner"),
        (UNREPORTED, "", "unavailable", "unavailable (provisioner returned null)"),
        (
            UNREPORTED,
            ledger_warning("not all were checked within 60s"),
            "timeout",
            "reservation check timed out",
        ),
        (
            UNREPORTED,
            ledger_warning(f"access denied to {FAKE_BUCKET}"),
            "read_failed",
            "reservation ledger read failed",
        ),
    ],
)
def test_missing_ledger_keeps_jobs_and_only_reports_a_known_reason(
    runner, capsys, fleet_inventory, args, held, warning, status, explanation
):
    noise = f"unrelated lookup of {FAKE_BUCKET} (not all were checked within 5s)\n"
    runner.queue(
        "status --json",
        fake_completed(json.dumps(fleet_inventory | held), stderr=noise + warning),
    )
    assert main(args) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert FAKE_BUCKET not in output.out and "unrelated" not in output.out
    assert "access denied" not in output.out
    status_call, identity_call = runner.calls
    assert status_call[1:3] == ["status", "--json"]
    assert "head-object" in identity_call

    if args == LIST:
        report = json.loads(output.out)
        assert [job["job_id"] for job in report["jobs"]] == ["job-a"]
        fleet = report["fleet"]
        assert (fleet["instance_count"], fleet["instance_cap"]) == (24, 64)
        assert fleet["instance_headroom"] is fleet["vcpu_headroom"] is None
        assert fleet["reservation_status"] == status
    else:
        assert "job-a: 24 instance(s)" in output.out
        assert "Instance cap: 24 of 64 (remaining unknown)" in output.out
        assert "40 remaining" not in output.out
        assert f"Launch reservations: {explanation}," in output.out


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
