"""A held job closes only the slot its own ended member vacated (#11334).

``_MemberScheduler._admit_replacements`` used to call ``held_job()`` across
every abandoned member before admitting any replacement, so one job still
queued on the fleet kept every vacated slot closed. The hold is now charged
per slot: a slot whose ended member's job was withdrawn or reached a terminal
state is re-filled at the next scan while a sibling's job holds another.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_set, sim_set_member, sim_set_runtime
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_async import read_job_status
from klayout_tools.sim_batch_cancel import cancel_job_with_destination
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _fake_report,
    _FakeClock,
    _FakeRunner,
    _SbTime,
    _sim_report,
    _status,
    _write_set,
)
from test_sim_batch_fleet_status import inventory
from test_sim_set_stall_retry import _Cancel, _fleet_job_store, _Pass, _Runs

_REFUSED = "batch_no_capacity"


def _fast_scan(monkeypatch) -> None:
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)


def _probe(monkeypatch, states: dict[str, str] | None = None) -> None:
    """The fleet's answer before a pre-cancellation status read: ``pending``
    for every job but those ``states`` names."""
    states = states or {}
    monkeypatch.setattr(
        sim_set_member,
        "_withdrawal_probe",
        lambda *_: lambda job_id: states.get(job_id, "pending"),
    )


def _wait_until(predicate, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate(), "the set did not reach the expected state in time"


def _settle(scans: int = 20) -> None:
    """Let the scheduler take ``scans`` more passes at the 10 ms interval."""
    time.sleep(scans * 0.01)


class _Live:
    """One ``run`` of a healthy member that keeps its worker busy until told."""

    def __init__(self, job_id: str, release: threading.Event) -> None:
        self.job_id = job_id
        self.release = release

    def __call__(self) -> dict:
        observer = current_job_observer()
        observer.on_job(self.job_id)
        observer.on_state(self.job_id, "running")
        self.release.wait(30)
        return _fake_report(job_id=self.job_id)


class _Refused:
    """One ``run`` of a member whose launch the fleet refused for capacity:
    the job is reported and stays ``pending``; ``observers`` keeps the job's
    observer so a test can later tell the set how the job ended."""

    def __init__(self, job_id: str, observers: dict, *, allocated=None) -> None:
        self.job_id = job_id
        self.observers = observers
        self.allocated = allocated

    def __call__(self) -> dict:
        observer = current_job_observer()
        observer.on_job(self.job_id)
        self.observers[self.job_id] = observer
        if self.allocated is not None:
            # The launch was acknowledged; ``allocated`` is whether the fleet
            # confirmed an instance for the job.
            observer.on_launched(self.job_id, self.allocated)
        raise sim.SimError(
            f"{self.job_id}: capacity wait budget exhausted", code=_REFUSED
        )


def _refusals(path: str, attempts: int, observers: dict) -> list[_Refused]:
    """``attempts`` refused launches of the one-unit member ``path``."""
    return [
        _Refused(f"job-{Path(path).stem}.{n}", observers)
        for n in range(1, attempts + 1)
    ]


def _run_set(paths, scripts, *, cancel, retries=1, **set_kwargs):
    """Run the set on a thread: ``runs`` records the members' calls."""
    runs = _Runs({path: script for path, script in scripts.items() if path != "_out"})
    result: dict = {}

    def drive() -> None:
        result["report"] = sim_set.run_sim_set(
            list(paths),
            outdir=scripts["_out"],
            run=runs,
            capacity_retries=retries,
            cancel=cancel,
            sleep=lambda seconds: None,
            **set_kwargs,
        )

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    return runs, result, worker


def _shards(entry: dict) -> dict[str, str]:
    return {shard["job_id"]: shard["last_state"] for shard in entry["shards"]}


def test_a_released_slot_is_refilled_while_a_siblings_job_still_holds_its_own(
    tmp_path, monkeypatch
):
    """With ``--max-in-flight 3``: one worker stays busy, two members end on
    capacity exhaustion with their final job still queued, and nothing starts
    while both slots are held. Once the set learns one of those jobs was
    cancelled it starts one queued member -- not two -- and starts another
    only once the second job clears."""
    _fast_scan(monkeypatch)
    _probe(monkeypatch)
    paths = _write_set(tmp_path, 5)
    observers: dict = {}
    released = threading.Event()
    cancel = _Cancel()
    runs, result, worker = _run_set(
        paths,
        {
            paths[0]: [_Live("job-0", released)],
            paths[1]: _refusals(paths[1], 2, observers),
            paths[2]: _refusals(paths[2], 2, observers),
            paths[3]: [_Live("job-3", released)],  # admitted; keeps its slot
            paths[4]: [_Pass("job-4")],
            "_out": str(tmp_path / "out"),
        },
        cancel=cancel,
        max_in_flight=3,
    )
    try:
        # Two attempts each; the first job of each member was withdrawn, the
        # final one is left outstanding and holds the member's slot.
        _wait_until(lambda: len(runs.ended) >= 4)
        assert sorted(cancel.calls) == [
            (paths[1], "job-req1.1"),
            (paths[2], "job-req2.1"),
        ]
        _settle()
        assert sorted(set(runs.calls)) == sorted(paths[:3])

        # Member 1's final job is withdrawn by hand: its slot alone opens.
        observers["job-req1.2"].on_state("job-req1.2", "cancelled")
        _wait_until(lambda: paths[3] in runs.calls)
        _settle()
        assert paths[4] not in runs.calls  # job-req2.2 still holds member 2's slot
        assert len(runs.calls) == 6  # 1 live + 2x2 attempts + the one replacement

        observers["job-req2.2"].on_state("job-req2.2", "cancelled")
        _wait_until(lambda: paths[4] in runs.calls)
    finally:
        released.set()
    worker.join(10)
    assert not worker.is_alive()

    by_index = {entry["index"]: entry for entry in result["report"]["requests"]}
    assert by_index[0]["status"] == "pass"
    for index, first, last in (
        (1, "job-req1.1", "job-req1.2"),
        (2, "job-req2.1", "job-req2.2"),
    ):
        entry = by_index[index]
        assert entry["status"] == "error" and entry["error"]["code"] == _REFUSED
        assert entry["job_ids"] == [last] and entry["capacity_retries"] == 1
        # What the member's client saw as it ended; the hand withdrawal came later.
        assert _shards(entry) == {first: "cancelled", last: "pending"}
    assert by_index[3]["status"] == by_index[4]["status"] == "pass"
    assert result["report"]["status"] == "error"


@pytest.mark.parametrize("allocated", [True, False], ids=["allocated", "unconfirmed"])
def test_an_allocated_job_keeps_its_slot_and_is_never_withdrawn(
    tmp_path, monkeypatch, allocated
):
    """A job the fleet has an instance for -- confirmed, or acknowledged by a
    launch whose allocation is not yet confirmed -- is not queued, so the
    set's automatic withdrawal leaves it alone. It still holds its member's
    slot: a sibling's withdrawn job opens that sibling's slot only, and the
    allocated job's slot opens once the job itself reaches a terminal state."""
    _fast_scan(monkeypatch)
    _probe(monkeypatch, {"job-req1.1": "launched"})
    paths = _write_set(tmp_path, 5)
    observers: dict = {}
    released = threading.Event()
    cancel = _Cancel()
    runs, result, worker = _run_set(
        paths,
        {
            paths[0]: [_Live("job-0", released)],
            paths[1]: [_Refused("job-req1.1", observers, allocated=allocated)],
            paths[2]: _refusals(paths[2], 2, observers),
            paths[3]: [_Live("job-3", released)],  # admitted; keeps its slot
            paths[4]: [_Pass("job-4")],
            "_out": str(tmp_path / "out"),
        },
        cancel=cancel,
        max_in_flight=3,
    )
    try:
        _wait_until(lambda: len(runs.ended) >= 3)
        assert cancel.calls == [(paths[2], "job-req2.1")]  # never job-req1.1
        _settle()

        assert paths[3] not in runs.calls and paths[4] not in runs.calls

        observers["job-req2.2"].on_state("job-req2.2", "cancelled")
        _wait_until(lambda: paths[3] in runs.calls)
        _settle()
        assert paths[4] not in runs.calls  # job-req1.1, allocated, still holds its slot

        observers["job-req1.1"].on_state("job-req1.1", "done")
        _wait_until(lambda: paths[4] in runs.calls)
        assert cancel.calls == [(paths[2], "job-req2.1")]
    finally:
        released.set()
    worker.join(10)
    assert not worker.is_alive()

    by_index = {entry["index"]: entry for entry in result["report"]["requests"]}
    assert by_index[1]["error"]["code"] == _REFUSED
    assert by_index[1]["job_ids"] == ["job-req1.1"]
    assert "capacity_retries" not in by_index[1]  # kept, not re-submitted
    assert [by_index[i]["status"] for i in (0, 3, 4)] == ["pass"] * 3


def test_a_released_slot_opens_inside_the_grace_window_and_the_rest_wait_it_out(
    tmp_path, monkeypatch
):
    """With a launch budget the held jobs keep their grace window. Every
    otherwise-vacant slot held, the set converts nothing inside that window;
    the one scan after a held job turns terminal admits one replacement, and
    the members still queued behind the other held job wait out its window
    and end ``not_launched`` naming it only once no live member remains."""
    _fast_scan(monkeypatch)
    _probe(monkeypatch)
    now = [1000.0]

    class ClockedTracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory) -> None:
            super().__init__(lambda: now[0], inventory=inventory)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", ClockedTracker)
    monkeypatch.setattr(
        sim_set_runtime, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    paths = _write_set(tmp_path, 5)
    observers: dict = {}
    cancel = _Cancel()
    runs, result, worker = _run_set(
        paths,
        {
            paths[0]: _refusals(paths[0], 2, observers),
            paths[1]: _refusals(paths[1], 2, observers),
            paths[2]: _refusals(paths[2], 2, observers),
            paths[3]: _refusals(paths[3], 2, observers),
            "_out": str(tmp_path / "out"),
        },
        cancel=cancel,
        max_in_flight=3,
        capacity_wait_s=0.5,
    )
    try:
        _wait_until(lambda: len(runs.ended) >= 6)
        _settle()
        assert len(runs.calls) == 6  # every vacant slot held: nothing converted

        # The released slot opens at once, inside the other held jobs' windows.
        observers["job-req2.2"].on_state("job-req2.2", "cancelled")
        _wait_until(lambda: len(runs.ended) >= 8)
        _settle()
        assert paths[4] not in runs.calls  # no live member, inside job-req0.2's window
        # ``runs.ended`` counts ``run`` returning; every member must also have
        # recorded its refusal before the clock moves (#12160).
        manifest = tmp_path / "out" / sim_set.MANIFEST_FILENAME
        _wait_until(
            lambda: all(
                row["status"] == "error"
                for row in json.loads(manifest.read_text())["requests"][:4]
            )
        )
        now[0] += 1.0  # one window past every abandonment, with no live member
    finally:
        worker.join(60)

    assert not worker.is_alive()
    by_index = {entry["index"]: entry for entry in result["report"]["requests"]}
    assert by_index[3]["job_ids"] == ["job-req3.2"]
    last = by_index[4]
    assert (
        last["status"] == "error" and last["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    )
    assert "job-req0.2" in last["error"]["message"] and last["job_ids"] == []
    for index in (0, 1):
        assert by_index[index]["job_ids"] == [f"job-req{index}.2"]


class _PerThreadClock(_FakeClock):
    """Each thread has its own simulated time: one member's wait must not use up
    the launch budget of another that is still setting its launch up."""

    def __init__(self) -> None:
        self._local = threading.local()
        super().__init__()

    now = property(
        lambda self: getattr(self._local, "now", 0.0),
        lambda self, value: setattr(self._local, "now", value),
    )


class _AdmissionFleet(_FakeRunner):
    """Real batch-set workers, with two exhausted members and two live jobs."""

    def __init__(self, release):
        super().__init__()
        self.clock = _PerThreadClock()
        self.release = release
        self.jobs = {}
        self.members = {}
        self.cancelled = set()
        self.held_reads = []
        self.live = set()
        self.outputs = {"report.json": _sim_report()}

    def __call__(self, argv, timeout_s):
        if argv[1] == "launch" and "--apply" in argv:
            self.calls.append(list(argv))
            job_id = argv[3]
            member = Path(current_job_observer().label).stem
            self.members[job_id] = member
            self.jobs.setdefault(member, []).append(job_id)
            if member in ("req1", "req2"):
                self.clock.sleep(601)  # exhaust the launch budget in one attempt
                return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
            return fake_completed(f"launched 1 instance(s) for job {job_id}\n")
        if argv[1] in ("cancel", "cancel-queued"):
            self.calls.append(list(argv))
            self.cancelled.add(argv[2])
            return fake_completed(json.dumps({"job_id": argv[2], "state": "cancelled"}))
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if argv[-2].endswith("/status.json"):
            return self._read(argv, timeout_s)
        return super().__call__(argv, timeout_s)

    def _read(self, argv, timeout_s):
        job_id = argv[-2].split("/")[-2]
        member = self.members[job_id]
        if job_id in self.cancelled:
            return fake_completed('{"state":"cancelled"}')
        if member in ("req1", "req2"):
            if timeout_s <= 30:
                assert current_job_observer() is None
                self.held_reads.append((job_id, timeout_s))
                reads = sum(job == job_id for job, _ in self.held_reads)
                if member == "req1" and reads == 1:
                    # Text-mode subprocess decoding fails before JSON parsing.
                    b"\xff".decode("utf-8")
                # A missing/malformed status, timeout and even running state
                # must leave this slot charged until a terminal read succeeds.
                if reads == 3:
                    raise subprocess.TimeoutExpired(argv, timeout_s)
                responses = {
                    1: fake_completed(returncode=1, stderr="NoSuchKey"),
                    2: fake_completed("{"),
                    4: fake_completed(
                        returncode=255, stderr="Unable to locate credentials"
                    ),
                    5: fake_completed('{"state":"running"}'),
                }
                return responses.get(reads, fake_completed('{"state":"pending"}'))
            return fake_completed('{"state":"pending"}')
        if member in ("req0", "req3"):
            if member not in self.live:
                self.live.add(member)
                return fake_completed(_status("running"))
            assert self.release.wait(15)
        return fake_completed(_status("done"))


def test_fleet_cancellation_releases_only_its_ended_members_slot(tmp_path, monkeypatch):
    _fast_scan(monkeypatch)
    release = threading.Event()
    fleet = _AdmissionFleet(release)
    monkeypatch.setattr(sb, "_run_subprocess", fleet)
    monkeypatch.setattr(sb, "time", _SbTime(fleet.clock))
    paths = _write_set(tmp_path, 5)
    _fleet_job_store(tmp_path)
    for path in paths:
        request = json.loads(Path(path).read_text())
        request["batch"].update(poll_interval_s=0.01, poll_timeout_s=60)
        Path(path).write_text(json.dumps(request))
    out = tmp_path / "out"
    result = {}

    def drive():
        result["report"] = sim_set.run_sim_set(
            paths,
            outdir=str(out),
            max_in_flight=3,
            capacity_wait_s=600,
            capacity_retries=1,
            sleep=lambda _: None,
        )

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    try:

        def ended():
            manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
            return all(manifest["requests"][i]["status"] == "error" for i in (1, 2))

        _wait_until(lambda: "req0" in fleet.live and ended(), 10)
        first, second = (fleet.jobs[member][-1] for member in ("req1", "req2"))
        _wait_until(
            lambda: all(
                sum(job == target for job, _ in fleet.held_reads) >= 5
                for target in (first, second)
            )
        )
        assert all(timeout <= 30 for _, timeout in fleet.held_reads)
        assert set(fleet.jobs) == {"req0", "req1", "req2"}
        assert len(fleet.jobs["req1"]) == len(fleet.jobs["req2"]) == 2
        assert fleet.cancelled == {fleet.jobs["req1"][0], fleet.jobs["req2"][0]}

        # Cancel through the fleet, exactly as an operator would. Neither
        # ended member's observer is called by the test.
        request = sim.load_request(paths[1])
        assert read_job_status(request, first)["state"] == "pending"
        assert cancel_job_with_destination(request, first)[0]["state"] == "cancelled"
        assert read_job_status(request, first)["state"] == "cancelled"
        _wait_until(lambda: "req3" in fleet.live)
        _settle()
        assert "req4" not in fleet.jobs and worker.is_alive()
        request = sim.load_request(paths[2])
        assert read_job_status(request, second)["state"] == "pending"
        assert cancel_job_with_destination(request, second)[0]["state"] == "cancelled"
        _wait_until(lambda: "req4" in fleet.jobs)
    finally:
        release.set()
        worker.join(20)
    assert not worker.is_alive()
    assert len(fleet.jobs["req3"]) == len(fleet.jobs["req4"]) == 1
    entries = result["report"]["requests"]
    for i in (0, 3, 4):
        assert entries[i]["error"] is None and entries[i]["report"] is not None
        assert _shards(entries[i]) == {fleet.jobs[f"req{i}"][0]: "done"}
    assert [entries[i]["error"]["code"] for i in (1, 2)] == [_REFUSED, _REFUSED]
    assert [entries[i]["job_ids"] for i in (1, 2)] == [[first], [second]]
