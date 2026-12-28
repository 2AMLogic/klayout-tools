"""Tests for sharded Batch IMDS metadata env defaults and credential classification."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed, stub_subprocess_run
from klayout_tools import sim, sim_batch_resume, sim_batch_transport
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    FAKE_BUCKET,
    _batch_request,
    _config,
    _corner_points,
    _FakeRunner,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    job_id_of,
)

_FAKE_ACCESS_KEY = "AKIA" + "0000000000000000"
_FAKE_SECRET = "super-secret-key-material-should-never-appear"
_FAKE_SESSION = "session-token-material-should-never-appear"
_FAKE_IMDS_TOKEN = "imds-v2-token-should-never-appear"


def _sharded_request(
    tmp_path: Path, *, hosts: int = 2, **batch_overrides: Any
) -> dict[str, Any]:
    request = _batch_request(
        tmp_path,
        corners={
            "supply_v": {"vdd": [1.8]},
            "temperature_c": [27 + i for i in range(hosts)],
        },
        remote={"hosts": hosts},
    )
    request["batch"].update(batch_overrides)
    return request


def _materialize_report(argv: list[str], points: list[Any]) -> None:
    destination = argv[argv.index("cp") + 2]
    report_path = Path(destination) / "report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    doc = json.loads(_sim_report(corner_ids=tuple(p.corner_id for p in points)))
    for corner, point in zip(doc["corners"], points, strict=True):
        corner["temperature_c"] = point.temperature_c
    report_path.write_text(json.dumps(doc), encoding="utf-8")


class _RecordingSubprocess:
    """Stub for ``subprocess.run`` so ``sim_batch._run_subprocess`` runs for real."""

    def __init__(
        self,
        *,
        fail_upload_shard: int | None = None,
        upload_stderr: str = "",
        fail_launch_shard: int | None = None,
        launch_stderr: str = "",
        lost_launch_shard: int | None = None,
        lost_stderr: str = "create-fleet refused every pool",
    ) -> None:
        self.fail_upload_shard = fail_upload_shard
        self.upload_stderr = upload_stderr
        self.fail_launch_shard = fail_launch_shard
        self.launch_stderr = launch_stderr
        self.lost_launch_shard = lost_launch_shard
        self.lost_stderr = lost_stderr
        self._lock = threading.Lock()
        self.recorded: list[tuple[list[str], dict[str, str] | None]] = []
        self._job_points: dict[str, list[Any]] = {}
        self._job_shard_index: dict[str, int] = {}

    def _handle_upload(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        src_dir = Path(argv[argv.index("cp") + 1])
        req_doc = json.loads((src_dir / "request.json").read_text(encoding="utf-8"))
        raw_pts = req_doc.get("_explicit_points") or []
        pts = sim._corner_points_from_wire(raw_pts) if raw_pts else []
        jid = job_id_of(argv[argv.index("cp") + 2])
        shard_idx = int(pts[0].temperature_c) - 27 if pts else 0
        with self._lock:
            if pts:
                self._job_points[jid] = pts
            self._job_shard_index[jid] = shard_idx
        if self.fail_upload_shard is not None and shard_idx == self.fail_upload_shard:
            return fake_completed(returncode=1, stderr=self.upload_stderr)
        return fake_completed()

    def _handle_launch(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        jid = argv[argv.index("--job") + 1]
        with self._lock:
            shard_idx = self._job_shard_index.get(jid, 0)
        if self.fail_launch_shard is not None and shard_idx == self.fail_launch_shard:
            return fake_completed(returncode=255, stderr=self.launch_stderr)
        if self.lost_launch_shard is not None and shard_idx == self.lost_launch_shard:
            return fake_completed(returncode=1, stderr=self.lost_stderr)
        return fake_completed()

    def _handle_collect(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        jid = job_id_of(argv[argv.index("cp") + 1])
        with self._lock:
            pts = self._job_points.get(jid) or []
        if pts:
            _materialize_report(argv, pts)
        else:
            destination = argv[argv.index("cp") + 2]
            report_path = Path(destination) / "report.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(
                _sim_report(corner_ids=("nom_1.800_27",)), encoding="utf-8"
            )
        return fake_completed()

    def __call__(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        joined = " ".join(argv)
        with self._lock:
            self.recorded.append((list(argv), None if env is None else dict(env)))
        if "s3 cp " in joined and "/inputs" in joined and "--recursive" in joined:
            return self._handle_upload(argv)
        if "launch" in joined and "--apply" in joined:
            return self._handle_launch(argv)
        if "status.json" in joined:
            return fake_completed(_status("done"))
        if "outputs/" in joined and "--recursive" in joined:
            return self._handle_collect(argv)
        if joined.endswith("/job.json -"):
            return fake_completed(json.dumps({"tool": "ngspice", "cmd": "true"}))
        return fake_completed()


def _install_recording_subprocess(
    monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> list[tuple[list[str], dict[str, str] | None]]:
    stub = _RecordingSubprocess(**kwargs)
    stub_subprocess_run(monkeypatch, stub)
    monkeypatch.setattr(sb.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sim_batch_transport, "sleep", lambda _s: None)
    return stub.recorded


def _split_calls(
    recorded: list[tuple[list[str], dict[str, str] | None]],
) -> tuple[
    list[tuple[list[str], dict[str, str] | None]],
    list[tuple[list[str], dict[str, str] | None]],
    list[tuple[list[str], dict[str, str] | None]],
]:
    uploads = [
        call
        for call in recorded
        if "s3" in call[0]
        and "cp" in call[0]
        and ("/inputs" in " ".join(call[0]) or "/job.json" in " ".join(call[0]))
        and not " ".join(call[0]).endswith(" -")
    ]
    launches = [call for call in recorded if "launch" in call[0] and "--job" in call[0]]
    others = [call for call in recorded if call not in uploads and call not in launches]
    return uploads, launches, others


def test_sharded_dispatch_supplies_metadata_defaults_when_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("AWS_METADATA_SERVICE_TIMEOUT", raising=False)
    monkeypatch.delenv("AWS_METADATA_SERVICE_NUM_ATTEMPTS", raising=False)
    monkeypatch.setenv("AWS_PROFILE", "ambient-caller-profile")
    _write_body(tmp_path)
    recorded = _install_recording_subprocess(monkeypatch)

    req_path = _write_request(
        tmp_path, _sharded_request(tmp_path, hosts=2, profile="custom-submit-profile")
    )
    report = sim.run_sim(
        str(req_path), backend="batch", artifacts_dir=str(tmp_path / "out")
    )

    assert report["passed"] == 2 and report["errored"] == 0
    uploads, launches, others = _split_calls(recorded)
    assert len(uploads) == 4 and len(launches) == 2 and others
    for argv, env in [*uploads, *launches]:
        assert env is not None
        assert env["AWS_METADATA_SERVICE_TIMEOUT"] == "10"
        assert env["AWS_METADATA_SERVICE_NUM_ATTEMPTS"] == "10"
        assert env["AWS_PROFILE"] == "ambient-caller-profile"
        assert argv[argv.index("--profile") + 1] == "custom-submit-profile"
    for _argv, env in others:
        assert env is None


@pytest.mark.parametrize(
    ("set_timeout", "set_attempts", "expected_timeout", "expected_attempts"),
    [("25", "4", "25", "4"), ("3", None, "3", "10"), (None, "7", "10", "7")],
)
def test_sharded_dispatch_preserves_caller_metadata_overrides(
    tmp_path,
    monkeypatch,
    set_timeout,
    set_attempts,
    expected_timeout,
    expected_attempts,
):
    for name, val in (
        ("AWS_METADATA_SERVICE_TIMEOUT", set_timeout),
        ("AWS_METADATA_SERVICE_NUM_ATTEMPTS", set_attempts),
    ):
        if val is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, val)
    _write_body(tmp_path)
    recorded = _install_recording_subprocess(monkeypatch)

    req_path = _write_request(tmp_path, _sharded_request(tmp_path, hosts=2))
    report = sim.run_sim(
        str(req_path), backend="batch", artifacts_dir=str(tmp_path / "out")
    )

    assert report["passed"] == 2 and report["errored"] == 0
    uploads, launches, _ = _split_calls(recorded)
    assert uploads and launches
    for _argv, env in [*uploads, *launches]:
        assert env is not None
        assert env["AWS_METADATA_SERVICE_TIMEOUT"] == expected_timeout
        assert env["AWS_METADATA_SERVICE_NUM_ATTEMPTS"] == expected_attempts


def test_sharded_submit_only_supplies_metadata_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("AWS_METADATA_SERVICE_TIMEOUT", raising=False)
    monkeypatch.delenv("AWS_METADATA_SERVICE_NUM_ATTEMPTS", raising=False)
    netlist = _write_body(tmp_path)
    recorded = _install_recording_subprocess(monkeypatch)

    identities, _ = sb._submit_batch_shards(
        config=_config(tmp_path),
        request=_sharded_request(tmp_path, hosts=2),
        corner_points=_corner_points(2),
        netlist_path=str(netlist),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        hosts=2,
        shard_fingerprint="fp-submit-only",
        request_identity={"request_sha256": "abc"},
    )
    assert len(identities) == 2
    uploads, launches, _ = _split_calls(recorded)
    assert len(uploads) == 4 and len(launches) == 2
    for _argv, env in [*uploads, *launches]:
        assert env is not None
        assert env["AWS_METADATA_SERVICE_TIMEOUT"] == "10"
        assert env["AWS_METADATA_SERVICE_NUM_ATTEMPTS"] == "10"


def test_single_job_scopes_metadata_env_to_its_launch(tmp_path, monkeypatch):
    monkeypatch.delenv("AWS_METADATA_SERVICE_TIMEOUT", raising=False)
    monkeypatch.delenv("AWS_METADATA_SERVICE_NUM_ATTEMPTS", raising=False)
    recorded: list[dict[str, str] | None] = []
    stub_subprocess_run(
        monkeypatch,
        lambda argv, **kwargs: recorded.append(kwargs.get("env")) or fake_completed(),
    )
    spec = sb._build_batch_job_spec(
        {"models": {"pdk": "sky130A"}, "netlist": "netlist.cir"},
        str(_write_body(tmp_path)),
        corner_count=1,
        timeout_s=30.0,
    )
    recorded.clear()
    config = _config(tmp_path)
    sb.submit_job(config, "klt-sim-single", spec)
    sb.launch_job(config, "klt-sim-single")
    # Uploads inherit the environment; every launch is scoped (issue #10485).
    assert len(recorded) == 3 and recorded[:2] == [None, None]
    assert recorded[2]["AWS_METADATA_SERVICE_NUM_ATTEMPTS"] == "10"


@pytest.mark.parametrize(
    "raw_stderr",
    [
        (
            "An error occurred (AccessDenied) when calling the "
            f"AssumeRoleWithWebIdentity operation: {_FAKE_SESSION}"
        ),
        (
            'Connect timeout on endpoint URL: "http://169.254.169.254/latest/api/token"\n'
            f"X-aws-ec2-metadata-token: {_FAKE_IMDS_TOKEN} bucket={FAKE_BUCKET}"
        ),
        (
            "Error when retrieving credentials from imds: Read timeout on "
            'endpoint URL: "http://169.254.169.254/latest/meta-data/iam/'
            f'security-credentials/role" {_FAKE_SESSION}'
        ),
        (
            "Unable to locate credentials. You can configure credentials by running "
            f'"aws configure". AWS_SECRET_ACCESS_KEY={_FAKE_SECRET}'
        ),
        (
            "An error occurred (ExpiredToken) when calling the PutObject operation: "
            f"The provided token has expired. {_FAKE_ACCESS_KEY} {_FAKE_SESSION}"
        ),
        (
            "An error occurred (InvalidClientTokenId) when calling the CreateFleet "
            "operation: The security token included in the request is invalid. "
            f"{_FAKE_ACCESS_KEY}"
        ),
        (
            "The config profile (batch-runner-submit) could not be found "
            f"AWS_SECRET_ACCESS_KEY={_FAKE_SECRET}"
        ),
    ],
)
def test_upload_and_launch_classify_credential_failures_without_leaking_secrets(
    tmp_path, monkeypatch, raw_stderr
):
    config = _config(tmp_path, capacity_wait_s=60.0)
    spec = sb._build_batch_job_spec(
        {"models": {"pdk": "sky130A"}, "netlist": "netlist.cir"},
        str(_write_body(tmp_path)),
        corner_count=1,
        timeout_s=30.0,
    )

    failures = []
    for stage in ("inputs", "job.json"):
        runner = _FakeRunner()
        monkeypatch.setattr(sim_batch_transport, "sleep", runner.sleep)
        if stage == "job.json":
            runner.queue("/inputs", fake_completed())
        runner.default = fake_completed(returncode=1, stderr=raw_stderr)
        with pytest.raises(sb.BatchError) as exc:
            sb.submit_job(config, "klt-sim-cred-up", spec, runner=runner)
        assert exc.value.code == "batch_launch_credentials"
        failures.append(exc.value)

    launch_runner = _FakeRunner()
    launch_runner.queue("--apply", fake_completed(returncode=255, stderr=raw_stderr))
    sleeps: list[float] = []
    with pytest.raises(sb.BatchError) as launch_exc:
        sb.launch_job(
            config, "klt-sim-cred-launch", runner=launch_runner, sleep=sleeps.append
        )
    assert sleeps == [] and len(launch_runner.calls) == 1

    probe_runner = _FakeRunner()
    probe_runner.default = fake_completed(returncode=255, stderr=raw_stderr)
    with pytest.raises(sb.BatchError) as probe_exc:
        sb.launch_job(
            _config(tmp_path, max_launch_attempts=2, capacity_wait_s=60.0),
            "klt-sim-cred-probe",
            runner=probe_runner,
        )

    for failure in [*failures, launch_exc.value, probe_exc.value]:
        assert failure.code == "batch_launch_credentials"
        msg = str(failure)
        for forbidden in (
            _FAKE_ACCESS_KEY,
            _FAKE_SECRET,
            _FAKE_SESSION,
            _FAKE_IMDS_TOKEN,
            FAKE_BUCKET,
        ):
            assert forbidden not in msg


@pytest.mark.parametrize(
    ("returncode", "stderr", "expected_code"),
    [
        (75, _CAPACITY_REFUSAL, sb.BATCH_NO_CAPACITY_CODE),
        (1, _CAP_REFUSAL, sb.BATCH_CONCURRENCY_CAP_CODE),
        (
            1,
            "48 vCPU already running + 1 instance(s) exceeds BATCH_MAX_VCPU=48",
            sb.BATCH_NO_CAPACITY_CODE,
        ),
        (75, "temporary fleet throttle", sb.BATCH_NO_CAPACITY_CODE),
        (76, "job has used its launch ceiling", "batch_launch_attempts_exhausted"),
        (1, "create-fleet refused every pool", None),
        (1, f"An error occurred (AccessDenied): bucket {FAKE_BUCKET}", None),
    ],
)
def test_unrelated_launch_failures_retain_existing_classification(
    tmp_path, returncode, stderr, expected_code
):
    runner = _FakeRunner()
    runner.queue("--apply", fake_completed(returncode=returncode, stderr=stderr))
    with pytest.raises(sb.BatchError) as exc:
        sb.launch_job(
            _config(tmp_path, capacity_wait_s=0.0), "klt-sim-other", runner=runner
        )
    assert exc.value.code == expected_code


def test_mixed_sharded_run_reports_credentials_healthy_and_lost_siblings(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    upload_err = (
        'Connect timeout on endpoint URL: "http://169.254.169.254/latest/api/token" '
        f"X-aws-ec2-metadata-token={_FAKE_IMDS_TOKEN}"
    )
    launch_err = f"Unable to locate credentials AWS_SECRET_ACCESS_KEY={_FAKE_SECRET}"
    _install_recording_subprocess(
        monkeypatch,
        fail_upload_shard=1,
        upload_stderr=upload_err,
        fail_launch_shard=2,
        launch_stderr=launch_err,
        lost_launch_shard=3,
        lost_stderr="create-fleet refused every pool",
    )

    request = _sharded_request(tmp_path, hosts=4, capacity_retries=0)
    req_path = _write_request(tmp_path, request)
    report = sim.run_sim(
        str(req_path), backend="batch", artifacts_dir=str(tmp_path / "out")
    )

    assert report["status"] == "error"
    assert "batch_launch_credentials" in sim.DIAGNOSTIC_CODES
    by_temp = {c["temperature_c"]: c for c in report["corners"]}

    assert by_temp[27]["status"] == "pass" and by_temp[27]["diagnostics"] == []
    for shard_index, temp in enumerate((28, 29), start=1):
        corner = by_temp[temp]
        assert corner["status"] == "error"
        assert corner["engine_exit_code"] is None
        assert corner["engine_killed_by_signal"] is None
        assert corner["runtime_s"] == 0.0
        (diag,) = corner["diagnostics"]
        assert diag["severity"] == "error"
        assert diag["code"] == "batch_launch_credentials"
        assert f"shard {shard_index}:" in diag["message"]
        for secret in (_FAKE_IMDS_TOKEN, _FAKE_SECRET, FAKE_BUCKET):
            assert secret not in diag["message"]
        assert "--resume" in diag["message"]

    assert by_temp[30]["status"] == "error"
    assert by_temp[30]["diagnostics"][0]["code"] == "lost_shard"

    fleet = report["environment"]["remote"]["fleet"]
    assert fleet[0] is not None and fleet[1:] == [None, None, None]
    assert report["diagnostic_counts"]["by_code"]["batch_launch_credentials"] == 2
    assert report["diagnostic_counts"]["by_code"]["lost_shard"] == 1


def test_batch_launch_credentials_corners_remain_outstanding_for_resume(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    outdir = tmp_path / "out"
    req_path = _write_request(
        tmp_path, _sharded_request(tmp_path, hosts=2, capacity_retries=0)
    )

    _install_recording_subprocess(
        monkeypatch,
        fail_upload_shard=1,
        upload_stderr='Connect timeout on endpoint URL: "http://169.254.169.254/latest/api/token"',
    )
    first = sim.run_sim(
        str(req_path), backend="batch", artifacts_dir=str(outdir), resume=True
    )
    assert first["status"] == "error"
    by_temp = {c["temperature_c"]: c for c in first["corners"]}
    assert by_temp[27]["status"] == "pass"
    assert by_temp[28]["diagnostics"][0]["code"] == "batch_launch_credentials"
    assert "batch_launch_credentials" in sim_batch_resume.UNRUN_BATCH_CODES
    assert "batch_launch_credentials" in sim_batch_resume.NEVER_RAN_CODES

    checkpoint_path = outdir / "checkpoint.json"
    assert checkpoint_path.is_file()
    ckpt = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    assert by_temp[27]["corner_id"] in ckpt["completed"]
    assert by_temp[28]["corner_id"] not in ckpt["completed"]
    assert first["environment"]["remote"]["resumable"] is True
    assert first["environment"]["remote"]["unrun_units"] == 1

    recorded_resume = _install_recording_subprocess(monkeypatch)
    second = sim.run_sim(
        str(req_path), backend="batch", artifacts_dir=str(outdir), resume=True
    )
    assert second["errored"] == 0 and second["passed"] == 2
    uploads, launches, _ = _split_calls(recorded_resume)
    assert len(launches) == 1 and len(uploads) == 2
