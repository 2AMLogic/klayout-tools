"""Exercise the public fleet inventory command with a recorded provisioner transport."""

import json
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch
from klayout_tools.cli import main
from test_sim_batch import FAKE_BUCKET, _FakeRunner, _install_fake_batch_transport
from test_sim_batch_async import _setup, _stderr_json
from test_sim_job_status_requestless import _requestless_batch_env

AT = "2026-11-24T12:00:00Z"
EARLY = "2026-11-24T11:00:00+00:00"
LATE = "2026-11-24T11:30:00+00:00"
LIST = ["sim", "--list-jobs", "--format", "json"]
SPLIT_UNREPORTED = dict(vcpus_waiting=None, waiting_launch_count=None)
UNLISTED = dict(reservations=None)  # no per-hold rows (test_sim_batch_fleet_holds)
UNREPORTED = (
    dict(vcpus_reserved=None, reservation_count=None, oldest_reservation_at=None)
    | SPLIT_UNREPORTED
    | UNLISTED
)
TAIL = (
    "These budgets do not show Spot capacity or whether a job fits "
    "its profile vCPU slice."
)
CAP = "Instance cap: 1 of 10 (remaining unknown)"
CAP_EMPTY = "Instance cap: 1 of 10 (9 remaining)"
NOT_REPORTED = "  Waiting launches: not reported by the fleet provisioner"
OTHER = (
    "  Other reservations: {count} holding {vcpus} vCPU (admitted launches not "
    "yet in the inventory, or holds that outlived their job)"
)


def instance(id_, job, at):
    return dict(
        id=id_,
        type="m7i.4xlarge",
        az="us-east-1a",
        state="running",
        lifecycle="spot",
        launch_time=at,
        job_id=job,
        image_profile="sim",
    )


def inventory(*rows, budget=96):
    return dict(
        observed_at=AT,
        instances=list(rows),
        instance_count=len(rows),
        instance_cap=10,
        vcpus_in_use=16 * len(rows),
        vcpu_budget=budget,
    )


def reservations(vcpus, count, oldest):
    """What a provisioner older than the waiting split sends."""
    return dict(
        vcpus_reserved=vcpus, reservation_count=count, oldest_reservation_at=oldest
    )


def waiting(held, vcpus, launches):
    """The same figures with the part held by waiting launches added."""
    return held | dict(vcpus_waiting=vcpus, waiting_launch_count=launches)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    fake = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=fake)
    _requestless_batch_env(tmp_path, monkeypatch)
    return fake


def test_groups_rows_and_keeps_mixed_states_and_missing_tags(runner, capsys):
    late = instance("i-late", "b", LATE) | {"state": "pending"}
    early = instance("i-early", "b", EARLY)
    alone = instance("i-alone", "a", EARLY)
    missing = instance("i-other", None, EARLY) | {
        "image_profile": None,
        "lifecycle": "on-demand",
    }
    runner.default = fake_completed(json.dumps(inventory(late, missing, alone, early)))
    assert main(LIST) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["schema_version"] == 3 and result["observed_at"] == AT
    assert result["fleet"] == dict(
        instance_count=4,
        instance_cap=10,
        instance_headroom=None,
        reservation_status="omitted",
        vcpus_in_use=64,
        **UNREPORTED,
        vcpu_budget=96,
        vcpu_headroom=None,
    )
    assert [j["job_id"] for j in result["jobs"]] == ["a", "b", None]
    group = result["jobs"][1]
    assert group["instance_count"] == 2 and group["launched_at"] == EARLY
    assert [row["state"] for row in group["instances"]] == ["running", "pending"]
    assert group["instances"][0] == {k: v for k, v in early.items() if k != "job_id"}
    assert result["jobs"][2]["instances"][0]["image_profile"] is None
    # One inventory read, then a job.json head per listed job (issue #11675).
    assert sum("status" in call for call in runner.calls) == 1
    assert runner.calls[0][1:] == [
        "status",
        "--json",
        "--profile",
        sim_batch.DEFAULT_BATCH_PROFILE,
        "--region",
        "us-east-1",
    ]


def test_orders_jobs_by_instant_across_timestamp_formats(runner, capsys):
    local = instance("i-local", "first", "2026-11-24T12:00:00+01:00")
    utc = instance("i-utc", "second", "2026-11-24T11:00:00.100Z")
    runner.default = fake_completed(json.dumps(inventory(utc, local)))
    assert main(LIST) == 0
    assert [job["job_id"] for job in json.loads(capsys.readouterr().out)["jobs"]] == [
        "first",
        "second",
    ]


def test_failed_parse_retains_redacted_script_diagnostic(runner, capsys):
    runner.default = fake_completed(
        "bad json", stderr=f"lookup failed for {FAKE_BUCKET}"
    )
    assert main(LIST) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_fleet_status_unreadable"
    assert "lookup failed for <bucket>" in error["message"]


def test_missing_provisioner_is_a_typed_error(runner, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(tmp_path / "missing-script"))
    assert main(LIST) == 1
    assert _stderr_json(capsys)["error"]["code"] == "batch_fleet_status_unreadable"
    assert runner.calls == []


def test_empty_fleet_and_no_budget(runner, capsys):
    runner.default = fake_completed(json.dumps(inventory(budget=None)))
    assert main(LIST) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["jobs"] == []
    assert result["fleet"] == dict(
        instance_count=0,
        instance_cap=10,
        instance_headroom=None,
        reservation_status="omitted",
        vcpus_in_use=0,
        **UNREPORTED,
        vcpu_budget=None,
        vcpu_headroom=None,
    )
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    "held, budget, vcpus_left, instances_left",
    [
        (reservations(48, 3, EARLY), 96, 32, None),
        (reservations(0, 0, None), 96, 80, 9),
        (reservations(0, 0, None), None, None, 9),
        (reservations(0, 1, None), 96, 80, None),
        # Reservations can push the total past the budget. Keep the difference.
        (reservations(192, 6, EARLY), 96, -112, None),
        (reservations(48, 3, EARLY), None, None, None),
        # The headroom does not depend on the age, so an undated hold is usable.
        (reservations(48, 3, None), 96, 32, None),
        # A waiting launch holds its vCPU like any other reservation: the split
        # does not change the headroom, and a null split is kept apart.
        (waiting(reservations(48, 3, EARLY), 32, 2), 96, 32, None),
        (waiting(reservations(48, 3, EARLY), 48, 3), 96, 32, None),
        (waiting(reservations(48, 3, EARLY), 0, 0), 96, 32, None),
        (waiting(reservations(0, 0, None), 0, 0), 96, 80, 9),
        (waiting(reservations(48, 3, EARLY), None, None), 96, 32, None),
    ],
)
def test_fleet_headroom(runner, capsys, held, budget, vcpus_left, instances_left):
    listed = inventory(instance("i-example", "job-a", EARLY), budget=budget)
    runner.default = fake_completed(json.dumps(listed | held))
    assert main(LIST) == 0
    assert json.loads(capsys.readouterr().out)["fleet"] == dict(
        instance_count=1,
        instance_cap=10,
        instance_headroom=instances_left,
        reservation_status="reported",
        vcpus_in_use=16,
        **(UNLISTED | SPLIT_UNREPORTED | held),
        vcpu_budget=budget,
        vcpu_headroom=vcpus_left,
    )


@pytest.mark.parametrize(
    "held",
    [
        {},
        UNREPORTED,
        reservations(None, 0, None),
        reservations(None, 3, EARLY),
        # A split beside an unknown total describes nothing and is dropped.
        waiting(UNREPORTED, 256, 8),
        waiting(reservations(None, 3, EARLY), 0, 0),
    ],
    ids=str,
)
def test_unreported_reservations_leave_both_headrooms_unknown(runner, capsys, held):
    listed = inventory(instance("i-example", "job-a", EARLY)) | held
    runner.default = fake_completed(json.dumps(listed))
    assert main(LIST) == 0
    result = json.loads(capsys.readouterr().out)
    assert {key: result["fleet"][key] for key in UNREPORTED} == UNREPORTED
    assert result["fleet"]["instance_headroom"] is None
    assert result["fleet"]["vcpu_budget"] == 96
    assert result["fleet"]["vcpu_headroom"] is None
    assert [job["job_id"] for job in result["jobs"]] == ["job-a"]


@pytest.mark.parametrize(
    "held",
    [
        reservations("48", 3, EARLY),
        reservations(-1, 3, EARLY),
        reservations(True, 3, EARLY),
        reservations(48, None, EARLY),
        reservations(48, 1.5, EARLY),
        reservations(48, 3, "yesterday"),
        reservations(48, 3, "2026-11-24T11:00:00"),
        reservations(48, 3, 0),
        # An invalid field is refused even when the vCPU figure is null.
        reservations(None, "three", None),
        # A count of zero cannot hold vCPU or have an oldest reservation.
        reservations(48, 0, None),
        reservations(0, 0, EARLY),
        {"vcpus_reserved": 0},
        # The waiting figures are counters like the others.
        waiting(reservations(48, 3, EARLY), "32", 2),
        waiting(reservations(48, 3, EARLY), -1, 2),
        waiting(reservations(48, 3, EARLY), True, 2),
        waiting(reservations(48, 3, EARLY), 32, 1.5),
        waiting(reservations(48, 3, EARLY), 32, "two"),
        waiting(reservations(48, 3, EARLY), 32, -2),
        # Waiting launches are reservations, so each figure fits in its total.
        waiting(reservations(48, 3, EARLY), 64, 2),
        waiting(reservations(48, 3, EARLY), 32, 4),
        waiting(reservations(0, 0, None), 1, 0),
        waiting(reservations(0, 0, None), 0, 1),
        # The provisioner sends the pair together or not at all.
        waiting(reservations(48, 3, EARLY), 32, None),
        reservations(48, 3, EARLY) | dict(waiting_launch_count=2),
        # An invalid split is refused even when the vCPU held is unknown.
        UNREPORTED | dict(vcpus_waiting=-1, waiting_launch_count=8),
    ],
    ids=str,
)
def test_invalid_reservations_are_a_typed_error(runner, capsys, held):
    runner.default = fake_completed(json.dumps(inventory() | held))
    assert main(LIST) == 1
    assert _stderr_json(capsys)["error"]["code"] == "batch_fleet_status_unreadable"


@pytest.mark.parametrize(
    "held, budget, expected",
    [
        (
            reservations(48, 3, "2026-11-24T09:46:00Z"),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 48 reserved of 96 (32 remaining)",
                "Launch reservations: 3 holding 48 vCPU, oldest 2 h 14 min old",
                "@NR@",
                "@TAIL@",
            ],
        ),
        (
            reservations(16, 1, LATE),
            None,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 16 reserved (budget unavailable)",
                "Launch reservations: 1 holding 16 vCPU, oldest 30 min old",
                "@NR@",
                "@TAIL@",
            ],
        ),
        # A reservation stamped by a host whose clock runs ahead.
        (
            reservations(16, 1, "2026-11-24T12:00:30Z"),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 16 reserved of 96 (64 remaining)",
                "Launch reservations: 1 holding 16 vCPU, oldest 0 min old",
                "@NR@",
                "@TAIL@",
            ],
        ),
        (
            reservations(16, 1, None),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 16 reserved of 96 (64 remaining)",
                "Launch reservations: 1 holding 16 vCPU, oldest age not reported",
                "@NR@",
                "@TAIL@",
            ],
        ),
        # The fleet of 2026-12-24: nothing running, most of the budget waiting.
        (
            waiting(reservations(448, 14, EARLY), 256, 8),
            224,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 448 reserved of 224 (-240 remaining)",
                "Launch reservations: 14 holding 448 vCPU, oldest 1 h 0 min old",
                "  Waiting launches: 8 holding 256 vCPU",
                OTHER.format(count=6, vcpus=192),
                "@TAIL@",
            ],
        ),
        # Every reservation waits, and none does.
        (
            waiting(reservations(64, 2, EARLY), 64, 2),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 64 reserved of 96 (16 remaining)",
                "Launch reservations: 2 holding 64 vCPU, oldest 1 h 0 min old",
                "  Waiting launches: 2 holding 64 vCPU",
                OTHER.format(count=0, vcpus=0),
                "@TAIL@",
            ],
        ),
        (
            waiting(reservations(16, 1, LATE), 0, 0),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 16 reserved of 96 (64 remaining)",
                "Launch reservations: 1 holding 16 vCPU, oldest 30 min old",
                "  Waiting launches: 0 holding 0 vCPU",
                OTHER.format(count=1, vcpus=16),
                "@TAIL@",
            ],
        ),
        # A null split reads like an absent one.
        (
            waiting(reservations(48, 3, EARLY), None, None),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use + 48 reserved of 96 (32 remaining)",
                "Launch reservations: 3 holding 48 vCPU, oldest 1 h 0 min old",
                "@NR@",
                "@TAIL@",
            ],
        ),
        (
            reservations(0, 0, None),
            96,
            [
                CAP_EMPTY,
                "Shared vCPU budget: 16 in use + 0 reserved of 96 (80 remaining)",
                "Launch reservations: none",
                "@TAIL@",
            ],
        ),
        (
            waiting(reservations(0, 0, None), 0, 0),
            96,
            [
                CAP_EMPTY,
                "Shared vCPU budget: 16 in use + 0 reserved of 96 (80 remaining)",
                "Launch reservations: none",
                "@TAIL@",
            ],
        ),
        (
            {},
            None,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use (budget unavailable)",
                "Launch reservations: not reported by the fleet provisioner, "
                "so remaining vCPU is unknown",
                "@TAIL@",
            ],
        ),
        # A split beside an unknown total says nothing.
        (
            UNREPORTED | dict(vcpus_waiting=256, waiting_launch_count=8),
            96,
            [
                "@CAP@",
                "Shared vCPU budget: 16 in use of 96 (remaining unknown)",
                "Launch reservations: unavailable (provisioner returned null), "
                "so remaining vCPU is unknown",
                "@TAIL@",
            ],
        ),
    ],
)
def test_text_output_states_reservations(runner, capsys, held, budget, expected):
    listed = inventory(instance("i-example", "job-a", EARLY), budget=budget)
    runner.default = fake_completed(json.dumps(listed | held))
    assert main(["sim", "--list-jobs", "--format", "text"]) == 0
    lines = capsys.readouterr().out.splitlines()
    expected = [
        line.replace("@CAP@", CAP).replace("@NR@", NOT_REPORTED).replace("@TAIL@", TAIL)
        for line in expected
    ]
    assert lines[: 1 + len(expected)] == [f"Fleet at {AT}", *expected]
    assert lines[-1] == "  i-example  m7i.4xlarge  us-east-1a  running"


def test_request_supplies_region_and_profile(tmp_path, monkeypatch, runner, capsys):
    path = _setup(tmp_path, monkeypatch, runner)
    req = json.loads(path.read_text())
    req["batch"].update(profile="inventory-reader", region="us-west-2")
    path.write_text(json.dumps(req))
    runner.default = fake_completed(
        json.dumps(inventory(instance("i-example", "job-a", EARLY)))
    )
    assert main(["sim", str(path), "--list-jobs", "--format", "text"]) == 0
    text = capsys.readouterr().out
    assert "job-a" in text and AT in text
    assert CAP in text
    assert "Shared vCPU budget: 16 in use of 96" in text
    assert "Spot capacity" in text and "profile vCPU slice" in text
    assert sum("status" in call for call in runner.calls) == 1
    assert runner.calls[0][-4:] == [
        "--profile",
        "inventory-reader",
        "--region",
        "us-west-2",
    ]


@pytest.mark.parametrize(
    "response",
    [
        fake_completed("", returncode=1, stderr=f"cannot read {FAKE_BUCKET}"),
        fake_completed("", returncode=2, stderr="unknown argument --json"),
        subprocess.TimeoutExpired("status", 90),
        FileNotFoundError("missing script"),
        fake_completed("not JSON"),
        fake_completed("[]"),
        fake_completed('{"instances": []}'),
        fake_completed(json.dumps(inventory() | {"instance_count": 1})),
        fake_completed(json.dumps(inventory() | {"instance_count": False})),
        fake_completed(json.dumps(inventory() | {"instances": {}})),
        fake_completed(json.dumps(inventory({"id": "i-bad"}))),
        fake_completed(json.dumps(inventory() | {"vcpu_budget": "unknown"})),
    ],
)
def test_unreadable_inventory_is_a_typed_error(runner, response, capsys):
    runner.queue("status", response)
    assert main(LIST) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_fleet_status_unreadable"
    assert FAKE_BUCKET not in error["message"]
    if getattr(response, "returncode", 0) == 1:
        assert "cannot read <bucket>" in error["message"]
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    "conflict",
    [
        ["--dry-run"],
        ["--submit-only"],
        ["--wait-for-capacity", "0"],
        ["--attach", "job"],
        ["--job-status", "job"],
        ["--cancel", "job"],
        ["--op-lint"],
        ["--pdk-root", "/missing"],
        ["--batch-set", "missing.json"],
        ["--backend", "local"],
    ],
)
def test_conflict_refused_before_fleet_call(runner, conflict, capsys):
    assert main([*LIST, *conflict]) == 2
    assert "--list-jobs" in _stderr_json(capsys)["error"]["message"]
    assert runner.calls == []
