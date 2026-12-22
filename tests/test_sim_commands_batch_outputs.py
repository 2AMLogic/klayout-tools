"""Batch command-list output reporting when a retry reuses a unit directory."""

from helpers.subprocess_fakes import fake_completed
from klayout_tools.sim import run_sim
from test_sim_commands import _approvals, _request, _unit_outputs
from test_sim_commands import _clean_env as _clean_env
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run


def test_batch_submit_failure_clears_previous_unit_outputs(
    tmp_path, fake, no_local_run
):
    outdir = tmp_path / "out"
    request = _request(tmp_path)
    approvals = _approvals(tmp_path)
    fake.outputs = _unit_outputs()
    fake.outputs["units/u1/stderr.bin"] = "first run warning\n"

    first = run_sim(
        request, backend="batch", command_approvals=approvals, artifacts_dir=str(outdir)
    )["units"][0]
    assert first["status"] == "pass"
    assert first["outputs"] == ["out.txt"]
    assert first["stdout_tail"] == "hello\n"
    assert first["stderr_tail"] == "first run warning\n"

    fake.failures["job.json"] = fake_completed(returncode=1, stderr="AccessDenied")
    failed = run_sim(
        request, backend="batch", command_approvals=approvals, artifacts_dir=str(outdir)
    )["units"][0]
    assert failed["status"] == "error"
    assert failed["diagnostics"][0]["code"] == "batch_submit_failed"
    assert (outdir / "u1").is_dir()
    assert failed["outputs"] == []
    assert failed["missing_outputs"] == ["out.txt"]
    assert failed["stdout_tail"] == ""
    assert failed["stderr_tail"] == ""
