"""A job its client stopped waiting for is named on stderr (#11334).

A launch the fleet refuses for capacity leaves the staged job queued on the
fleet. Before this the terminal diagnostic never said so: a lone job's
``--wait-for-capacity`` run exited with the ``batch_no_capacity`` envelope
that omits the job id, and a set member's final staged id was only in its
entry. ``launch_single_job`` now names the job for a lone launch, and
``run_with_capacity_retries`` names it when a set member ends -- while its
siblings are still running.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import (
    sim,
    sim_batch_staged,
    sim_set,
    sim_set_member,
)
from klayout_tools import (
    sim_batch as sb,
)
from klayout_tools.cli import main
from klayout_tools.sim_batch_capacity_watch import refusal_reason
from klayout_tools.sim_batch_observer import current_job_observer
from klayout_tools.sim_batch_staged import (
    left_on_fleet,
    staged_advice,
    staged_job_message,
    staged_jobs_message,
)
from klayout_tools.sim_set_tracker import _ShardTracker
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _SbTime,
    _write_body,
    _write_request,
    _write_set,
)
from test_sim_batch_fleet_status import inventory
from test_sim_set_stall_retry import _Cancel, _fleet_job_store, _Runs, _shards
from test_sim_set_unsupported_withdrawal import UNKNOWN_VERB

_CODE = "batch_no_capacity"
_STILL_QUEUED = (
    "left submitted, not launched and not withdrawn by this client -- as far as it "
    "observed the job remains queued (pending) and may still hold a launch reservation"
)


class _RefusingFleet(_FakeRunner):
    """Refuses every ``launch --apply`` for capacity; every job it staged has
    no ``status.json`` and no instance, so it reads queued. ``verb`` is
    whether the provisioner knows ``cancel-queued``."""

    def __init__(self, *, verb: bool = True, refusal: str = _CAPACITY_REFUSAL) -> None:
        super().__init__()
        self.verb = verb
        self.refusal = refusal

    def __call__(self, argv, timeout_s):
        if argv[1:2] == ["cancel-queued"] and not self.verb:
            self.calls.append(list(argv))
            return fake_completed(returncode=2, stderr=UNKNOWN_VERB)
        if argv[1] == "launch" and "--apply" in argv:
            self.calls.append(list(argv))
            return fake_completed(returncode=75, stderr=self.refusal)
        if argv[-2].endswith("/status.json"):
            self.calls.append(list(argv))
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if argv[1:3] == ["status", "--json"]:
            self.calls.append(list(argv))
            return fake_completed(json.dumps(inventory()))
        return super().__call__(argv, timeout_s)


def _install(monkeypatch, fleet: _FakeRunner) -> _FakeRunner:
    """``sim_batch``'s transport and clock on the fake."""
    clock = _FakeClock()
    monkeypatch.setattr(sb, "_run_subprocess", fleet)
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    return fleet


def _notices(err: str, path: str | None = None) -> list[str]:
    """The terminal staged-job lines of a stderr capture, in order."""
    prefix = f"klt sim: notice: {path}: " if path else "klt sim: batch job "
    return [
        line
        for line in err.splitlines()
        if line.startswith(prefix) and _STILL_QUEUED in line
    ]


# --------------------------------------------------------------------------- #
# A lone job: klt sim <request> --backend batch --wait-for-capacity N
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("refusal", "code", "limit"),
    [
        (_CAPACITY_REFUSAL, "batch_no_capacity", "spot_pools"),
        (_CAP_REFUSAL, "batch_concurrency_cap", "instance_cap"),
    ],
    ids=["batch_no_capacity", "batch_concurrency_cap"],
)
def test_a_lone_job_whose_wait_ran_out_is_named_as_left_queued(
    tmp_path, monkeypatch, capsys, refusal, code, limit
):
    """Exit 1 and the envelope are as before; the one job the run staged is
    named on stderr before the envelope, with its disposition and how to read
    and clear it. Following the advice reads the job ``pending``; nothing was
    withdrawn."""
    fleet = _install(monkeypatch, _RefusingFleet(refusal=refusal))
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    out = str(tmp_path / "out")

    assert (
        main(
            [
                "sim",
                str(path),
                "--backend",
                "batch",
                "--wait-for-capacity",
                "600",
                "--format",
                "json",
                "-o",
                out,
            ]
        )
        == 1
    )

    captured = capsys.readouterr()
    assert captured.out == ""
    err = captured.err
    envelope = json.loads(err[err.index("{") :])
    assert envelope["error"]["code"] == code and envelope["error"]["limit"] == limit
    (submitted,) = [line for line in err.splitlines() if line.endswith(": submitted")]
    job_id = submitted.split("batch job ", 1)[1].split(":", 1)[0]
    assert job_id not in json.dumps(envelope)  # as before: only the notice carries it
    (notice,) = [
        line for line in err.splitlines() if f"batch job {job_id} left" in line
    ]
    assert notice == (
        f"klt sim: batch job {job_id}: launch refused [{code}] -- capacity wait "
        f"budget of 600s exhausted; batch job {job_id} {_STILL_QUEUED}; "
        f"check it with klt sim --job-status {job_id}; "
        f"cancel it with klt sim --cancel {job_id}"
    )
    assert err.index(notice) < err.index('"schema_version"')
    launches = fleet.argvs_matching("launch", "--apply")
    assert len(launches) > 1 and {argv[3] for argv in launches} == {job_id}
    (upload,) = [
        a for a in fleet.calls if any(arg.endswith(f"/{job_id}/job.json") for arg in a)
    ]
    assert "cp" in upload  # one descriptor uploaded, retried under the same id
    assert fleet.argvs_matching("cancel") == []

    # Following the advice (the request supplies the fleet it staged the job on).
    assert main(["sim", str(path), "--job-status", job_id, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "pending"


def test_a_lone_job_that_launched_after_waiting_prints_no_notice(tmp_path, capsys):
    """The notice is terminal: a refusal the launch waited out and then
    overcame leaves nothing to name."""
    fleet = _FakeRunner()
    clock = _FakeClock()
    for stderr in (_CAPACITY_REFUSAL, _CAP_REFUSAL):
        fleet.queue("launch", fake_completed(returncode=1, stderr=stderr))
    sb.launch_single_job(
        _config(tmp_path, capacity_wait_s=600.0),
        "job-1",
        runner=fleet,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )
    assert len(fleet.argvs_matching("launch")) == 3
    assert "left submitted" not in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# The text
# --------------------------------------------------------------------------- #


def test_the_text_qualifies_the_disposition_and_names_how_to_inspect():
    assert staged_job_message(
        "klt-sim-1", _CODE, refusal_reason(sb.BatchError("full", code=_CODE), 0)
    ) == (
        "klt sim: batch job klt-sim-1: launch refused [batch_no_capacity] -- no "
        f"capacity wait budget (one attempt); batch job klt-sim-1 {_STILL_QUEUED}; "
        "check it with klt sim --job-status klt-sim-1; "
        "cancel it with klt sim --cancel klt-sim-1"
    )
    several = (
        "check each with klt sim r.json --job-status <job id>; "
        "cancel each with klt sim r.json --cancel <job id>"
    )
    assert staged_advice("r.json", ["j1", "j2"]) == several
    assert staged_jobs_message("r.json", ["j1", "j2"], code=_CODE, queued=False) == (
        "klt sim: notice: r.json: batch job j1, j2 (batch_no_capacity) left submitted "
        "and not collected by this client -- the fleet listed an instance for they, "
        f"so they may be running uncollected; {several}"
    )
    assert staged_jobs_message(
        "r.json", ["j1"], code="batch_poll_timeout", queued=True
    ) == (
        f"klt sim: notice: r.json: batch job j1 (batch_poll_timeout) {_STILL_QUEUED}; "
        "check it with klt sim r.json --job-status j1; "
        "cancel it with klt sim r.json --cancel j1"
    )
    assert staged_jobs_message("r.json", ["j1", "j2"], code=_CODE, queued=True) == (
        "klt sim: notice: r.json: batch job j1, j2 (batch_no_capacity) left submitted, "
        "not launched and not withdrawn by this client -- as far as it observed they "
        f"are queued (pending) and may still hold launch reservations; {several}"
    )


def test_left_on_fleet_reads_the_tracker():
    tracker = _ShardTracker()
    tracker.on_job("a")
    tracker.on_job("b")
    assert left_on_fleet(tracker) == (["a", "b"], True)  # no retries: all staged
    tracker.on_state("a", "done")
    assert left_on_fleet(tracker) == (["b"], True)  # a finished job is not left
    tracker.on_state("a", "cancelled")
    tracker.on_job("b")
    tracker.hold_pending(["b"])
    assert left_on_fleet(tracker) == (["b"], True)  # only the outstanding id
    tracker.on_state("b", "launched")
    assert left_on_fleet(tracker) == (["b"], False)
    tracker.on_state("b", "done")
    assert left_on_fleet(tracker) == ([], True)


# --------------------------------------------------------------------------- #
# A set member: final exhaustion after a retry
# --------------------------------------------------------------------------- #


def _cli_set(
    tmp_path, monkeypatch, capsys, fleet, *flags
) -> tuple[int, dict, list[str]]:
    """``klt sim --batch-set`` of one one-unit request through the real CLI,
    against ``fleet``: the exit status, the aggregate envelope and stderr."""
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: lambda s: None)
    _write_body(tmp_path)
    paths = _write_set(tmp_path, 1)
    _fleet_job_store(tmp_path)
    argv = [
        "sim",
        "--batch-set",
        *paths,
        "--format",
        "json",
        "-o",
        str(tmp_path / "out"),
        "--wait-for-capacity",
        "0",
        *flags,
    ]
    code = main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err.splitlines()


@pytest.mark.parametrize(
    "verb", [True, False], ids=["cancel-queued", "no-cancel-queued"]
)
def test_final_set_exhaustion_names_the_last_staged_job(
    tmp_path, monkeypatch, capsys, verb
):
    """After the last retry is refused the member ends with its capacity code
    and recovery IDs as before; stderr names the job the last attempt staged
    and left -- only that one, since an earlier job left without withdrawal
    was already named when it was left."""
    fleet = _install(monkeypatch, _RefusingFleet(verb=verb))
    code, envelope, lines = _cli_set(
        tmp_path, monkeypatch, capsys, fleet, "--capacity-retries", "1"
    )
    (entry,) = envelope["requests"]
    first, last = (argv[3] for argv in fleet.argvs_matching("launch", "--apply"))
    assert code == 1 and envelope["status"] == "error"
    assert entry["error"]["code"] == _CODE and entry["exit_code"] == 1
    assert entry["job_ids"] == [last] and entry["capacity_retries"] == 1
    if verb:
        assert _shards(entry) == {first: "cancelled", last: "pending"}
        assert [a[2] for a in fleet.argvs_matching("cancel-queued")] == [first]
    else:
        assert _shards(entry) == {first: "pending", last: "pending"}
    (notice,) = _notices("\n".join(lines), entry["request"])
    assert notice == (
        f"klt sim: notice: {entry['request']}: batch job {last} (batch_no_capacity) "
        f"{_STILL_QUEUED}; check it with klt sim {entry['request']} --job-status "
        f"{last}; "
        f"cancel it with klt sim {entry['request']} --cancel {last}"
    )
    earlier = [line for line in lines if "is still queued (pending)" in line]
    assert [first in line for line in earlier] == ([True] if not verb else [])
    assert not any(last in line for line in earlier)


def test_a_member_refused_without_retries_is_named_too(tmp_path, monkeypatch, capsys):
    fleet = _install(monkeypatch, _RefusingFleet())
    code, envelope, lines = _cli_set(tmp_path, monkeypatch, capsys, fleet)
    (entry,) = envelope["requests"]
    (launch,) = fleet.argvs_matching("launch", "--apply")
    assert code == 1 and entry["error"]["code"] == _CODE
    assert entry["job_ids"] == [] and "capacity_retries" not in entry
    assert _shards(entry) == {launch[3]: "pending"}
    assert fleet.argvs_matching("cancel") == []
    (notice,) = _notices("\n".join(lines), entry["request"])
    assert f"batch job {launch[3]} (batch_no_capacity)" in notice


class _Refused:
    """One ``run`` of a member whose launch the fleet refused for capacity."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id

    def __call__(self):
        current_job_observer().on_job(self.job_id)
        raise sim.SimError(f"{self.job_id}: capacity wait budget exhausted", code=_CODE)


class _Live:
    """One ``run`` of a healthy member that keeps its worker busy until told."""

    def __init__(self, job_id: str, release: threading.Event) -> None:
        self.job_id = job_id
        self.release = release

    def __call__(self):
        observer = current_job_observer()
        observer.on_job(self.job_id)
        observer.on_state(self.job_id, "running")
        self.release.wait(30)
        return {"status": "pass", "environment": {"remote": {"job_id": self.job_id}}}


def test_the_notice_prints_when_the_member_ends_not_when_the_set_ends(
    tmp_path, monkeypatch
):
    """A sibling still running does not delay the line: it is on stderr while
    the sibling's worker is busy, with the set far from done."""
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(
        sim_set_member, "_withdrawal_probe", lambda *_: lambda _job: "pending"
    )
    lines: list[str] = []
    monkeypatch.setattr(sim_batch_staged, "print_best_effort", lines.append)
    paths = _write_set(tmp_path, 2)
    release = threading.Event()
    runs = _Runs(
        {
            paths[0]: [_Refused("job-1"), _Refused("job-2")],
            paths[1]: [_Live("job-live", release)],
        }
    )
    result: dict = {}

    def drive() -> None:
        result["report"] = sim_set.run_sim_set(
            paths,
            outdir=str(tmp_path / "out"),
            run=runs,
            capacity_retries=1,
            cancel=_Cancel(),
            sleep=lambda seconds: None,
        )

    worker = threading.Thread(target=drive, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not lines:
            time.sleep(0.01)
        assert worker.is_alive() and "report" not in result
        assert lines == [
            f"klt sim: notice: {paths[0]}: batch job job-2 (batch_no_capacity) "
            f"{_STILL_QUEUED}; check it with klt sim {paths[0]} --job-status job-2; "
            f"cancel it with klt sim {paths[0]} --cancel job-2"
        ]
    finally:
        release.set()
    worker.join(10)
    first, sibling = result["report"]["requests"]
    assert first["job_ids"] == ["job-2"] and sibling["status"] == "pass"
