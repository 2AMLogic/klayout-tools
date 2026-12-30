"""Recover both single-job PEX legs after the extracted launch times out."""

import json
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_pex import _measurement, resistor_layout  # noqa: F401 -- pytest fixture
from test_pex_sharded_async import _fleet_request
from test_sim_batch import _FakeRunner, _install_fake_batch_transport, _sim_report
from test_sim_batch_launch_unknown_resume import _Fleet, _number_jobs


def _outputs(*values):
    report = json.loads(
        _sim_report(corner_ids=("default/novdd/0C", "default/novdd/1C"))
    )
    for corner, value in zip(report["corners"], values, strict=True):
        corner["measurements"] = [_measurement(value)]
    return {"report.json": json.dumps(report)}


@pytest.mark.parametrize(
    "raise_timeout", [False, True], ids=["same-limit", "raised-limit"]
)
def test_resume_completed_leg_after_other_launch_times_out(
    tmp_path,
    resistor_layout,  # noqa: F811
    monkeypatch,
    capsys,
    raise_timeout,
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    fleet = _Fleet(runner, runner)
    monkeypatch.setattr(sb, "_run_subprocess", fleet)
    _number_jobs(monkeypatch)
    schematic, extracted = "klt-sim-1", "klt-sim-2"
    fleet.states[schematic] = "done"
    runner.outputs_by_job[schematic] = _outputs(1.0, 2.0)
    fleet.timeouts.add(extracted)

    request = Path(_fleet_request(tmp_path, poll_timeout_s=0.0))
    outdir = tmp_path / "art"
    args = [
        "pex",
        str(resistor_layout),
        str(request),
        "--deck",
        "sky130",
        "--backend",
        "batch",
        "--outdir",
        str(outdir),
        "--format",
        "json",
    ]

    def receipt_ids():
        return {
            path.parent.name: json.loads(path.read_text())["job_id"]
            for path in outdir.rglob(sb.BATCH_RECEIPT_FILENAME)
        }

    def check_unconfirmed(report):
        failure = report["backend_failure"]
        assert (failure["side"], failure["code"]) == (
            "extracted",
            "batch_launch_unknown",
        )
        assert f"Job {extracted} may still start" in failure["message"]
        assert [
            (r["schematic_value"], r["extracted_value"]) for r in report["delta"]
        ] == [(1.0, None), (2.0, None)]
        assert receipt_ids() == {"schematic": schematic, "extracted": extracted}
        assert fleet.launched() == [schematic, extracted]

    assert main(args) == 4
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    check_unconfirmed(report)
    failure = report["backend_failure"]["message"]
    assert "launch timed out after 900.0s" in failure
    assert "batch.launch_timeout_s" in failure
    assert "testbench JSON" in failure
    (summary,) = [
        line for line in captured.err.splitlines() if "delta rows errored" in line
    ]
    assert "batch_launch_unknown" in summary and failure in summary

    if raise_timeout:
        document = json.loads(request.read_text())
        document["batch"]["launch_timeout_s"] = 1800
        request.write_text(json.dumps(document))
    assert main([*args, "--resume"]) == 4
    check_unconfirmed(json.loads(capsys.readouterr().out))

    fleet.states[extracted] = "done"
    runner.outputs_by_job[extracted] = _outputs(1.5, 1.5)
    assert main([*args, "--resume"]) == 0
    recovered = json.loads(capsys.readouterr().out)
    assert recovered["backend_failure"] is None
    assert [
        (r["schematic_value"], r["extracted_value"], r["delta_pct"], r["status"])
        for r in recovered["delta"]
    ] == [(1.0, 1.5, 50.0, "pass"), (2.0, 1.5, -25.0, "pass")]
    assert receipt_ids() == {"schematic": schematic, "extracted": extracted}
    assert fleet.launched() == [schematic, extracted]
