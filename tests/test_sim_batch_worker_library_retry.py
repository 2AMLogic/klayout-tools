"""Batch-set retries keep worker-read library results within one invocation (#10632)."""

import json
from functools import partial
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from klayout_tools.cli import main, sim_cmd
from test_sim_batch import _status
from test_sim_batch_worker_library import WORKER, _fleet, _reused

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize("resume", [False, True], ids=["fresh", "resume-without-map"])
def test_batch_set_retry_never_restores_an_earlier_invocations_checkpoint(
    tmp_path, monkeypatch, capsys, resume
):
    runner, _, submitted, _, _ = _fleet(tmp_path, monkeypatch, WORKER[0])
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["batch"]["interrupted_grace_s"] = 0.001
    path.write_text(json.dumps(request))
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.001)
    inner = sb._run_subprocess
    interrupted = set()
    phase = "seed"
    interrupted_first_voltages = {
        "seed": {2.0},
        "first_attempt": {1.6, 2.0} if resume else {1.6},
        "retry": set(),
    }

    def transport(argv, timeout_s):
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            if argv[-2].split("/")[-2] in interrupted:
                return fake_completed(_status("interrupted"))
        result = inner(argv, timeout_s)
        if captured := uploaded_request_of(argv):
            document, job = captured
            first = document["_explicit_points"][0]["supply_v"]["vdd"]
            if first in interrupted_first_voltages[phase]:
                interrupted.add(job)
            if phase != "seed":
                report = json.loads(runner.outputs_by_job[job]["report.json"])
                report.update(status="fail", passed=0, failed=len(report["corners"]))
                report["corners"] = [
                    {**corner, "status": "fail"} for corner in report["corners"]
                ]
                runner.outputs_by_job[job]["report.json"] = json.dumps(report)
        return result

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    argv = ["sim", "--batch-set", str(path), "--hosts", "2", "--format", "json"]

    def invoke(outdir, *flags):
        code = main([*argv, "-o", str(outdir), *flags])
        (entry,) = json.loads(capsys.readouterr().out)["requests"]
        assert entry["error"] is None
        report = Path(entry["report"])
        return code, report.parent, json.loads(report.read_text())

    outdir = tmp_path / "set"
    code, artifacts, _ = invoke(outdir, "--resume")
    assert code == 4
    checkpoint = artifacts / "checkpoint.json"
    saved = checkpoint.read_bytes()
    old = json.loads(saved)["completed"]
    assert len(old) == 2 and all(c["status"] == "pass" for c in old.values())
    if resume:
        (artifacts / sb.BATCH_SHARDS_FILENAME).unlink()

    def retry(_):
        nonlocal phase
        # Neither a non-resuming run nor a fully interrupted attempt has
        # written a new checkpoint. The stale file is still on disk.
        assert checkpoint.read_bytes() == saved
        phase = "retry"
        submitted.clear()

    monkeypatch.setattr(
        sim_cmd, "run_sim_set", partial(sim_set.run_sim_set, sleep=retry)
    )
    phase = "first_attempt"
    flags = ["--retry-interrupted", "1"] + (["--resume"] if resume else [])
    code, _, report = invoke(outdir, *flags)

    assert code == 3
    assert [c["status"] for c in report["corners"]] == ["fail"] * 4
    assert _reused(report) == (0 if resume else 2)
    assert {unit for shard in submitted for unit in shard} == (
        {c["corner_id"] for c in report["corners"]} if resume else set(old)
    )
