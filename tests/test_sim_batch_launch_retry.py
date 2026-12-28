"""Transient failures inside the batch launch step (issue #10485).

2am's ``batch-fleet-provision.sh launch --apply`` writes a reservation record
and refuses when it cannot confirm that write, before it asks EC2 for
anything. The refusal therefore leaves the submitted job unlaunched, and the
client launches the same job again inside its capacity-wait budget. The
read-only launch report replays a timed-out credential lookup, and every
launch gets the metadata-service settings that make such a lookup rarer.
"""

from __future__ import annotations

import json
import threading

import pytest

from helpers.subprocess_fakes import fake_completed, job_id_of, stub_subprocess_run
from klayout_tools import sim, sim_batch_launch, sim_batch_transport
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _CAPACITY_REFUSAL,
    _batch_request,
    _config,
    _FakeClock,
    _FakeRunner,
    _SbTime,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_launch_credentials import (
    _FAKE_ACCESS_KEY,
    _FAKE_IMDS_TOKEN,
    _FAKE_SECRET,
    _FAKE_SESSION,
)

#: The refusal as the fleet printed it on 2026-12-22 (enforced vCPU budget).
_RESERVATION_REFUSAL = (
    "error: cannot confirm this launch's vCPU reservation under "
    "_records/_admission/inflight/ (S3 error, access denial or throttling) — "
    "refusing to launch under BATCH_MAX_VCPU=224 (batch-fleet.md §vCPU budget)"
)
#: The same refusal under ``BATCH_VCPU_BUDGET_MODE=warn``.
_RESERVATION_REFUSAL_WARN = (
    "error: cannot confirm this launch's reservation under "
    "_records/_admission/inflight/ (S3 error, access denial or throttling), so "
    "no other launch would count it while it is in flight and "
    "BATCH_MAX_CONCURRENT_INSTANCES=8 cannot be held across hosts — refusing "
    "to launch: the instance cap refuses in both budget modes"
)
_IMDS_TIMEOUT = (
    "Error when retrieving credentials from Ec2InstanceMetadata: Read timeout on "
    'endpoint URL: "http://169.254.169.254/latest/meta-data/iam/security-credentials/"'
)
_MISSING_PROFILE = "The config profile (batch-runner-submit) could not be found"
_DENIED_ROLE = (
    "An error occurred (AccessDenied) when calling the AssumeRole operation: "
    "not authorized to perform sts:AssumeRole"
)
_CODE = "batch_reservation_unconfirmed"
_METADATA_SETTINGS = (
    "AWS_METADATA_SERVICE_TIMEOUT",
    "AWS_METADATA_SERVICE_NUM_ATTEMPTS",
)


class _RefusingRunner(_FakeRunner):
    """Refuse the first ``refusals`` paid launches, then confirm an allocation.
    A job no launch allocated has no ``status.json``, as on the real fleet."""

    def __init__(
        self, refusals: int, stderr: str = _RESERVATION_REFUSAL, returncode: int = 1
    ) -> None:
        super().__init__()
        self.refusals = refusals
        self.refusal = fake_completed(returncode=returncode, stderr=stderr)
        self.allocated: list[str] = []
        self._lock = threading.Lock()

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "--apply" not in argv:
            unstarted = argv[-2:-1] and argv[-2].endswith("/status.json")
            if unstarted and job_id_of(argv[-2]) not in self.allocated:
                self.calls.append(list(argv))
                return fake_completed(returncode=1)
            return super().__call__(argv, timeout_s)
        job_id = argv[argv.index("--job") + 1]
        with self._lock:
            self.calls.append(list(argv))
            if len(self.argvs_matching("--apply")) <= self.refusals:
                return self.refusal
            self.allocated.append(job_id)
        return fake_completed(f"launched 1 instance(s) for job {job_id}\n")

    def uploads(self) -> list[list[str]]:
        return [
            argv
            for argv in self.calls
            if "cp" in argv
            and argv[-1] != "-"
            and any("/inputs" in part or part.endswith("/job.json") for part in argv)
        ]


def _launch(tmp_path, runner, *, wait_s=3600.0, jitter=1.0, **config):
    clock = _FakeClock()
    phases: list[str] = []
    try:
        result = sb.launch_job(
            _config(tmp_path, capacity_wait_s=wait_s, **config),
            "job-1",
            runner=runner,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: jitter,
            on_phase=phases.append,
        )
    except sb.BatchError as exc:
        result = exc
    return result, clock, phases


def test_unsharded_submit_retries_an_unconfirmed_reservation_for_the_same_job(
    tmp_path, monkeypatch
):
    runner = _RefusingRunner(refusals=1)
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    clock = _FakeClock()
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))
    out = tmp_path / "out"

    # ``capacity_wait_s`` is what ``--wait-for-capacity 600`` hands ``run_sim``.
    report = sim.run_sim(str(path), capacity_wait_s=600.0, artifacts_dir=str(out))

    remote = report["environment"]["remote"]
    job_id = remote["job_id"]
    assert report["errored"] == 0 and report["passed"] == 1
    launches = runner.argvs_matching("--apply")
    assert len(launches) == 2 and launches[0] == launches[1]
    assert launches[0][launches[0].index("--job") + 1] == job_id
    # One upload sequence: the inputs and job.json go up once, for one job id.
    assert len(runner.uploads()) == 2
    assert all(f"/{job_id}/" in " ".join(argv) for argv in runner.uploads())
    assert runner.allocated == [job_id]
    receipt = json.loads((out / "batch-receipt.json").read_text(encoding="utf-8"))
    assert receipt["job_id"] == job_id and receipt["allocation_confirmed"] is True
    wait = remote["capacity_wait"]
    assert (wait["requested_s"], wait["source"], wait["attempts"]) == (600.0, "flag", 1)
    assert 15.0 <= wait["waited_s"] <= 30.0


@pytest.mark.parametrize("refusal", [_RESERVATION_REFUSAL, _RESERVATION_REFUSAL_WARN])
def test_repeated_unconfirmed_reservations_stop_at_the_retry_limit(tmp_path, refusal):
    runner = _RefusingRunner(refusals=50, stderr=refusal)

    error, clock, phases = _launch(tmp_path, runner)

    assert isinstance(error, sb.BatchError) and error.code == _CODE
    assert sim_batch_launch.RESERVATION_RETRY_LIMIT == 3
    assert len(runner.argvs_matching("--apply")) == 4 and runner.allocated == []
    assert clock.sleeps == [30.0, 60.0, 120.0]
    # The fleet's own diagnostic survives, with the bound that ended the wait.
    assert refusal in str(error)
    assert "retry limit of 3 reached after 4 launch attempt(s)" in str(error)
    assert "IMDS" in str(error) and "possible cause" in str(error)
    assert all(setting in str(error) for setting in _METADATA_SETTINGS)
    # Every refusal returns the shard map to "submitted": nothing was launched.
    assert phases == ["launching", "launch_refused"] * 4


def test_unconfirmed_reservation_never_waits_past_the_capacity_budget(tmp_path):
    runner = _RefusingRunner(refusals=50)

    error, clock, _ = _launch(tmp_path, runner, wait_s=40.0)

    assert isinstance(error, sb.BatchError) and error.code == _CODE
    assert clock.sleeps == [30.0, 10.0]
    assert _RESERVATION_REFUSAL in str(error)
    assert "capacity wait budget of 40s exhausted after 3 launch attempt(s)" in str(
        error
    )
    assert all(setting in str(error) for setting in _METADATA_SETTINGS)


def test_unconfirmed_reservation_without_a_wait_names_the_remedy_at_once(tmp_path):
    runner = _RefusingRunner(refusals=50)

    error, clock, phases = _launch(tmp_path, runner, wait_s=0.0)

    assert isinstance(error, sb.BatchError) and error.code == _CODE
    assert len(runner.argvs_matching("--apply")) == 1 and clock.sleeps == []
    assert error.detail == (
        f"batch-fleet-provision.sh launch failed (exit 1): {_RESERVATION_REFUSAL}"
    )
    assert "IMDS" in error.recovery_hint and "possible cause" in error.recovery_hint
    assert all(setting in error.recovery_hint for setting in _METADATA_SETTINGS)
    assert phases == ["launching", "launch_refused"]


@pytest.mark.parametrize(
    ("refusal", "wait_s", "attempts"),
    [(_RESERVATION_REFUSAL, 0, 1), (_RESERVATION_REFUSAL_WARN, 600, 4)],
)
def test_terminal_reservation_refusal_omits_provider_output(
    tmp_path, refusal, wait_s, attempts
):
    stderr = (
        f"{_IMDS_TIMEOUT} X-aws-ec2-metadata-token={_FAKE_IMDS_TOKEN}\n"
        f"{_FAKE_ACCESS_KEY}\n{refusal} AWS_SECRET_ACCESS_KEY={_FAKE_SECRET}\n"
        f"AWS_SESSION_TOKEN={_FAKE_SESSION}"
    )
    runner = _RefusingRunner(refusals=attempts, stderr=stderr)
    error, _, _ = _launch(tmp_path, runner, wait_s=wait_s)

    assert isinstance(error, sb.BatchError) and error.code == _CODE
    assert len(runner.argvs_matching("--apply")) == attempts
    assert refusal in error.detail
    assert "IMDS" in error.recovery_hint
    assert all(setting in error.recovery_hint for setting in _METADATA_SETTINGS)
    for secret in (_FAKE_ACCESS_KEY, _FAKE_SECRET, _FAKE_IMDS_TOKEN, _FAKE_SESSION):
        assert secret not in str(error)


def test_unfamiliar_reservation_path_is_omitted_from_public_detail(tmp_path):
    marker = "cannot confirm this launch's vCPU reservation"
    # The refusal with a budget description the client does not know by heart.
    sliced = (
        f"error: {marker} under {_FAKE_SECRET}/ — refusing to launch under "
        "BATCH_MAX_VCPU=224 and the heavy slice BATCH_HEAVY_MAX_VCPU=64"
    )
    runner = _RefusingRunner(refusals=1, stderr=sliced)
    error, _, _ = _launch(tmp_path, runner, wait_s=0)
    assert isinstance(error, sb.BatchError) and error.code == _CODE
    assert marker in error.detail and _FAKE_SECRET not in str(error)


def test_a_recovered_reservation_counts_its_wait_and_keeps_capacity_behaviour(
    tmp_path,
):
    runner = _RefusingRunner(refusals=2)
    observed, clock, phases = _launch(tmp_path, runner)
    assert (observed.waited_s, observed.attempts, observed.allocated) == (90.0, 2, True)
    assert clock.sleeps == [30.0, 60.0] and phases[-1] == "allocated"

    # A capacity refusal is not charged to the reservation retry limit.
    capacity = _RefusingRunner(refusals=6, stderr=_CAPACITY_REFUSAL)
    observed, clock, _ = _launch(tmp_path, capacity, wait_s=7200.0)
    assert observed.attempts == 6 and len(capacity.argvs_matching("--apply")) == 7


@pytest.mark.parametrize("permanent", [_MISSING_PROFILE, _DENIED_ROLE])
def test_a_permanent_credential_error_ends_the_launch_without_a_relaunch(
    tmp_path, permanent
):
    # Alone, and beside a reservation refusal the same broken setup produced.
    for stderr in (permanent, f"{permanent}\n{_RESERVATION_REFUSAL}"):
        runner = _RefusingRunner(refusals=50, stderr=stderr)
        error, clock, _ = _launch(tmp_path, runner)
        assert isinstance(error, sb.BatchError)
        assert error.code == "batch_launch_credentials"
        assert len(runner.argvs_matching("--apply")) == 1 and clock.sleeps == []


def test_an_ambiguous_apply_credential_timeout_is_not_relaunched(tmp_path):
    # The lookup can time out after EC2 accepted the request, so the apply
    # is never replayed; a reservation refusal alongside it proves otherwise.
    runner = _RefusingRunner(refusals=50, stderr=_IMDS_TIMEOUT)
    error, clock, phases = _launch(tmp_path, runner)
    assert isinstance(error, sb.BatchError)
    assert error.code == "batch_launch_credentials"
    assert len(runner.argvs_matching("--apply")) == 1 and clock.sleeps == []
    assert phases == ["launching", "launch_ended"]
    assert "AWS_METADATA_SERVICE_TIMEOUT" in str(error)

    masked = _RefusingRunner(
        refusals=1, stderr=f"{_IMDS_TIMEOUT}\n{_RESERVATION_REFUSAL}"
    )
    observed, clock, _ = _launch(tmp_path, masked)
    assert observed.allocated and clock.sleeps == [30.0]


def _report_runner(monkeypatch, *report_results):
    runner = _RefusingRunner(refusals=0)
    for result in report_results:
        runner.queue("launch", result)
    monkeypatch.setattr(sim_batch_transport, "sleep", runner.sleep)
    return runner


def test_launch_report_replays_a_transient_credential_lookup(tmp_path, monkeypatch):
    lookup_failed = fake_completed(returncode=255, stderr=_IMDS_TIMEOUT)
    confirmed = fake_completed("launch attempts: 0 of 2\n")

    runner = _report_runner(monkeypatch, lookup_failed, confirmed)
    observed, clock, _ = _launch(tmp_path, runner, wait_s=0.0, max_launch_attempts=2)
    assert observed.allocated and runner.sleeps == [1.0] and clock.sleeps == []
    assert len(runner.calls) == 3 and len(runner.argvs_matching("--apply")) == 1

    # Exhausted: the credential error is reported and nothing was launched.
    runner = _report_runner(monkeypatch, *[lookup_failed] * 3)
    error, _, _ = _launch(tmp_path, runner, wait_s=600.0, max_launch_attempts=2)
    assert isinstance(error, sb.BatchError)
    assert error.code == "batch_launch_credentials"
    assert runner.sleeps == [1.0, 2.0] and runner.argvs_matching("--apply") == []

    # A permanent credential error is not replayed at all.
    missing = fake_completed(returncode=255, stderr=_MISSING_PROFILE)
    runner = _report_runner(monkeypatch, missing)
    error, _, _ = _launch(tmp_path, runner, wait_s=600.0, max_launch_attempts=2)
    assert isinstance(error, sb.BatchError)
    assert error.code == "batch_launch_credentials"
    assert runner.sleeps == [] and len(runner.calls) == 1


@pytest.mark.parametrize(
    ("returncode", "stderr", "code"),
    [
        (75, f"{_IMDS_TIMEOUT}\n{_CAPACITY_REFUSAL}", "batch_no_capacity"),
        (1, "error: unknown option --job", "batch_launch_attempts_unsupported"),
    ],
)
def test_launch_report_keeps_its_capacity_and_ceiling_classification(
    tmp_path, monkeypatch, returncode, stderr, code
):
    runner = _report_runner(
        monkeypatch, fake_completed(returncode=returncode, stderr=stderr)
    )
    error, _, _ = _launch(tmp_path, runner, wait_s=0.0, max_launch_attempts=2)
    assert isinstance(error, sb.BatchError) and error.code == code
    assert runner.sleeps == [] and len(runner.calls) == 1


def test_an_exhausted_launch_ceiling_outranks_the_reservation_refusal(tmp_path):
    runner = _RefusingRunner(refusals=50, returncode=76)
    error, clock, _ = _launch(tmp_path, runner)
    assert isinstance(error, sb.BatchError)
    assert error.code == "batch_launch_attempts_exhausted"
    assert len(runner.argvs_matching("--apply")) == 1 and clock.sleeps == []


@pytest.mark.parametrize(
    ("caller", "expected"),
    [({}, ("10", "10")), ({"AWS_METADATA_SERVICE_TIMEOUT": "25"}, ("25", "10"))],
)
def test_unsharded_launch_scopes_metadata_settings_to_its_children(
    tmp_path, monkeypatch, caller, expected
):
    for name in _METADATA_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, value in caller.items():
        monkeypatch.setenv(name, value)
    seen: list[dict[str, str] | None] = []
    stub_subprocess_run(
        monkeypatch,
        lambda argv, **kwargs: (
            seen.append(kwargs.get("env"))
            or fake_completed("launch attempts: 0 of 2\n")
        ),
    )

    sb.launch_job(_config(tmp_path, max_launch_attempts=2), "klt-sim-single")

    assert len(seen) == 2  # the read-only report, then the paid launch
    for env in seen:
        assert env is not None
        assert tuple(env[name] for name in _METADATA_SETTINGS) == expected
    # Scoped to the launch's children: this process's environment is untouched.
    assert sim_batch_transport.subprocess_env() is None
    assert all(
        sb.os.environ.get(name) == caller.get(name) for name in _METADATA_SETTINGS
    )


def _fleet(tmp_path, monkeypatch, runner, *, resume=False):
    runner.default = fake_completed(_status("done"))
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb, "time", _SbTime(_FakeClock()))
    monkeypatch.setattr(sb.random, "random", lambda: 1.0)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [27, 28]},
        remote={"hosts": 2},
    )
    request["batch"].update(capacity_wait_s=3600, max_concurrent_jobs=1)
    _write_body(tmp_path)
    return sim.run_sim(
        str(_write_request(tmp_path, request)),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        resume=resume,
    )


def test_sharded_reservation_refusal_is_never_a_fresh_submission(
    tmp_path, monkeypatch, capsys
):
    refused = _RefusingRunner(
        refusals=10_000,
        stderr=f"{_IMDS_TIMEOUT} {_FAKE_IMDS_TOKEN}\n{_RESERVATION_REFUSAL}",
    )
    first = _fleet(tmp_path, monkeypatch, refused, resume=True)

    # Each shard is uploaded once and launched 1 + RESERVATION_RETRY_LIMIT
    # times: no ``--capacity-retries`` pass and no replacement job id.
    assert first["status"] == "error" and len(refused.uploads()) == 4
    assert _FAKE_IMDS_TOKEN not in json.dumps(first)
    jobs = {argv[argv.index("--job") + 1] for argv in refused.argvs_matching("--apply")}
    assert len(jobs) == 2 and len(refused.argvs_matching("--apply")) == 8
    for corner in first["corners"]:
        (diagnostic,) = corner["diagnostics"]
        assert diagnostic["code"] == "lost_shard"
        assert "cannot confirm this launch's vCPU reservation" in diagnostic["message"]
        assert "AWS_METADATA_SERVICE_TIMEOUT" in diagnostic["message"]
    assert first["environment"]["remote"]["unlaunched_shards"] == 2
    assert "retrying" not in capsys.readouterr().err

    # --resume while the fleet still refuses: the same two jobs, no re-upload.
    still = _RefusingRunner(refusals=10_000)
    second = _fleet(tmp_path, monkeypatch, still, resume=True)
    assert second["status"] == "error" and still.uploads() == []
    assert {
        argv[argv.index("--job") + 1] for argv in still.argvs_matching("--apply")
    } == jobs
    assert "submitting that shard again" not in capsys.readouterr().err

    # Once the reservation can be written, --resume launches those same jobs.
    shard_map = json.loads((tmp_path / "out" / "batch-shards.json").read_text())
    assert [shard["state"] for shard in shard_map["shards"]] == ["submitted"] * 2
    healthy = _RefusingRunner(refusals=0)
    request = json.loads((tmp_path / "request.json").read_text())
    points = {p.corner_id: p for p in sim.expand_corners(request["corners"], [])}
    healthy.outputs_by_job = {
        shard["job_id"]: {
            "report.json": _sim_report(points=[points[u] for u in shard["units"]])
        }
        for shard in shard_map["shards"]
    }
    third = _fleet(tmp_path, monkeypatch, healthy, resume=True)
    assert third["errored"] == 0 and third["passed"] == 2
    assert healthy.uploads() == [] and sorted(healthy.allocated) == sorted(jobs)
