"""Batch-set stall retries (#9993), from scheduler-to-worker handoff through
the real run_sim and cancel paths against a fake fleet."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_set, sim_set_member, sim_set_runtime
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_observer import current_job_observer
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    FAKE_BUCKET,
    _batch_request,
    _fake_report,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    _write_set,
)

SET_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "sim-set-report.schema.json"
)
#: A launch budget short enough that several scheduler polls fit in a run.
BUDGET_S = 0.05


def _fast_scan(monkeypatch) -> threading.Event:
    """A 10 ms scheduler poll, and an event set the moment the set's scan
    first holds a member for its stall retry."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    held = threading.Event()
    original = sim_set_runtime._ShardTracker.scan_stall

    def spy(tracker, *args):
        result = original(tracker, *args)
        if result is not None and result.held:
            held.set()
        return result

    monkeypatch.setattr(sim_set_runtime._ShardTracker, "scan_stall", spy)
    return held


class _Stall:
    """One ``run`` of a member whose job is accepted but never launches: the
    job is reported and stays ``pending``, and the run raises ``code`` once
    ``until`` is set -- the launch's own wait budget running out."""

    def __init__(
        self, job_id: str, until: threading.Event, code: str = "batch_no_capacity"
    ) -> None:
        self.job_id = job_id
        self.until = until
        self.code = code

    def __call__(self) -> dict[str, Any]:
        observer = current_job_observer()
        observer.on_job(self.job_id)
        observer.on_state(self.job_id, "pending")
        self.until.wait(30)
        raise sim.SimError(
            f"{self.job_id}: capacity wait budget exhausted", code=self.code
        )


class _Pass:
    """One ``run`` of a member whose job launches and finishes."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id

    def __call__(self) -> dict[str, Any]:
        observer = current_job_observer()
        observer.on_job(self.job_id)
        observer.on_state(self.job_id, "done")
        return _fake_report(job_id=self.job_id)


class _Runs:
    """A fake ``run``: each request answers from its own list of outcomes in
    order, repeating the last one. ``calls`` is every call in order and
    ``ended`` every run that returned or raised, so a test can wait for a
    worker the set has already stopped waiting for."""

    def __init__(self, scripts: dict[str, list[Any]]) -> None:
        self.scripts = scripts
        self.calls: list[str] = []
        self.ended: list[str] = []

    def __call__(self, path: str, **kwargs) -> dict[str, Any]:
        self.calls.append(path)
        outcomes = self.scripts[path]
        nth = self.calls.count(path)
        try:
            return outcomes[min(nth, len(outcomes)) - 1]()
        finally:
            self.ended.append(path)

    def wait_until_ended(self, count: int) -> None:
        deadline = time.monotonic() + 5
        while len(self.ended) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(self.ended) >= count


class _Cancel:
    """A fake ``cancel(path, job_id)``, recording each call and, when
    ``refusing``, answering like a fleet that would not cancel a queued job."""

    def __init__(self, refusing: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.refusing = refusing

    def __call__(self, path: str, job_id: str) -> None:
        self.calls.append((path, job_id))
        if self.refusing:
            raise sim.SimError(
                "job is queued: nothing to cancel",
                code="batch_cancel_nothing_to_cancel",
            )


def _shards(entry: dict[str, Any]) -> dict[str, str]:
    return {shard["job_id"]: shard["last_state"] for shard in entry["shards"]}


def _fleet_job_store(tmp_path: Path) -> None:
    """The job store beside the fake provision script, as ``klt sim --cancel``
    verifies it before touching the fleet."""
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )


def test_a_stalled_member_is_cancelled_and_resubmitted_until_it_passes(
    tmp_path, monkeypatch, capsys
):
    held = _fast_scan(monkeypatch)
    paths = _write_set(tmp_path, 2)
    runs = _Runs(
        {
            paths[0]: [_Stall("job-stuck", held), _Pass("job-fresh")],
            paths[1]: [_Pass("job-other")],
        }
    )
    cancel = _Cancel()
    sleeps: list[float] = []

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        run=runs,
        capacity_wait_s=BUDGET_S,
        capacity_retries=1,
        cancel=cancel,
        sleep=sleeps.append,
    )

    first, other = report["requests"]
    assert report["status"] == "pass" and report["submitted"] == 2
    assert first["status"] == "pass" and first["capacity_retries"] == 1
    assert first["job_ids"] == ["job-fresh"]
    assert _shards(first) == {"job-stuck": "cancelled", "job-fresh": "done"}
    assert cancel.calls == [(paths[0], "job-stuck")]
    assert sleeps == [sim_set.CAPACITY_RETRY_BACKOFF_S]
    assert runs.calls.count(paths[0]) == 2 and runs.calls.count(paths[1]) == 1
    assert (
        f"klt sim: {paths[0]}: batch job job-stuck did not launch within "
        f"{BUDGET_S:g}s (still pending); cancelled job-stuck and re-submitting "
        "the member (retry 1 of 1) in 5s"
    ) in capsys.readouterr().err
    manifest = json.loads((tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text())
    member = manifest["requests"][0]
    assert (member["status"], member["attempts"], member["job_ids"]) == (
        "pass",
        2,
        ["job-fresh"],
    )
    assert "capacity_retries" not in other
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


def test_exhausted_retries_end_the_member_not_launched_naming_the_cancel(
    tmp_path, monkeypatch
):
    """The re-submit stalls for good: the scan ends the member as before, its
    entry counts the one re-submit spent, and the worker that entry left
    behind -- its run then raising a capacity code -- never submits again."""
    held = _fast_scan(monkeypatch)
    paths = _write_set(tmp_path, 1)
    release = threading.Event()
    runs = _Runs(
        {paths[0]: [_Stall("job-stuck-1", held), _Stall("job-stuck-2", release)]}
    )
    cancel = _Cancel()

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=runs,
            capacity_wait_s=BUDGET_S,
            capacity_retries=1,
            cancel=cancel,
            sleep=lambda seconds: None,
        )
    finally:
        release.set()
    runs.wait_until_ended(2)

    (entry,) = report["requests"]
    assert report["status"] == "error"
    assert report["refused_codes"] == [sim_set.NOT_LAUNCHED_CODE]
    assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert entry["exit_code"] == 4
    message = entry["error"]["message"]
    assert "batch job job-stuck-2 was accepted but did not launch" in message
    assert "klt sim --job-status job-stuck-2" in message
    assert "klt sim --cancel job-stuck-2" in message
    assert "--attach" not in message
    assert entry["capacity_retries"] == 1
    assert entry["job_ids"] == ["job-stuck-1", "job-stuck-2"]
    assert _shards(entry) == {"job-stuck-1": "cancelled", "job-stuck-2": "pending"}
    assert entry["expected_report"] == str(
        tmp_path / "out" / "req0" / sim_set.REPORT_FILENAME
    )
    assert runs.calls == [paths[0], paths[0]]  # the closed member was not re-submitted
    assert cancel.calls == [(paths[0], "job-stuck-1")]
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))


def test_a_run_that_never_returns_gives_up_the_retry_after_the_grace(
    tmp_path, monkeypatch
):
    """A worker whose run outlives the grace never gets its re-submit: the
    member ends ``not_launched`` as before, with no pass spent and no cancel."""
    held = _fast_scan(monkeypatch)
    monkeypatch.setattr(sim_set_runtime, "STALL_RETRY_GRACE_S", BUDGET_S)
    paths = _write_set(tmp_path, 1)
    release = threading.Event()
    runs = _Runs({paths[0]: [_Stall("job-stuck", release)]})
    cancel = _Cancel()
    sleeps: list[float] = []

    try:
        report = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=runs,
            capacity_wait_s=BUDGET_S,
            capacity_retries=2,
            cancel=cancel,
            sleep=sleeps.append,
        )
    finally:
        release.set()
    runs.wait_until_ended(1)

    (entry,) = report["requests"]
    assert held.is_set()  # the scan did ask for the retry first
    assert entry["error"]["code"] == sim_set.NOT_LAUNCHED_CODE
    assert "capacity_retries" not in entry
    assert runs.calls == [paths[0]] and cancel.calls == [] and sleeps == []


def test_a_capacity_code_from_the_run_withdraws_the_queued_job_too(tmp_path, capsys):
    """Without a wait budget the scan sees nothing; the run's own
    ``batch_concurrency_cap`` re-submits the member the same way, cancelling
    the job the refused launch left queued."""
    paths = _write_set(tmp_path, 1)
    refused = threading.Event()
    refused.set()
    runs = _Runs(
        {
            paths[0]: [
                _Stall("job-queued", refused, code="batch_concurrency_cap"),
                _Pass("job-fresh"),
            ]
        }
    )
    cancel = _Cancel()

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        run=runs,
        capacity_retries=2,
        cancel=cancel,
        sleep=lambda seconds: None,
    )

    (entry,) = report["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == 1
    assert cancel.calls == [(paths[0], "job-queued")]
    assert _shards(entry) == {"job-queued": "cancelled", "job-fresh": "done"}
    assert (
        f"klt sim: {paths[0]}: launch refused (batch_concurrency_cap); cancelled "
        "job-queued and re-submitting the member (retry 1 of 2) in 5s"
    ) in capsys.readouterr().err


def test_a_refused_cancel_keeps_the_old_job_for_recovery(tmp_path, monkeypatch, capsys):
    held = _fast_scan(monkeypatch)
    paths = _write_set(tmp_path, 1)
    runs = _Runs({paths[0]: [_Stall("job-stuck", held), _Pass("job-fresh")]})
    sleeps = []
    cancel = _Cancel(refusing=True)

    report = sim_set.run_sim_set(
        paths,
        outdir=str(tmp_path / "out"),
        run=runs,
        max_in_flight=1,
        capacity_wait_s=BUDGET_S,
        capacity_retries=1,
        cancel=cancel,
        sleep=sleeps.append,
    )

    (entry,) = report["requests"]
    assert runs.calls == paths and sleeps == []
    assert cancel.calls == [(paths[0], "job-stuck")]
    assert entry["error"]["code"] == "batch_cancel_nothing_to_cancel"
    assert entry["job_ids"] == ["job-stuck"] and entry["job_id"] == "job-stuck"
    assert _shards(entry) == {"job-stuck": "pending"}
    assert "capacity_retries" not in entry
    assert "klt sim --job-status job-stuck" in entry["error"]["message"]
    assert "re-submitting" not in capsys.readouterr().err
    manifest = json.loads((tmp_path / "out" / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == entry["job_ids"]


def test_cli_text_output_names_the_retries(tmp_path, monkeypatch, capsys):
    from klayout_tools.cli import main

    held = _fast_scan(monkeypatch)
    paths = _write_set(tmp_path, 1)
    runs = _Runs({paths[0]: [_Stall("job-stuck", held), _Pass("klt-sim-x")]})
    cancel = _Cancel()
    monkeypatch.setattr(
        sim_set.run_sim_set,
        "__kwdefaults__",
        {
            **sim_set.run_sim_set.__kwdefaults__,
            "run": runs,
            "sleep": lambda seconds: None,
            "cancel": cancel,
        },
    )

    options = ["--wait-for-capacity", "1", "--capacity-retries", "1"]
    code = main(["sim", "--batch-set", *paths, *options])

    assert code == 0
    assert f"{paths[0]}  [pass]  job=klt-sim-x  capacity_retries=1" in (
        capsys.readouterr().out
    )
    assert cancel.calls == [(paths[0], "job-stuck")]


def test_the_default_cancel_is_the_fleet_cancel_verb_with_the_members_request(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    _fleet_job_store(tmp_path)

    sim_set_member.cancel_stalled_job(str(path), "klt-sim-queued")

    assert runner.argvs_matching("cancel") == [
        [
            str(tmp_path / "batch-fleet-provision.sh"),
            "cancel",
            "klt-sim-queued",
            "--apply",
            "--profile",
            sb.DEFAULT_BATCH_PROFILE,
            "--region",
            "us-east-1",
        ]
    ]

    runner.queue(
        "cancel", fake_completed(stderr="WARNING: could not terminate i-123abc")
    )
    with pytest.raises(sim.SimError, match="could not terminate i-123abc"):
        sim_set_member.cancel_stalled_job(str(path), "klt-sim-queued")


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

    def __call__(self, argv, timeout_s):
        if self.refusing and "launch" in argv and "--apply" in argv:
            self.calls.append(list(argv))
            time.sleep(0.6)
            self.refusing = False
            return fake_completed(returncode=75, stderr=_CAPACITY_REFUSAL)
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
    request["batch"].update(poll_timeout_s=0.5, poll_interval_s=0.02)
    path = _write_request(tmp_path, request)
    _fleet_job_store(tmp_path)

    envelope = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0.2,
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
    assert withdrawal[1:4] == ["cancel", stuck, "--apply"]
    assert len(runner.argvs_matching("launch", "--apply")) == 2
    assert (
        f"klt sim: {path}: batch job {stuck} did not launch within 0.2s (still "
        f"pending); cancelled {stuck} and re-submitting the member (retry 1 of 1) "
        "in 5s"
    ) in capsys.readouterr().err


def test_the_schema_types_capacity_retries_as_a_positive_integer():
    schema = json.loads(SET_SCHEMA_PATH.read_text())
    entry = schema["properties"]["requests"]["items"]["properties"]["capacity_retries"]
    assert entry["type"] == "integer" and entry["minimum"] == 1
    assert (
        "capacity_retries" not in schema["properties"]["requests"]["items"]["required"]
    )
