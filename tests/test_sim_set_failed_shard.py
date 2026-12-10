"""Batch-set shard failures whose status file cannot be read (#9649)."""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_set
from klayout_tools.sim_batch_failure import _read_poll_status
from test_sim_batch import (
    _batch_request,
    _config,
    _envelope,
    _FakeRunner,
    _install_fake_batch_transport,
    _write_body,
    _write_request,
    job_id_of,
)
from test_sim_set_shard_grace import _FakeClock, _scheduler

_CAUSE = "pinned simulator unavailable: request requires ngspice 47"


class _MissingShardStatus(_FakeRunner):
    def __init__(self, member_dir: Path, evidence: str) -> None:
        super().__init__()
        self.member_dir = member_dir
        self.evidence = evidence

    def __call__(self, argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if self.evidence == "receipt":
                job_id = job_id_of(argv[-2])
                receipt_path = self.member_dir / f"batch-receipt-{job_id}.json"
                receipt = json.loads(receipt_path.read_text())
                receipt["state"] = "failed"
                receipt_path.write_text(json.dumps(receipt))
            if self.evidence == "stderr.log":
                return fake_completed("{")  # status file exists but is unreadable
            return fake_completed("", returncode=1)
        if "get-object" in argv:
            key = argv[argv.index("--key") + 1]
            if not key.endswith(f"/outputs/{self.evidence}"):
                return fake_completed("", returncode=1)
            error = _envelope(_CAUSE, code="engine_version_unmet")
            if self.evidence == "stderr.log":
                error = f"runner preflight output\n{error}\n"
            Path(argv[-1]).write_text(error)
            return fake_completed()
        return super().__call__(argv, timeout_s)


@pytest.mark.parametrize("evidence", ["receipt", "report.json", "stderr.log"])
def test_batch_set_surfaces_failed_shards_without_status(
    tmp_path, monkeypatch, evidence
):
    out = tmp_path / "out"
    runner = _MissingShardStatus(out / "request", evidence)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    _write_body(tmp_path)
    request = _batch_request(tmp_path, engine_version="47")
    request["corners"] = {"temperature_c": [25, 27]}
    request["batch"].update(poll_interval_s=0.02, poll_timeout_s=3.0)
    path = _write_request(tmp_path, request)

    envelope = sim_set.run_sim_set(
        [str(path)], outdir=str(out), max_units_per_job=1, capacity_wait_s=1.0
    )

    (entry,) = envelope["requests"]
    assert entry["error"]["code"] == "engine_version_unmet"
    assert "requires ngspice 47" in entry["error"]["message"]
    assert len(entry["shards"]) == 2
    assert {shard["last_state"] for shard in entry["shards"]} == {"failed"}
    if evidence != "receipt":
        assert all(
            shard["error"] == {"code": "engine_version_unmet", "message": _CAUSE}
            for shard in entry["shards"]
        )
        assert all(_CAUSE in line for line in sim_set.shard_text_lines(entry))


def test_failed_receipt_for_a_different_job_leaves_status_unobserved(tmp_path):
    receipt = tmp_path / "batch-receipt.json"
    receipt.write_text(json.dumps({"job_id": "other-job", "state": "failed"}))
    runner = _MissingShardStatus(tmp_path, "no-error-output")

    assert (
        _read_poll_status(_config(tmp_path), "job-queued", runner, str(receipt)) is None
    )


@pytest.mark.parametrize("with_cause", [True, False])
def test_member_with_failed_and_stalled_shards_keeps_failure(tmp_path, with_cause):
    clock = _FakeClock()
    scheduler = _scheduler(tmp_path, clock, members=1)
    tracker = scheduler.trackers[0]
    tracker.on_job("job-queued")
    tracker.on_state("job-failed", "failed")
    if with_cause:
        tracker.on_failure(
            "job-failed", {"code": "engine_version_unmet", "message": _CAUSE}
        )
    clock.now += 11

    with scheduler.cond:
        assert scheduler._next_index() == 0
        scheduler._scan_stalled()

    (entry,) = scheduler.results
    expected_code = "engine_version_unmet" if with_cause else "batch_job_failed"
    assert entry["error"]["code"] == expected_code
    assert "job-failed" in entry["error"]["message"]
    if with_cause:
        assert _CAUSE in entry["error"]["message"]
    assert {shard["job_id"]: shard["last_state"] for shard in entry["shards"]} == {
        "job-queued": "pending",
        "job-failed": "failed",
    }
    assert tracker.pending_job() == "job-queued"
