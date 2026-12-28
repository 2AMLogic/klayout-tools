"""The per-job receipt of a job a recovery launch started (issue #11678).

A shard a capacity retry pass or a ``--resume`` launched used to finish with
``report.json`` and no ``batch-receipt-<job-id>.json``: only a first launch
wrote one. A fake fleet with retained artifacts shows each recovery path
writing the first launch's receipt under the submitted job id, and nothing
written for a launch that never happened.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _corner_points,
    _measurements_spec,
    _provision_script,
    _shard_resume_fixture,
    _sim_report,
    _status,
    _unlaunch,
    _write_body,
)
from test_sim_batch_capacity_retry import _NO_CAPACITY, _LaunchAwareRunner
from test_sim_batch_receipt_before_launch import (
    UNKNOWN_FAILURE,
    _assert_collected,
    _read,
    fleet,  # noqa: F401  (pytest fixture)
    receipt_path,  # noqa: F401  (pytest fixture)
    run,  # noqa: F401  (pytest fixture)
)

#: What 2am's provisioner prints for a launch that got its instance, so the
#: client records ``allocation_confirmed``.
_LAUNCHED = "launched 1 instance(s) for job {job_id}\n"
_RELUNCHED = "had been submitted but never launched; launched it"


class _ConfirmingRunner(_LaunchAwareRunner):
    """A fleet whose every paid launch confirms its instance."""

    def __call__(self, argv, timeout_s):
        result = super().__call__(argv, timeout_s)
        if "launch" in argv and getattr(result, "returncode", 1) == 0:
            job_id = argv[argv.index("--job") + 1]
            return fake_completed(_LAUNCHED.format(job_id=job_id))
        return result


def _runner() -> _ConfirmingRunner:
    runner = _ConfirmingRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report(corner_ids=("tt_1.800_0",))}
    return runner


def _refusing_fleet(tmp_path, monkeypatch, runner, **batch):
    """``dispatch(**overrides)`` around a one-unit-per-shard blocking run whose
    shards dispatch one at a time, so shard 0 meets a refusal first."""
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb, "_abortable_sleep", lambda abort: lambda seconds: None)
    artifacts = tmp_path / "artifacts"
    batch = {
        "bucket": "fake-bucket",
        "provision_script_path": str(_provision_script(tmp_path)),
        "poll_interval_s": 0.0,
        "max_concurrent_jobs": 1,
        "runner_version_check": "enforce",
        **batch,
    }

    def dispatch(**overrides):
        kwargs = {
            "corner_points": _corner_points(2),
            "netlist_path": str(_write_body(tmp_path)),
            "timeout_s": 30.0,
            "keep_artifacts": True,
            "want_waveforms": False,
            "artifacts_dir": str(artifacts),
            "request": {"netlist": "body.spice", "batch": batch},
            "hosts": 2,
            "measurements_spec": _measurements_spec(),
            "shard_fingerprint": "fp-11678",
        }
        kwargs.update(overrides)
        return sb._run_batch_fleet(**kwargs)

    return dispatch, artifacts


def _shards(artifacts: Path) -> list[dict]:
    document = json.loads((artifacts / sb.BATCH_SHARDS_FILENAME).read_text())
    return sorted(document["shards"], key=lambda entry: entry["index"])


def _receipt_path(artifacts: Path, job_id: str) -> Path:
    return artifacts / job_id / f"batch-receipt-{job_id}.json"


def _receipt(artifacts: Path, job_id: str) -> dict | None:
    path = _receipt_path(artifacts, job_id)
    return json.loads(path.read_text()) if path.exists() else None


def _launches(runner) -> list[str]:
    return [argv[3] for argv in runner.argvs_matching("launch", "--apply")]


def _lost(corner: dict) -> bool:
    return any(d["code"] == "lost_shard" for d in corner.get("diagnostics") or ())


def _assert_completed(receipt: dict, job_id: str, control: dict) -> None:
    """A first launch's receipt for ``job_id``: identity, launch and terminal
    state, where ``control`` is a first launch's receipt of the same run."""
    assert receipt["job_id"] == job_id
    assert receipt["unit_count"] == 1
    for field in ("request_sha256", "units_request_sha256", "profile"):
        assert receipt[field] == control[field], field
    assert receipt["state"] == "done"
    assert receipt["allocation_confirmed"] is True
    assert datetime.fromisoformat(receipt["completed_at"]) >= datetime.fromisoformat(
        receipt["launched_at"]
    )


# -- A capacity retry pass launched it -------------------------------------- #


def test_a_shard_a_capacity_retry_pass_launched_writes_the_first_launch_receipt(
    tmp_path, monkeypatch
):
    runner = _runner()
    runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    dispatch, artifacts = _refusing_fleet(
        tmp_path, monkeypatch, runner, capacity_retries=1
    )

    _, _, environment = dispatch()

    assert environment["capacity_retry_passes"] == {"0": 1, "1": 0}
    recovered, first = (entry["job_id"] for entry in _shards(artifacts))
    assert _launches(runner) == [recovered, first, recovered]  # no replacement job
    control = _receipt(artifacts, first)  # the fresh-launch control
    _assert_completed(control, first, control)
    recovered_receipt = _receipt(artifacts, recovered)
    _assert_completed(recovered_receipt, recovered, control)
    assert recovered_receipt["units_sha256"] == _shards(artifacts)[0]["units_sha256"]
    assert datetime.fromisoformat(
        recovered_receipt["launched_at"]
    ) > datetime.fromisoformat(control["launched_at"])


def test_a_shard_refused_through_every_pass_writes_no_receipt(tmp_path, monkeypatch):
    runner = _runner()
    runner.stubborn_message = _NO_CAPACITY
    dispatch, artifacts = _refusing_fleet(
        tmp_path, monkeypatch, runner, capacity_retries=2
    )

    corners, _, environment = dispatch()

    assert [_lost(corner) for corner in corners] == [True, False]
    assert environment["capacity_retry_passes"] == {"0": 2, "1": 0}
    refused, launched = (entry["job_id"] for entry in _shards(artifacts))
    assert _launches(runner) == [refused, launched, refused, refused]
    assert _receipt(artifacts, refused) is None
    assert _shards(artifacts)[0]["state"] == "submitted"
    assert _receipt(artifacts, launched)["state"] == "done"


# -- A --resume launched it ------------------------------------------------- #


def test_a_resume_that_launches_a_submitted_shard_writes_its_receipt(
    tmp_path, monkeypatch, capsys
):
    runner = _runner()
    runner.queue("launch", fake_completed(returncode=1, stderr=_NO_CAPACITY))
    dispatch, artifacts = _refusing_fleet(
        tmp_path, monkeypatch, runner, capacity_retries=0
    )
    _, _, first = dispatch()
    recovered, collected = (entry["job_id"] for entry in _shards(artifacts))
    assert first["fleet"][0] is None and _receipt(artifacts, recovered) is None
    capsys.readouterr()

    _, _, resumed = dispatch(resume=True)  # capacity is available now

    assert _RELUNCHED in capsys.readouterr().err
    assert _launches(runner) == [recovered, collected, recovered]
    assert resumed["fleet"][0]["client_launched_at"]
    assert resumed["fleet"][1]["client_launched_at"] is None
    _assert_completed(
        _receipt(artifacts, recovered), recovered, _receipt(artifacts, collected)
    )


def test_a_collection_only_resume_restamps_no_receipt(tmp_path, monkeypatch):
    runner, dispatch, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    dispatch(keep_artifacts=True)
    artifacts = manifest_path.parent
    before = {
        entry["job_id"]: _receipt_path(artifacts, entry["job_id"]).read_text()
        for entry in _shards(artifacts)
    }
    assert all(json.loads(text)["state"] == "done" for text in before.values())

    _, _, environment = dispatch(keep_artifacts=True, resume=True)

    assert [entry["resumed"] for entry in environment["fleet"]] == [True, True]
    assert all(entry["client_launched_at"] is None for entry in environment["fleet"])
    assert {
        job_id: _receipt_path(artifacts, job_id).read_text() for job_id in before
    } == before


def test_a_submitted_shard_the_fleet_started_launches_nothing_and_writes_nothing(
    tmp_path, monkeypatch
):
    # The map says ``submitted`` but the job publishes a status: the client
    # only collects it, so no receipt appears for a launch this client never made.
    runner, dispatch, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    dispatch(keep_artifacts=True)
    job_id = _unlaunch(manifest_path, 1, "submitted")
    _receipt_path(manifest_path.parent, job_id).unlink()
    launches = len(_launches(runner))

    _, _, environment = dispatch(keep_artifacts=True, resume=True)

    assert len(_launches(runner)) == launches
    assert environment["fleet"][1]["client_launched_at"] is None
    assert _receipt(manifest_path.parent, job_id) is None


def test_attaching_the_map_launches_a_submitted_shard_and_records_it(
    tmp_path, monkeypatch
):
    runner, dispatch, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    dispatch(keep_artifacts=True)
    artifacts = manifest_path.parent
    job_id = _unlaunch(manifest_path, 1, "submitted")
    _receipt_path(artifacts, job_id).unlink()
    # The attach probes the shard, then the launch confirms it is unstarted.
    for _ in range(2):
        runner.queue(f"{job_id}/status.json", fake_completed(returncode=1))
    launches = len(_launches(runner))

    dispatch(keep_artifacts=True, resume=True, attach_only=True)  # --attach <map>

    new_launches = runner.argvs_matching("launch", "--apply")[launches:]
    assert [argv[3] for argv in new_launches] == [job_id]
    receipt = _receipt(artifacts, job_id)
    assert (receipt["job_id"], receipt["state"]) == (job_id, "done")
    assert datetime.fromisoformat(receipt["completed_at"]) >= datetime.fromisoformat(
        receipt["launched_at"]
    )


# -- An unsharded job a --resume launched ----------------------------------- #


def test_a_resumed_unsharded_relaunch_completes_the_receipt(request):
    rerun, paid, receipt_file = (
        request.getfixturevalue(name) for name in ("run", "fleet", "receipt_path")
    )
    paid.launch_outcomes = [UNKNOWN_FAILURE]
    with pytest.raises(sim.SimError):
        rerun()
    recorded = _read(receipt_file)
    assert recorded["state"] == "launching"

    report = rerun(resume=True)

    receipt = _read(receipt_file)
    assert (receipt["job_id"], receipt["state"]) == (recorded["job_id"], "done")
    assert receipt["launched_at"] and receipt["allocation_confirmed"] is True
    assert datetime.fromisoformat(receipt["completed_at"]) >= datetime.fromisoformat(
        receipt["launched_at"]
    )
    assert receipt["request_sha256"] == recorded["request_sha256"]
    _assert_collected(report, recorded["job_id"])
