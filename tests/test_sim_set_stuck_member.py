"""``--batch-set`` with a member stuck pending / an interrupt (issue #5324)."""

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from klayout_tools import sim_set, sim_set_runtime
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import _fake_report, _write_set


def _fast_poll(monkeypatch):
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)


def _stuck_run(release: threading.Event, stuck_name: str = "req2"):
    def fake_run(path, **kwargs):
        observer = current_job_observer()
        if stuck_name in path:
            observer.on_job("job-stuck")
            observer.on_state("job-stuck", "pending")
            release.wait(30)
        return _fake_report()

    return fake_run


def test_stuck_member_becomes_not_launched_entry(tmp_path, monkeypatch):
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 4)
    release = threading.Event()
    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=_stuck_run(release),
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    entries = report["requests"]
    assert [e["status"] for e in entries].count("pass") == 3
    stuck = entries[2]
    assert stuck["status"] == "error"
    assert stuck["exit_code"] == 4
    assert stuck["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "job-stuck" in stuck["error"]["message"]
    assert "cancel or attach" not in stuck["error"]["message"]
    assert "klt sim --job-status job-stuck" in stuck["error"]["message"]
    assert "klt sim --cancel job-stuck" in stuck["error"]["message"]
    assert "--attach" not in stuck["error"]["message"]
    assert stuck["job_ids"] == ["job-stuck"]
    assert report["status"] == "error"
    manifest = json.loads((tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][2]["job_ids"] == ["job-stuck"]
    assert manifest["requests"][2]["error_code"] == sim_set.NOT_LAUNCHED_CODE


def test_refused_member_locates_a_later_report_with_colliding_stems(
    tmp_path, monkeypatch
):
    _fast_poll(monkeypatch)
    path = _write_set(tmp_path, 1)[0]
    out = tmp_path / "out"
    late = out / "req0-1" / sim_set.REPORT_FILENAME
    late.parent.mkdir(parents=True)
    late.write_text(json.dumps(_fake_report(job_id="job-stale")))
    release = threading.Event()
    finished = threading.Event()

    def run(path, *, artifacts_dir, **kwargs):
        if Path(artifacts_dir) == late.parent:
            observer = current_job_observer()
            observer.on_job("job-late")
            observer.on_state("job-late", "pending")
            release.wait(10)
            return _fake_report(job_id="job-late")
        return _fake_report(job_id="job-first")

    original = sim_set._run_one

    def observe_completion(index, *args, **kwargs):
        entry = original(index, *args, **kwargs)
        if index == 1:
            finished.set()
        return entry

    monkeypatch.setattr(sim_set, "_run_one", observe_completion)
    try:
        envelope = sim_set.run_sim_set(
            [path, path], outdir=str(out), capacity_wait_s=0.05, run=run
        )
        first, refused = envelope["requests"]
        assert first["status"] == "pass" and "expected_report" not in first
        assert refused["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        assert refused["job_ids"] == ["job-late"] and refused["report"] is None
        candidate = Path(refused["expected_report"])
        assert candidate == late
        assert json.loads(candidate.read_text())["environment"]["remote"]["job_id"] == (
            "job-stale"
        )
    finally:
        release.set()
        assert finished.wait(10)
    assert (
        json.loads(candidate.read_text())["environment"]["remote"]["job_id"]
        in (refused["job_ids"])
    )
    assert refused["report"] is None


def test_never_launching_job_ends_unstarted_members_as_not_launched(
    tmp_path, monkeypatch
):
    """Issue #5849: with ``max_in_flight=1`` the unstarted members must not be
    submitted while an abandoned member's job still holds fleet capacity. A
    job that never leaves ``pending`` ends them as ``not_launched`` entries
    (naming the held job) instead of piling more submissions onto the fleet."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 3)
    release = threading.Event()
    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=1,
            run=_stuck_run(release, "req0"),
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    entries = report["requests"]
    assert [e["status"] for e in entries] == ["error", "error", "error"]
    assert entries[0]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    for entry in entries[1:]:
        assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        assert "job-stuck" in entry["error"]["message"]
        assert "cancel or attach" not in entry["error"]["message"]
        assert "klt sim --job-status job-stuck" in entry["error"]["message"]
        assert "klt sim --cancel job-stuck" in entry["error"]["message"]
        assert "--attach" not in entry["error"]["message"]
        assert entry["job_ids"] == []
        assert "expected_report" not in entry
    assert report["status"] == "error"
    manifest = json.loads((tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text())
    for i in (1, 2):
        assert manifest["requests"][i]["error_code"] == sim_set.NOT_LAUNCHED_CODE
        assert manifest["requests"][i]["job_ids"] == []


def _manifest_entry(tmp_path, index: int) -> dict:
    manifest = json.loads((tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text())
    return manifest["requests"][index]


def test_replacement_waits_for_held_pending_job_then_admits(tmp_path, monkeypatch):
    """Issue #5849: the admission gate. While an abandoned member's job is
    last seen ``pending``, no replacement is admitted; once it leaves
    ``pending``, the set resumes and runs the rest.

    The set reads a clock only this test advances, so the grace window that
    would end the unstarted members as ``not_launched`` cannot elapse
    underneath the assertions on a slow runner (#10888)."""
    _fast_poll(monkeypatch)
    budget_s = 0.2
    now = 0.0

    def clock() -> float:
        return now

    class ClockedTracker(sim_set_runtime._ShardTracker):
        def __init__(self, *, inventory) -> None:
            super().__init__(clock, inventory=inventory)

    monkeypatch.setattr(sim_set_runtime, "_ShardTracker", ClockedTracker)
    monkeypatch.setattr(sim_set_runtime, "time", SimpleNamespace(monotonic=clock))
    paths = _write_set(tmp_path, 3)
    held = threading.Event()
    proceed = threading.Event()
    collect = threading.Event()
    admitted: list[str] = []

    def fake_run(path, **kwargs):
        admitted.append(os.path.basename(path))
        observer = current_job_observer()
        if "req0" in path:
            result["held_worker"] = threading.current_thread()
            observer.on_job("job-held")
            observer.on_state("job-held", "pending")
            held.set()
            proceed.wait(30)
            observer.on_state("job-held", "running")
            # Admission must not wait for this worker to collect its report.
            assert collect.wait(30)
            return _fake_report(job_id="job-held")
        return _fake_report()

    result: dict = {}

    def drive() -> None:
        result["report"] = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=1,
            run=fake_run,
            capacity_wait_s=budget_s,
        )

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    try:
        assert held.wait(5)
        now = 2 * budget_s
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (
                _manifest_entry(tmp_path, 0).get("error_code")
                == sim_set.NOT_LAUNCHED_CODE
            ):
                break
            time.sleep(0.01)
        assert _manifest_entry(tmp_path, 0)["error_code"] == sim_set.NOT_LAUNCHED_CODE
        time.sleep(0.08)  # several scheduler scans with the gate closed
        assert admitted == ["req0.json"]
        assert _manifest_entry(tmp_path, 1)["status"] == "pending"
    finally:
        proceed.set()
        worker.join(10)
        collect.set()
    assert not worker.is_alive()
    result["held_worker"].join(10)
    assert not result["held_worker"].is_alive()
    assert result["report"]["requests"][0]["shards"][0]["last_state"] == "running"
    assert [e["status"] for e in result["report"]["requests"]] == [
        "error",
        "pass",
        "pass",
    ]
    assert admitted == ["req0.json", "req1.json", "req2.json"]


def test_interrupt_while_gate_held_still_terminates(tmp_path, monkeypatch):
    """Issue #5849 edge: an interrupt landing while another member is held
    pending still gives every member an entry and returns (no hang). A member
    admitted through the normal pipeline before the gate closed keeps its
    result; only replacement admissions wait."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 3)
    held = threading.Event()
    release = threading.Event()

    def fake_run(path, **kwargs):
        observer = current_job_observer()
        if "req0" in path:
            observer.on_job("job-held")
            observer.on_state("job-held", "pending")
            held.set()
            release.wait(30)
            return _fake_report()
        if "req1" in path:
            raise KeyboardInterrupt
        return _fake_report()

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=2,
            run=fake_run,
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    assert len(report["requests"]) == 3
    by_index = {e["index"]: e for e in report["requests"]}
    assert by_index[0]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert by_index[1]["error"]["code"] == sim_set.SET_INTERRUPTED_CODE
    assert by_index[2]["status"] == "pass"
    assert report["status"] == "error"


def test_held_job_spares_pending_members_while_a_worker_is_live(tmp_path, monkeypatch):
    """Issue #6278: with ``max_in_flight=2``, one member's job held ``pending``
    past the window must not convert the unstarted members to ``not_launched``
    while the other worker is still live -- that worker keeps draining them
    (each outlasting the window) instead of being cut."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 5)
    release = threading.Event()

    def fake_run(path, **kwargs):
        observer = current_job_observer()
        if "req0" in path:
            observer.on_job("job-held")
            observer.on_state("job-held", "pending")
            release.wait(30)
        else:
            time.sleep(0.25)  # outlast the abandonment + grace window
        return _fake_report()

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=2,
            run=fake_run,
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    by_index = {e["index"]: e for e in report["requests"]}
    assert by_index[0]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert by_index[0]["job_ids"] == ["job-held"]
    for i in (1, 2, 3, 4):
        assert by_index[i]["status"] == "pass", by_index[i]
    assert report["status"] == "error"  # member 0 still errored


def test_held_job_with_one_healthy_drainer_still_terminates(tmp_path, monkeypatch):
    """Issue #6278 starvation shape: the held job never leaves ``pending`` and
    one long-running healthy member outlasts the window. The set must still
    terminate with an entry per member: the healthy member and whatever it
    drained pass; nothing hangs behind the never-freeing job."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 5)
    release = threading.Event()

    def fake_run(path, **kwargs):
        observer = current_job_observer()
        if "req0" in path:
            observer.on_job("job-held")
            observer.on_state("job-held", "pending")
            release.wait(30)
        elif "req1" in path:
            time.sleep(0.25)  # the long-running healthy member
        return _fake_report()

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=2,
            run=fake_run,
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    by_index = {e["index"]: e for e in report["requests"]}
    assert len(by_index) == 5
    assert by_index[0]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    for i in (1, 2, 3, 4):
        assert by_index[i]["status"] == "pass", by_index[i]


def test_all_started_members_stall_pending_tail_still_terminates(tmp_path, monkeypatch):
    """Issue #6278 edge: with every started member stalled ``pending``
    simultaneously there is no live worker to drain ``pending``, so the
    termination arm still fires and the unstarted tail ends as ``not_launched``
    naming a held job."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 5)
    release = threading.Event()

    def fake_run(path, **kwargs):
        observer = current_job_observer()
        name = "job-" + os.path.basename(path).removesuffix(".json")
        observer.on_job(name)
        observer.on_state(name, "pending")
        release.wait(30)
        return _fake_report()

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            max_in_flight=2,
            run=fake_run,
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    by_index = {e["index"]: e for e in report["requests"]}
    assert len(by_index) == 5
    for i in (0, 1):
        assert by_index[i]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        assert by_index[i]["job_ids"] == [f"job-req{i}"]
    for i in (2, 3, 4):
        assert by_index[i]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
        assert by_index[i]["job_ids"] == []


def test_single_member_set_stuck(tmp_path, monkeypatch):
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 1)
    release = threading.Event()
    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=_stuck_run(release, "req0"),
            capacity_wait_s=0.05,
        )
    finally:
        release.set()
    assert report["requests"][0]["error"]["code"] == sim_set.NOT_LAUNCHED_CODE


def test_retries_off_neither_cancels_nor_resubmits_a_stuck_member(
    tmp_path, monkeypatch
):
    """Issue #9993: the default (no ``--capacity-retries``) is unchanged -- one
    run, the ``not_launched`` entry, and nothing withdraws the queued job."""
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 1)
    release = threading.Event()
    cancelled: list[str] = []

    def cancel(path, job_id):
        cancelled.append(job_id)

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=_stuck_run(release, "req0"),
            capacity_wait_s=0.05,
            cancel=cancel,
        )
    finally:
        release.set()
    (entry,) = report["requests"]
    assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "capacity_retries" not in entry
    assert cancelled == []


def test_keyboard_interrupt_mid_set_emits_partial_envelope(tmp_path, monkeypatch):
    _fast_poll(monkeypatch)
    paths = _write_set(tmp_path, 3)
    release = threading.Event()

    def fake_run(path, **kwargs):
        if "req1" in path:
            current_job_observer().on_job("job-1")
            raise KeyboardInterrupt
        if "req2" in path:
            release.wait(30)
        return _fake_report()

    try:
        report = sim_set.run_sim_set(
            paths, outdir=str(tmp_path / "out"), run=fake_run, max_in_flight=3
        )
    finally:
        release.set()
    by_index = {e["index"]: e for e in report["requests"]}
    assert by_index[1]["error"]["code"] == sim_set.SET_INTERRUPTED_CODE
    assert by_index[1]["job_ids"] == ["job-1"]
    assert report["status"] == "error"
    assert (tmp_path / "out" / sim_set.MANIFEST_FILENAME).is_file()


def test_no_budget_means_no_bound(tmp_path):
    paths = _write_set(tmp_path, 2)
    report = sim_set.run_sim_set(
        paths, outdir=str(tmp_path / "out"), run=lambda p, **k: _fake_report()
    )
    assert report["status"] == "pass"


def test_cli_batch_set_writes_report_out(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import main
    from test_sim_batch_set_forwarding import _patch_set_run

    _patch_set_run(monkeypatch, lambda path, **kw: _fake_report())
    paths = _write_set(tmp_path, 2)
    out = tmp_path / "agg.json"
    code = main(
        ["sim", "--batch-set", *paths, "--report-out", str(out), "--format", "json"]
    )
    assert code == 0
    assert json.loads(out.read_text())["request_count"] == 2
    assert json.loads(capsys.readouterr().out)["request_count"] == 2


def test_manifest_ignores_writes_after_member_finalized(tmp_path):
    """An abandoned worker must not clobber the member's final error entry."""
    from klayout_tools.sim_set import _Manifest

    manifest = _Manifest(str(tmp_path / "m.json"), ["a.json"], [str(tmp_path)])
    manifest.finalize(0, status="error", error_code="not_launched")
    manifest.update(0, status="done")
    manifest.append_job(0, "job-late")
    assert manifest._entries[0]["status"] == "error"
    assert manifest._entries[0]["error_code"] == "not_launched"
    assert manifest.job_ids(0) == []
