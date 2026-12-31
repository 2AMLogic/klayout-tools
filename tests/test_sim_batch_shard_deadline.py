"""The paid dispatch cutoff across uploads, admissions and retry passes (#12243)."""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_batch import _FakeClock, _SbTime
from test_sim_batch_async import _launch_dies_on
from test_sim_batch_async_hosts import _cli_error
from test_sim_batch_capacity_budget import _shard_map
from test_sim_batch_capacity_retry import _fleet as corner_fleet
from test_sim_batch_launch_recovery import _corner_request
from test_sim_batch_submit_preserves_state import _serve_uploaded_contracts
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_capacity import _fleet as deck_fleet


@pytest.mark.parametrize("status_at", [20, 80])
def test_repeat_submit_shares_its_deadline_with_admission(
    tmp_path, monkeypatch, capsys, status_at
):
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=True)
    _serve_uploaded_contracts(monkeypatch)
    args = [
        "sim",
        str(path),
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
        "--submit-only",
        "--max-concurrent-jobs",
        "2",
        "--wait-for-capacity",
        "60",
    ]
    with monkeypatch.context() as interrupted:
        _launch_dies_on(interrupted, nth=2)
        assert main(args) == 1
    capsys.readouterr()
    manifest = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before = manifest.read_bytes()
    rows = json.loads(before)["shards"]
    assert [row["state"] for row in rows] == ["launched", "submitted"]
    clock = _FakeClock()
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    transport = sb._run_subprocess
    limits, paid = [], []

    def delayed(argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            limits.append(timeout_s)
            clock.now = 10
        if argv[-2].endswith("/status.json"):
            limits.append(timeout_s)
            clock.now = status_at
        if "--apply" in argv:
            paid.append((clock.now, timeout_s))
        return transport(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", delayed)
    if status_at > 60:
        assert main(args) == 1
        assert _cli_error(capsys)["code"] == "batch_launch_budget_expired"
        assert manifest.read_bytes() == before
        assert paid == []
        monkeypatch.setattr(sb, "_run_subprocess", transport)
    assert main(args) == 0
    assert limits == [60, 50]
    if status_at < 60:
        assert paid == [(20, 40)]
    assert [argv[3] for argv in fleet.argvs_matching("--apply")] == [
        row["job_id"] for row in rows
    ]


def test_delayed_shard_backoff_wake_ends_the_wait(tmp_path, monkeypatch, capsys):
    path, fleet = _corner_request(tmp_path, monkeypatch, two_hosts=True)
    clock = _FakeClock()

    def delayed(seconds):
        clock.sleep(seconds)
        clock.now = max(clock.now, 60)

    monkeypatch.setattr(sb, "time", _SbTime(clock))
    monkeypatch.setattr(sb.time, "sleep", delayed)
    monkeypatch.setattr(sb.random, "random", lambda: 1.0)
    fleet.launch_outcomes = [fake_completed(returncode=75, stderr="no capacity")]
    args = [
        "sim",
        str(path),
        "-o",
        str(tmp_path / "out"),
        "--format",
        "json",
        "--submit-only",
        "--wait-for-capacity",
        "60",
    ]
    assert main(args) == 1
    assert _cli_error(capsys)["code"] == "batch_no_capacity"
    assert clock.sleeps == [1.0]
    assert len(fleet.argvs_matching("--apply")) == 1


def test_uncapped_corner_upload_cannot_restart_the_launch_budget(tmp_path, monkeypatch):
    clock = _FakeClock()
    submit = sb.submit_job

    def slow_upload(*args, **kwargs):
        submit(*args, **kwargs)
        clock.now = 61.0

    monkeypatch.setattr(sb, "submit_job", slow_upload)
    runner, _, (corners, _, _) = corner_fleet(
        tmp_path, monkeypatch, hosts=2, max_concurrent=None, wait_s=60, clock=clock
    )

    assert not runner.argvs_matching("launch", "--apply")
    assert all(
        c["diagnostics"][0]["cause_code"] == "batch_launch_budget_expired"
        for c in corners
    )
    assert all(row["state"] == "submitted" for row in _shard_map(tmp_path).values())


@pytest.mark.parametrize(
    ("submit_only", "cap", "retries", "launch_at"),
    [
        (True, None, 0, None),
        (False, None, 0, None),
        (False, 1, 0, 61),
        (False, None, 1, 66),
    ],
    ids=["submit-only", "blocking", "capped", "retry-pass"],
)
def test_deadline_at_dispatch_after_upload(
    tmp_path, monkeypatch, submit_only, cap, retries, launch_at
):
    fleet, clock = deck_fleet(monkeypatch)
    submit = sb.submit_job
    paid = []

    def slow_upload(*args, **kwargs):
        submit(*args, **kwargs)
        clock.now = max(clock.now, 61.0)

    def record(job, attempt):
        paid.append((job, clock.now))

    monkeypatch.setattr(sb, "submit_job", slow_upload)
    fleet.launcher.refuse = record
    request = _request(tmp_path, count=2, capacity_wait_s=60, capacity_retries=retries)
    if cap is not None:
        request["batch"]["max_concurrent_jobs"] = cap
    if submit_only:
        with pytest.raises(SimError) as err:
            _run(tmp_path, request, max_units_per_job=1, submit_only=True)
        assert err.value.code == "batch_launch_budget_expired"
    else:
        report = _run(tmp_path, request, max_units_per_job=1)
        assert report["status"] == ("error" if launch_at is None else "pass")
    rows = json.loads((tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).read_text())[
        "shards"
    ]
    if launch_at is None:
        assert paid == [] and all(row["state"] == "submitted" for row in rows)
    else:
        assert sorted(paid) == sorted((row["job_id"], launch_at) for row in rows)
