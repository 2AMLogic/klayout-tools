"""The optional minimum-pulse-width census through the sta CLI (#12641)."""

import json
import subprocess

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta_electrical import _MAX_SLEW_BEGIN
from klayout_tools.post_route_sta_limit_census import _MIN_PERIOD_CENSUS_END
from test_post_route_sta import (
    _LIVE_ONLY,
    _make_pdk_install,
    _propagated_constraints,
    _setup_success_env,
    _setup_verilog_success_env,
    _sha256_of,
    _spef_text,
    _stub_openroad_success,
    _wrap_openroad_with_sdf_writer,
    _write_clock_fixtures,
    _write_request,
)
from test_post_route_sta_limit_census_tcl import _EXPECTED, _STUBS, _TABLES, needs_tclsh

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _stub_engine(tmp_path, monkeypatch):
    """Run the generated electrical section on the small Tcl design, alongside
    the existing timing, annotation and SDF stubs. Record every session."""
    run_tcl = subprocess.run
    for flag, table in _TABLES.items():
        (tmp_path / f"report{flag.lstrip('-')}").write_text(table + "\n")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    scripts = _wrap_openroad_with_sdf_writer(monkeypatch)
    inner = sta.subprocess.run

    def run(cmd, **kwargs):
        result = inner(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"]:
            return result
        lines = scripts[-1].splitlines()
        start = lines.index(f'puts "{_MAX_SLEW_BEGIN}"')
        stop = lines.index(f'puts "{_MIN_PERIOD_CENSUS_END}"') + 1
        script = tmp_path / "electrical.tcl"
        script.write_text(_STUBS + "\n".join(lines[start:stop]) + "\n")
        electrical = run_tcl(
            ["tclsh", str(script), str(tmp_path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        result.stdout += "\n" + electrical.stdout
        return result

    patch_openroad_run(monkeypatch, run)
    return scripts


def _check_session(script, checks, *, enabled):
    pulse_commands = [
        line.strip()
        for line in script.splitlines()
        if "report_check_types" in line and "-min_pulse_width" in line
    ]
    expected = ["report_check_types -min_pulse_width -violators -digits 5"]
    if enabled:
        expected.append(
            "report_check_types -min_pulse_width -max_count 2147483647 "
            "-no_line_splits -digits 5"
        )
    assert pulse_commands == expected

    pulse = checks["min_pulse_width"]
    assert pulse["coverage"] == "checked"
    assert pulse["violation_count"] == 1
    assert (pulse["worst_slack_ns"], pulse["worst_pin"]) == (-0.1, "ff1/RESET_B")
    if enabled:
        assert pulse["limit_census"] == _EXPECTED["min_pulse_width"]
        assert (pulse["min_slack_ns"], pulse["min_slack_pin"]) == (-0.1, "ff1/RESET_B")
    else:
        assert pulse["limit_census"] == {
            "count_unit": "checks",
            "omitted_reason": "disabled_by_request",
            "population": None,
            "limited_count": None,
            "unlimited_count": None,
            "unlimited_sample": None,
            "skipped_count": None,
        }
        assert (pulse["min_slack_ns"], pulse["min_slack_pin"]) == (None, None)
    for key in ("max_transition", "max_capacitance", "min_period"):
        assert checks[key]["coverage"] == "checked"
        assert checks[key]["limit_census"] == _EXPECTED[key]
    assert checks["min_period"]["min_slack_ns"] == -0.85


@needs_tclsh
@pytest.mark.parametrize(
    "options", [{}, {"min_pulse_width_census": True}, {"min_pulse_width_census": False}]
)
def test_def_spef_timing_power_and_sdf(tmp_path, monkeypatch, capsys, options):
    (tmp_path / "top.spef").write_text(_spef_text())
    request = _setup_success_env(
        tmp_path, monkeypatch, spef="top.spef", sdf=True, **options
    )
    scripts = _stub_engine(tmp_path, monkeypatch)

    assert main(["sta", request, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    assert report["worst_slack_ns"] == -0.15
    assert report["worst_hold_slack_ns"] == 0.03812
    assert report["estimated_power_mw"] == 8.4
    assert report["spef_annotation"]["annotation_complete"] is True
    sdf = tmp_path / ".klt" / "sta" / "top.tt_025C_1v80.sdf"
    assert report["sdf"]["content_hash"] == _sha256_of(sdf)
    (script,) = scripts
    assert "read_def " in script and "read_spef " in script
    checks = report["electrical_checks"]
    assert checks["parasitics_source"] == "spef"
    _check_session(script, checks, enabled=options.get("min_pulse_width_census", True))


@needs_tclsh
def test_verilog_omits_census_at_every_corner(tmp_path, monkeypatch, capsys):
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    request = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": corners},
        min_pulse_width_census=False,
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=corners[1])
    scripts = _stub_engine(tmp_path, monkeypatch)

    assert main(["sta", request, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [entry["corner"] for entry in report["corners"]] == corners
    for script, entry in zip(scripts, report["corners"], strict=True):
        assert "read_verilog " in script
        _check_session(script, entry["electrical_checks"], enabled=False)


@pytest.mark.parametrize("value", [None, 0, 1, "false", [], {}])
def test_non_boolean_rejected_before_engine(tmp_path, monkeypatch, value):
    request = _setup_success_env(tmp_path, monkeypatch, min_pulse_width_census=value)
    patch_openroad_run(monkeypatch, lambda *a, **kw: pytest.fail("engine launched"))
    with pytest.raises(
        sta.PostRouteStaError,
        match=r"request\.min_pulse_width_census must be a boolean",
    ):
        sta.run_sta(request)


@_LIVE_ONLY
def test_live_def_spef_keeps_timing_power_and_sdf(tmp_path):
    paths = _write_clock_fixtures(tmp_path)
    request = {
        "def": paths["buffered.def"],
        "spef": paths["buffered.spef"],
        "sdf": True,
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(),
    }

    def run(**options):
        path = _write_request(tmp_path / "request.json", {**request, **options})
        return sta.run_sta(path, pdk_variant="sky130A")

    full = run()
    omitted = run(min_pulse_width_census=False)
    for key in ("worst_slack_ns", "worst_hold_slack_ns", "estimated_power_mw", "sdf"):
        assert full[key] is not None
        assert omitted[key] == full[key]
    sdf = tmp_path / ".klt" / "sta" / "buffered.tt_025C_1v80.sdf"
    assert omitted["sdf"]["content_hash"] == _sha256_of(sdf)
    pulse = omitted["electrical_checks"]["min_pulse_width"]
    assert (pulse["coverage"], pulse["violation_count"]) == ("checked", 0)
    assert pulse["limit_census"]["omitted_reason"] == "disabled_by_request"
    assert (pulse["min_slack_ns"], pulse["min_slack_pin"]) == (None, None)
