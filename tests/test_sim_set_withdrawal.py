"""Fleet evidence and staged job identities for batch-set retries (#9993)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set, sim_set_runtime
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_fleet_status import inventory
from test_sim_batch_launch_credentials import _sharded_request
from test_sim_commands import _approvals, _unit_outputs
from test_sim_commands import _request as command_request
from test_sim_commands import fake as command_fleet  # noqa: F401 (pytest fixture)
from test_sim_decks import batch_deck_request, write_request, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet
from test_sim_set_stall_retry import _fleet_job_store, _launch_clock, _shards


class _SaturatedFleet(_FakeRunner):
    """Refuses the first ``launch --apply`` for capacity, slowly enough for
    the set's scan to see the job stall; launches and finishes every job after.
    Real sleeps: the set's clock and the launch share one wall clock."""

    sleep = staticmethod(time.sleep)

    def __init__(self) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}
        self.refusing = True
        self.refused_job = None

    def __call__(self, argv, timeout_s):
        if self.refusing and "launch" in argv and "--apply" in argv:
            self.calls.append(list(argv))
            time.sleep(2.6)
            self.refusing = False
            self.refused_job = argv[3]
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if argv[-2].endswith(f"/{self.refused_job}/status.json"):
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        return super().__call__(argv, timeout_s)


class _NoStatusFleet(_FakeRunner):
    """Keep returning one status response for the first job; finish the replacement."""

    sleep = staticmethod(time.sleep)

    def __init__(self, status_read=None) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}
        self.launches = 0
        self.status_read = status_read or fake_completed(
            returncode=1, stderr="NoSuchKey"
        )

    def __call__(self, argv, timeout_s):
        if "launch" in argv and "--apply" in argv:
            self.launches += 1
        if argv[1:3] == ["status", "--json"]:
            self.calls.append(list(argv))
            return fake_completed(json.dumps(inventory()))
        if self.launches == 1 and argv[-2].endswith("/status.json"):
            self.calls.append(list(argv))
            return self.status_read
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("fleet", [_SaturatedFleet, _NoStatusFleet])
def test_the_real_run_sim_stall_is_cancelled_through_the_fleet_and_resubmitted(
    tmp_path, monkeypatch, capsys, fleet
):
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    runner = fleet()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=10.0, poll_interval_s=0.02)
    path = _write_request(tmp_path, request)
    _fleet_job_store(tmp_path)

    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=2.0,
        capacity_retries=1,
        sleep=lambda seconds: None,
    )

    (entry,) = envelope["requests"]
    assert entry["error"] is None and entry["capacity_retries"] == 1
    assert entry["report"] == str(tmp_path / "out" / "request" / "report.json")
    (fresh,) = entry["job_ids"]
    (stuck, _) = [shard["job_id"] for shard in entry["shards"]]
    assert _shards(entry) == {stuck: "cancelled", fresh: "done"}
    (withdrawal,) = runner.argvs_matching("cancel")
    assert withdrawal[1:4] == ["cancel-queued", stuck, "--apply"]
    assert len(runner.argvs_matching("launch", "--apply")) == 2
    assert (
        f"klt sim: {path}: batch job {stuck} did not launch within 2s (still "
        f"pending); cancelled {stuck} and re-submitting the member (retry 1 of 1) "
        "in 5s"
    ) in capsys.readouterr().err


def test_command_capacity_refusal_retries_with_only_a_request_wait_budget(
    tmp_path,
    monkeypatch,
    command_fleet,  # noqa: F811
):
    _launch_clock(monkeypatch)
    path = Path(command_request(tmp_path))
    request = json.loads(path.read_text())
    request["batch"] = {"capacity_wait_s": 0.01}
    path.write_text(json.dumps(request))
    command_fleet.outputs = _unit_outputs()
    events = []
    refused = None

    def transport(argv, timeout):
        nonlocal refused
        if argv[1] == "launch":
            job = argv[3]
            if refused is None:
                refused = job
            events.append(("launch", job))
            if job == refused:
                return fake_completed(returncode=75, stderr="capacity refused")
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith(f"/{refused}/status.json"):
            events.append(("confirm", refused))
            return fake_completed('{"state":"pending"}')
        return command_fleet(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    result = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        command_approvals=_approvals(tmp_path),
        capacity_retries=1,
        sleep=lambda _: None,
        cancel=lambda _, job: events.append(("cancel", job)),
    )

    (entry,) = result["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == 1
    assert entry["job_id"] != refused
    assert events[-3:] == [
        ("confirm", refused),
        ("cancel", refused),
        ("launch", entry["job_id"]),
    ]
    assert _shards(entry) == {refused: "cancelled", entry["job_id"]: "done"}


@pytest.mark.parametrize(
    "status_read",
    [fake_completed(returncode=1, stderr="AccessDenied"), fake_completed("incomplete")],
    ids=["access-denied", "malformed-json"],
)
def test_inconclusive_status_preserves_job_after_poll_timeout(
    tmp_path, monkeypatch, status_read
):
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    runner = _NoStatusFleet(status_read)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _launch_clock(monkeypatch)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=0.3, poll_interval_s=0.01)
    path = write_request(tmp_path, request)
    _fleet_job_store(tmp_path)
    out = tmp_path / "out"

    result = sim_set.run_sim_set(
        [str(path)],
        outdir=str(out),
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )

    (entry,) = result["requests"]
    assert runner.argvs_matching("cancel") == []
    (launch,) = runner.argvs_matching("launch", "--apply")
    assert entry["job_ids"] == [launch[3]]
    assert "capacity_retries" not in entry
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == [launch[3]]
    report = json.loads((out / "request" / "report.json").read_text())
    assert "batch_poll_timeout" in {
        d["code"] for d in report["corners"][0]["diagnostics"]
    }


def test_deck_member_withdraws_staged_job_before_replacement(tmp_path, monkeypatch):
    events = []

    class Fleet(_MultiFleet):
        def submit(self, config, job_id, spec, **kwargs):
            super().submit(config, job_id, spec, **kwargs)
            events.append(("staged", job_id))

        def launch(self, config, job_id, **kwargs):
            if len(self.specs) == 1:
                events.append(("refused", job_id))
                raise sb.BatchError("capacity full", code="batch_no_capacity")
            events.append(("launched", job_id))

    write_stub_engine(tmp_path)
    _install(monkeypatch, Fleet())
    transport = sb._run_subprocess

    def queued_status(argv, timeout):
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith("/status.json"):
            return fake_completed('{"state":"pending"}')
        return transport(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", queued_status)
    path = write_request(tmp_path, batch_deck_request(tmp_path))
    result = sim_set.run_sim_set(
        [str(path)],
        capacity_retries=1,
        outdir=str(tmp_path / "out"),
        cancel=lambda _, job_id: events.append(("cancelled", job_id)),
        sleep=lambda _: None,
    )

    (entry,) = result["requests"]
    assert entry["status"] == "pass"
    old, fresh = events[0][1], entry["job_id"]
    assert old != fresh
    assert events == [
        ("staged", old),
        ("refused", old),
        ("cancelled", old),
        ("staged", fresh),
        ("launched", fresh),
    ]
    assert entry["capacity_retries"] == 1
    assert _shards(entry)[old] == "cancelled"


def test_split_decks_record_each_staged_shard_and_its_terminal_state(
    tmp_path, monkeypatch
):
    from test_sim_decks_batch_split import _request

    write_stub_engine(tmp_path)
    poll = sb.poll_status
    fleet = _MultiFleet()
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "poll_status", poll)
    transport = sb._run_subprocess

    def with_status(argv, timeout):
        if argv[-2].endswith("/status.json"):
            return fake_completed(json.dumps(fleet.status))
        return transport(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", with_status)
    path = write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    outdir = tmp_path / "out"
    result = sim_set.run_sim_set([str(path)], outdir=str(outdir), capacity_retries=1)
    (entry,) = result["requests"]
    assert entry["status"] == "pass"
    assert len(fleet.specs) == 2
    assert set(entry["job_ids"]) == set(fleet.specs)
    assert _shards(entry) == dict.fromkeys(fleet.specs, "done")
    manifest = json.loads((outdir / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == entry["job_ids"]


class _RefusingCornerFleet(_FakeRunner):
    def __init__(self, *, exhaust):
        super().__init__()
        self.refused = []
        self.exhaust = exhaust
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report()}

    def __call__(self, argv, timeout_s):
        if "launch" in argv and "--apply" in argv:
            job = argv[argv.index("--job") + 1]
            if job in self.refused or len(self.refused) < 2 or self.exhaust:
                if job not in self.refused:
                    self.refused.append(job)
                self.calls.append(list(argv))
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith("/status.json"):
            job = argv[-2].split("/")[-2]
            if job in self.refused:
                self.calls.append(list(argv))
                return fake_completed(returncode=1, stderr="NoSuchKey")
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("inner_retries", [0, 1])
@pytest.mark.parametrize("outcome", ["recovered", "cancel_refused", "exhausted"])
def test_corner_capacity_refusals_survive_shard_merge_and_hold_admission(
    tmp_path, monkeypatch, inner_retries, outcome
):
    fleet = _RefusingCornerFleet(exhaust=outcome == "exhausted")
    if outcome == "cancel_refused":
        fleet.queue("cancel", fake_completed(returncode=1, stderr="nothing to cancel"))
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    # Force worker-first delivery of the refused shard report. Admission still runs.
    monkeypatch.setattr(sim_set_runtime._ShardTracker, "scan_stall", lambda *_: None)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    clock = _launch_clock(monkeypatch)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: clock.sleep)
    _write_body(tmp_path)
    paths = [
        str(
            write_request(
                tmp_path,
                _sharded_request(tmp_path, max_concurrent_jobs=1),
                "first.json",
            )
        ),
        str(write_request(tmp_path, _batch_request(tmp_path), "next.json")),
    ]
    _fleet_job_store(tmp_path)
    out = tmp_path / "out"
    report = sim_set.run_sim_set(
        paths,
        outdir=str(out),
        capacity_wait_s=0.02,
        capacity_retries=1,
        member_capacity_retries=inner_retries,
        max_in_flight=1,
        sleep=lambda _: None,
    )
    first, second = report["requests"]
    launches = fleet.argvs_matching("launch", "--apply")
    cancelled = fleet.argvs_matching("cancel")
    original = fleet.refused[:2]
    assert len(original) == 2
    attempts = 2 if outcome == "exhausted" else 1
    assert (
        clock.sleeps.count(sim_set.CAPACITY_RETRY_BACKOFF_S) == attempts * inner_retries
    )
    assert all(
        sum(argv[3] == job for argv in launches) >= 1 + inner_retries
        for job in original
    )
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == first["job_ids"]
    if outcome == "recovered":
        assert [argv[2] for argv in cancelled] == original
        assert first["capacity_retries"] == 1 and len(first["job_ids"]) == 2
        assert all(_shards(first)[job] == "cancelled" for job in original)
        fresh = next(argv for argv in launches if argv[3] not in original)
        assert fleet.calls.index(cancelled[-1]) < fleet.calls.index(fresh)
        assert second["job_ids"] == [launches[-1][3]]
    else:
        assert second["error"]["code"] == "not_launched" and not second["job_ids"]
        if outcome == "exhausted":
            outstanding = fleet.refused[2:]
            assert first["capacity_retries"] == 1
            member_report = json.loads(Path(first["report"]).read_text())
            assert {
                d["cause_code"]
                for c in member_report["corners"]
                for d in c["diagnostics"]
            } == {"batch_no_capacity"}
        else:
            outstanding = fleet.refused
            assert "capacity_retries" not in first
            assert len(cancelled) == 1
        assert first["job_ids"] == outstanding
        assert set(outstanding) == {
            job for job, state in _shards(first).items() if state == "pending"
        }
