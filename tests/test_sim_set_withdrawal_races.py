"""Regression cases for the batch-set withdrawal decision (#9993)."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import (
    sim_batch_cancel,
    sim_batch_observer,
    sim_set,
    sim_set_member,
    sim_set_runtime,
)
from klayout_tools.sim_batch_observer import INSTANCE_LISTED_STATE
from klayout_tools.sim_batch_receipt import receipt_confirms_allocation
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_set_stall_retry import _fleet_job_store, _shards
from test_sim_set_withdrawal import _NoStatusFleet


def _setup(tmp_path, monkeypatch, fleet, *, poll_timeout=0.6):
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=poll_timeout, poll_interval_s=0.01)
    _fleet_job_store(tmp_path)
    return str(_write_request(tmp_path, request))


def _clocked_polls(monkeypatch, clock):
    """Use one simulated clock for the poller's and scheduler's deadlines."""

    class Tracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory):
            super().__init__(clock.monotonic, inventory=inventory)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", Tracker)
    monkeypatch.setattr(
        sb.poll_status,
        "__kwdefaults__",
        {**sb.poll_status.__kwdefaults__, "monotonic": clock.monotonic},
    )
    monkeypatch.setattr(
        sb._run_batch_job,
        "__kwdefaults__",
        {**sb._run_batch_job.__kwdefaults__, "sleep": clock.sleep},
    )


class _BootingFleet(_NoStatusFleet):
    """The successful launch has an instance, but the harness is still booting."""

    def __init__(self, inventory_available, status_read, clock):
        super().__init__(status_read)
        self.clock = clock
        self.inventory_available = inventory_available
        self.job = None
        self.allocated_at = None

    def __call__(self, argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            self.calls.append(list(argv))
            if not self.inventory_available:
                return fake_completed(returncode=1, stderr="inventory unavailable")
            booting = instance("i-booting", self.job, AT) | {"state": "pending"}
            return fake_completed(json.dumps(inventory(booting)))
        if "launch" in argv and "--apply" in argv:
            self.job = argv[3]
            self.allocated_at = self.clock.monotonic()
        if (
            argv[-2].endswith("/status.json")
            and self.clock.monotonic() - self.allocated_at > 0.2
        ):
            self.calls.append(list(argv))
            return self.default
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("inventory_available", [True, False])
@pytest.mark.parametrize("status_read", [None, fake_completed('{"state":"pending"}')])
def test_allocated_instance_survives_slow_boot(
    tmp_path, monkeypatch, inventory_available, status_read
):
    clock = _FakeClock()
    fleet = _BootingFleet(inventory_available, status_read, clock)
    path = _setup(tmp_path, monkeypatch, fleet)
    _clocked_polls(monkeypatch, clock)
    result = sim_set.run_sim_set(
        [path],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    (entry,) = result["requests"]
    assert entry["status"] == "not_checked" and entry["error"] is None
    assert entry["job_ids"] == [fleet.job]
    assert "capacity_retries" not in entry
    assert fleet.argvs_matching("cancel") == []
    assert len(fleet.argvs_matching("launch", "--apply")) == 1
    assert fleet.argvs_matching("status", "--json")


class _DelayedInventoryFleet(_BootingFleet):
    """The launch acknowledges allocation before EC2 inventory can see it."""

    def __call__(self, argv, timeout_s):
        if argv[1:3] == ["status", "--json"] and (
            self.clock.monotonic() - self.allocated_at < 0.15
        ):
            self.calls.append(list(argv))
            return fake_completed(json.dumps(inventory()))
        result = super().__call__(argv, timeout_s)
        if "launch" in argv and "--apply" in argv:
            return fake_completed(
                f"  i-0123456789abcdef0\nlaunched 1 instance(s) for job {self.job}\n"
            )
        return result


@pytest.mark.parametrize("status_read", [None, fake_completed('{"state":"pending"}')])
def test_confirmed_allocation_survives_delayed_inventory(
    tmp_path, monkeypatch, status_read
):
    clock = _FakeClock()
    fleet = _DelayedInventoryFleet(True, status_read, clock)
    path = _setup(tmp_path, monkeypatch, fleet)
    _clocked_polls(monkeypatch, clock)
    result = sim_set.run_sim_set(
        [path],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    (entry,) = result["requests"]
    (launch,) = fleet.argvs_matching("launch", "--apply")
    assert fleet.argvs_matching("cancel") == []
    assert entry["status"] == "not_checked" and entry["error"] is None
    assert entry["job_ids"] == [launch[3]]
    assert "capacity_retries" not in entry


class _FlickeringInventoryFleet(_BootingFleet):
    """The inventory lists the job's instance once, then stops listing it; the
    harness publishes ``pending`` only after that first inventory read."""

    def __init__(self, clock):
        super().__init__(True, None, clock)
        self.inventory_reads = 0

    def __call__(self, argv, timeout_s):
        if argv[1:3] == ["status", "--json"]:
            self.inventory_reads += 1
            if self.inventory_reads > 1:
                self.calls.append(list(argv))
                return fake_completed(json.dumps(inventory()))
        elif self.inventory_reads:
            self.status_read = fake_completed('{"state":"pending"}')
        return super().__call__(argv, timeout_s)


def test_instance_seen_in_inventory_survives_a_later_pending_status(
    tmp_path, monkeypatch
):
    """An inventory read that lists the job's instance is evidence of allocation
    whatever the harness publishes afterwards and whatever later reads show."""
    clock = _FakeClock()
    fleet = _FlickeringInventoryFleet(clock)
    path = _setup(tmp_path, monkeypatch, fleet)
    _clocked_polls(monkeypatch, clock)
    result = sim_set.run_sim_set(
        [path],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    (entry,) = result["requests"]
    assert fleet.inventory_reads >= 1
    assert fleet.argvs_matching("cancel") == []
    assert len(fleet.argvs_matching("launch", "--apply")) == 1
    assert entry["status"] == "not_checked" and entry["error"] is None
    assert entry["job_ids"] == [fleet.job]
    assert "capacity_retries" not in entry


class _ResumedBootFleet(_NoStatusFleet):
    """The launch confirms an instance, but neither the harness's status nor the
    inventory shows it before ``done_at`` on the simulated clock."""

    def __init__(self, confirm_launch, clock):
        super().__init__()
        self.confirm_launch = confirm_launch
        self.clock = clock
        self.done_at = float("inf")
        self.cancelled = set()
        # A resume maps each reported corner back to its point.
        self.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}

    def __call__(self, argv, timeout_s):
        if argv[1] == "cancel-queued":
            self.cancelled.add(argv[2])
        if argv[-2].endswith("/status.json"):
            if argv[-2].split("/")[-2] in self.cancelled:
                self.calls.append(list(argv))
                return fake_completed(_status("cancelled"))
            if self.clock.monotonic() >= self.done_at:
                self.calls.append(list(argv))
                return self.default
        result = super().__call__(argv, timeout_s)
        if self.confirm_launch and "launch" in argv and "--apply" in argv:
            return fake_completed(
                f"  i-0123\nlaunched 1 instance(s) for job {argv[3]}\n"
            )
        return result


@pytest.mark.parametrize("confirm_launch", [True, False], ids=["allocated", "queued"])
def test_resume_restores_the_launch_allocation_confirmation(
    tmp_path, monkeypatch, confirm_launch
):
    """The submit receipt keeps the provisioner's allocation confirmation, so a
    resume that attaches the job does not mistake a booting instance for a
    queued job. A launch that confirmed nothing still withdraws its stalled job."""
    clock = _FakeClock()
    fleet = _ResumedBootFleet(confirm_launch, clock)
    path = _setup(tmp_path, monkeypatch, fleet, poll_timeout=0.3)
    _clocked_polls(monkeypatch, clock)
    out = tmp_path / "out"

    prior = sim_set.run_sim_set([path], outdir=str(out), sleep=lambda _: None)
    (previous,) = prior["requests"]
    (first,) = fleet.argvs_matching("launch", "--apply")
    assert previous["status"] == "error" and previous["job_ids"] == [first[3]]
    receipt = json.loads((out / "request" / "batch-receipt.json").read_text())
    assert receipt.get("allocation_confirmed") is (True if confirm_launch else None)

    fleet.done_at = clock.monotonic() + 0.2
    resumed = sim_set.run_sim_set(
        [path],
        outdir=str(out),
        resume=True,
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )

    (entry,) = resumed["requests"]
    launches = fleet.argvs_matching("launch", "--apply")
    assert entry["status"] == "not_checked" and entry["error"] is None
    if confirm_launch:
        assert fleet.argvs_matching("cancel") == []
        assert len(launches) == 1
        assert entry["job_ids"] == [first[3]]
        assert "capacity_retries" not in entry
        assert _shards(entry) == {first[3]: "done"}
        return
    (cancel,) = fleet.argvs_matching("cancel")
    assert cancel[2] == first[3]
    assert entry["capacity_retries"] == 1 and len(launches) == 2
    assert _shards(entry) == {first[3]: "cancelled", launches[1][3]: "done"}


@pytest.mark.parametrize(
    "refusal,code",
    [(_CAPACITY_REFUSAL, "batch_no_capacity"), (_CAP_REFUSAL, "batch_concurrency_cap")],
)
def test_direct_refusal_checks_current_state_before_cancel(
    tmp_path, monkeypatch, refusal, code
):
    fleet = _NoStatusFleet(fake_completed(_status("running")))
    fleet.queue("launch --job", fake_completed(returncode=75, stderr=refusal))
    path = _setup(tmp_path, monkeypatch, fleet)
    sibling = tmp_path / "sibling.json"
    sibling.write_text(Path(path).read_text())
    result = sim_set.run_sim_set(
        [path, str(sibling)],
        outdir=str(tmp_path / "out"),
        capacity_retries=1,
        max_in_flight=1,
        sleep=lambda _: None,
    )
    first, second = result["requests"]
    (launch,) = fleet.argvs_matching("launch", "--apply")
    job_id = launch[3]
    assert fleet.argvs_matching("status.json")
    assert fleet.argvs_matching("cancel") == []
    assert first["error"]["code"] == code
    assert first["job_ids"] == [job_id]
    assert _shards(first) == {job_id: "running"}
    assert "capacity_retries" not in first
    assert second["job_ids"] == []
    assert second["error"]["code"] == "not_launched"
    assert f"--job-status {job_id}" in second["error"]["message"]


class _AlwaysPendingFleet(_NoStatusFleet):
    def __call__(self, argv, timeout_s):
        if argv[-2].endswith("/status.json"):
            self.calls.append(list(argv))
            return fake_completed('{"state":"pending"}')
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("budget", [0.05, 1.0])
def test_worker_first_pending_timeout_reports_exhaustion_only_after_budget(
    tmp_path, monkeypatch, budget
):
    fleet = _AlwaysPendingFleet()
    path = _setup(tmp_path, monkeypatch, fleet, poll_timeout=0.15)
    _clocked_polls(monkeypatch, _FakeClock())
    # Deliver the worker outcome before the scheduler can classify the stall.
    monkeypatch.setattr(sim_set_runtime._ShardTracker, "scan_stall", lambda *_: None)
    out = tmp_path / "out"
    result = sim_set.run_sim_set(
        [path],
        outdir=str(out),
        capacity_wait_s=budget,
        capacity_retries=1,
        sleep=lambda _: None,
    )
    (entry,) = result["requests"]
    if budget > 0.15:
        assert entry["error"] is None and entry["status"] == "error"
        assert "capacity_retries" not in entry
        assert fleet.argvs_matching("cancel") == []
        return
    first, final = fleet.argvs_matching("launch", "--apply")
    (cancel,) = fleet.argvs_matching("cancel")
    assert cancel[2] == first[3]
    assert entry["capacity_retries"] == 1
    assert entry["exit_code"] == 4 and entry["error"]["code"] == "not_launched"
    assert result["refused_codes"] == ["not_launched"]
    assert entry["job_id"] == final[3] and entry["job_ids"] == [final[3]]
    assert entry["expected_report"] == str(out / "request" / "report.json")
    assert _shards(entry) == {first[3]: "cancelled", final[3]: "pending"}
    message = entry["error"]["message"]
    assert f"--job-status {final[3]}" in message
    # The paid launch succeeded without confirming allocation. A manual
    # cancel can terminate it, unlike the queued-only withdrawal above.
    assert "acknowledged" in message
    assert "--cancel" not in message and "--attach" not in message
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == entry["job_ids"]


def test_direct_refusal_cannot_resubmit_an_already_observed_live_job():
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_state("live", "running")
    assert tracker.capacity_retry(1, "launch_refusal") == ([], None)
    assert tracker.outstanding_jobs == ["live"]


def test_confirmed_allocation_blocks_retry_of_a_pending_sibling():
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_job("booting")
    tracker.on_launched("booting", True)
    tracker.on_job("queued")
    assert tracker.capacity_retry(1, "launch_refusal") == ([], None)
    assert tracker.outstanding_jobs == ["booting", "queued"]


@pytest.mark.parametrize("manual_resume", [False, True], ids=["automatic", "manual"])
def test_resumed_job_seen_running_again_blocks_retry(manual_resume):
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_state("reclaimed", "interrupted")
    if manual_resume:
        tracker.on_replaced_job("reclaimed")
    else:
        tracker.start_attempt(capacity_retry=False, resuming_interrupted=True)
    tracker.on_job("queued")
    assert tracker.capacity_retry(1, "launch_refusal") == (["queued"], 1)
    tracker.on_state("reclaimed", "running")
    assert tracker.capacity_retry(1, "launch_refusal") == ([], None)
    assert tracker.outstanding_jobs == ["reclaimed", "queued"]


def test_resumed_failure_does_not_veto_a_replacement_stall():
    clock = _FakeClock()
    tracker = sim_set_runtime._ShardTracker(clock.monotonic)
    tracker.on_state("old", "failed")
    tracker.on_replaced_job("old")
    tracker.on_job("queued")
    clock.sleep(11)

    stall = tracker.scan_stall(budget_s=10, grace_s=5, limit=1)
    assert stall is not None and stall.held and stall.failure is None
    assert tracker.expired_pending_job(10) == "queued"
    assert tracker.capacity_retry(1, "poll_timeout", 10) == (["queued"], 1)
    assert {row["job_id"]: row["last_state"] for row in tracker.summary(None)} == {
        "old": "failed",
        "queued": "pending",
    }


def test_instance_listed_by_a_probe_outlives_a_later_pending_state():
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_job("booting")
    tracker.on_state("booting", INSTANCE_LISTED_STATE)
    tracker.on_state("booting", "pending")
    assert tracker.capacity_retry(1, "launch_refusal") == ([], None)
    assert tracker.outstanding_jobs == ["booting"]
    assert {row["job_id"]: row["last_state"] for row in tracker.summary(None)} == {
        "booting": "pending"
    }


def test_pre_cancel_probe_keeps_the_instance_it_listed(tmp_path, monkeypatch):
    path = _setup(tmp_path, monkeypatch, _NoStatusFleet())
    tracker = sim_set_runtime._ShardTracker()
    tracker.on_job("booting")
    states = iter([INSTANCE_LISTED_STATE, "pending"])
    monkeypatch.setattr(sim_batch_cancel, "withdrawal_state", lambda *_: next(states))
    probe = sim_set_member._withdrawal_probe(path, tracker)

    assert probe("booting") == INSTANCE_LISTED_STATE
    tracker.on_state("booting", "pending")  # the harness publishes after the read
    assert probe("booting") == "pending"  # and a later inventory read omits it

    assert tracker.capacity_retry(1, "poll_timeout", 0.0) == ([], None)
    assert tracker.outstanding_jobs == ["booting"]


def test_receipt_confirms_allocation_only_for_its_own_job(tmp_path):
    path = tmp_path / "batch-receipt.json"
    assert not receipt_confirms_allocation(str(path), "a")
    path.write_text(json.dumps({"job_id": "a", "allocation_confirmed": True}))
    assert receipt_confirms_allocation(str(path), "a")
    assert not receipt_confirms_allocation(str(path), "b")
    path.write_text(json.dumps({"job_id": "a"}))
    assert not receipt_confirms_allocation(str(path), "a")


def test_attach_observer_can_track_a_job_without_a_launch_callback(tmp_path):
    receipt = tmp_path / "batch-receipt.json"
    receipt.write_text(json.dumps({"job_id": "job-1", "allocation_confirmed": True}))
    attached = []
    observer = sim_batch_observer.JobObserver("member", on_attached=attached.append)

    with sim_batch_observer.observe_batch_jobs(observer):
        sim_batch_observer.notify_attached(_config(tmp_path), "job-1", str(receipt))

    assert attached == ["job-1"]
