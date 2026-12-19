"""Attribute operating-point fallback failures to the analysis that ran them."""

from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from test_sim import _write_request
from test_sim_transient_startup import (
    _NO_SOURCE_STEPPING_LOG,
    _REPORTED_LOG,
    _TWO_ANALYSIS_STARTUP_ABORT_LOG,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.mark.parametrize(
    "trailer",
    [
        "doAnalyses: OP:  Timestep too small; cause unrecorded.\n"
        "run simulation(s) aborted",
        "ac simulation(s) aborted",
        "doAnalyses: DC:  Timestep too small;  v1 = 1: cause unrecorded.",
        "tf simulation(s) aborted",
        # Some TF builds exit in the sparse solver before printing the analysis name.
        "Error: The operating point could not be simulated successfully.\n"
        "ngspice: spsolve.c:137: spSolve: Assertion failed.",
    ],
)
def test_nontransient_log_does_not_report_a_transient_abort(trailer):
    timestep, _ = sim.classify_diagnostics(_REPORTED_LOG + trailer)
    assert timestep["code"] == "timestep_too_small"
    assert "ngspice aborted the transient" not in timestep["message"]
    assert "operating point" in timestep["message"]


@pytest.mark.parametrize("kind", ["dc", "ac"])
def test_classify_diagnostics_startup_line_without_source_stepping_names_analysis(
    kind,
):
    # The same log as the `run`-trailer case in test_sim_transient_startup.py,
    # but the engine trailer identifies a non-transient analysis: still no
    # startup message, and the generic one gives way to the operating-point
    # message that names that analysis.
    trailer = f"{kind} simulation(s) aborted"
    log = _NO_SOURCE_STEPPING_LOG.replace("run simulation(s) aborted", trailer)
    (timestep, _) = sim.classify_diagnostics(log)

    assert timestep["severity"] == "error"
    assert timestep["message"] == (
        f"ngspice could not find the operating point for the {kind} analysis "
        "(engine log: Error: Transient op failed, timestep too small)."
    )


def test_first_failure_in_shared_banner_deck_belongs_to_op():
    timestep, _ = sim.classify_diagnostics(_TWO_ANALYSIS_STARTUP_ABORT_LOG)
    assert "for the op analysis" in timestep["message"]


def test_partial_log_without_an_analysis_explains_the_operating_point_failure():
    timestep, _ = sim.classify_diagnostics(_REPORTED_LOG)
    assert "failed to solve an operating point" in timestep["message"]
    assert "initial" not in timestep["message"]
    assert "for a transient this means no result past t = 0" in timestep["message"]
    assert "ngspice build that ran this deck" in timestep["message"]
    # `classify_diagnostics` also feeds `op-lint` / `op-sanity` reports, whose
    # `environment` has no `engine_build`: the message must not name a report key.
    assert "environment." not in timestep["message"]


@pytest.mark.parametrize("index,kind", [(0, "op"), (1, "tran")])
def test_partial_step_log_uses_the_active_step(index, kind):
    analysis = {"steps": [{"kind": "op"}, {"kind": "tran"}]}
    log = f"klt_step_begin {index} unknown1\n" + _REPORTED_LOG
    timestep, _ = sim.classify_diagnostics(log, analysis=analysis)
    expected = (
        "for the op analysis" if kind == "op" else "aborted the transient at startup"
    )
    assert expected in timestep["message"]


@pytest.mark.parametrize("kind", ["op", "tran", "TRAN"])
def test_truncated_log_uses_requested_analysis(tmp_path, monkeypatch, kind):
    (tmp_path / "body.spice").write_text("V1 out 0 1\n")
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": kind, "args": "" if kind == "op" else "1p 20p"},
            "measurements": [{"name": "vout", "expr": "v(out)", "unit": "V"}],
        },
    )
    _stub_subprocess_run(monkeypatch, log_text=_REPORTED_LOG)
    (corner,) = sim.run_sim(str(request))["corners"]
    diagnostic = next(
        d for d in corner["diagnostics"] if d["code"] == "timestep_too_small"
    )
    assert ("ngspice aborted the transient at startup" in diagnostic["message"]) == (
        kind.lower() == "tran"
    )
    assert ("no result past t = 0" in diagnostic["message"]) == (kind.lower() == "tran")


@SKIP_NO_NGSPICE
def test_dc_sweep_reports_a_failed_operating_point_after_valid_bias_points(tmp_path):
    (tmp_path / "body.spice").write_text(
        "V1 in 0 1\nB1 out 0 V = sqrt(-v(in))\nR1 out 0 1k\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "dc", "args": "V1 -1 1 0.5"},
            "options": {"keep_artifacts": True},
        },
    )
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "artifacts"))
    (corner,) = report["corners"]
    log = Path(corner["artifacts"]["log"]).read_text()
    assert "v1 = 0.5" in log  # The sweep started at -1 V.
    diagnostic = next(
        d for d in corner["diagnostics"] if d["code"] == "timestep_too_small"
    )
    message = diagnostic["message"]
    assert "failed to solve an operating point for the dc analysis" in message
    assert "initial" not in message


@SKIP_NO_NGSPICE
def test_failed_op_then_successful_transient(tmp_path):
    (tmp_path / "body.spice").write_text(
        "V1 in 0 1\nB1 out 0 V = sqrt(-v(in))\nR1 out 0 1k\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis_steps": [
                {
                    "name": "op0",
                    "analysis": {"kind": "op", "args": ""},
                    "measurements": [{"name": "vout", "expr": "v(out)", "unit": "V"}],
                },
                {
                    "name": "tran1",
                    "analysis": {"kind": "tran", "args": "1p 20p"},
                    "alter": {"V1": -1},
                    "measurements": [
                        {"name": "vend", "spice": ".meas tran vend find v(out) at=19p"}
                    ],
                },
            ],
        },
    )
    (corner,) = sim.run_sim(str(request))["corners"]
    values = {m["name"]: (m["status"], m["value"]) for m in corner["measurements"]}
    assert values == {"op0.vout": ("error", None), "tran1.vend": ("pass", 1.0)}
    diagnostic = next(
        d for d in corner["diagnostics"] if d["code"] == "timestep_too_small"
    )
    assert diagnostic["severity"] == "error"
    assert "for the op analysis" in diagnostic["message"]
    assert "no result past" not in diagnostic["message"]
