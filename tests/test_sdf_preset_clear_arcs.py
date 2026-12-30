"""``klt sta``'s ``sdf_preset_clear_arcs`` and ``klt place-and-route``'s
``post_route_sdf_preset_clear_arcs`` (issue #12089).

OpenSTA disables preset/clear arcs, so ``write_sdf`` writes them as zero. The
opt-in enables them around the write only, behind every report of the session,
because enabling them for a report adds timing paths. Offline tests cover the
request, the emitted Tcl and the engine stubs; the ``live_openroad`` test runs
the real engine on a design where ``rst_n -> RESET_B -> Q`` would become the
worst setup path.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

import test_place_and_route as pnr
from klayout_tools import place_and_route, place_and_route_resume, sdf_export
from klayout_tools._sta_multicycle import without_script_lines
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_completeness import _COMPLETENESS_BEGIN
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _setup_success_env,
    _setup_verilog_success_env,
    _stub_openroad_success,
    _wrap_openroad_with_sdf_writer,
    _write,
    _write_clock_fixtures,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ON = "set sta_preset_clear_arcs_enabled 1"
_OFF = "set sta_preset_clear_arcs_enabled 0"
_SPEF = "*D_NET clk 0.01\n*END\n"


@pytest.mark.parametrize("export", ["request.sdf", "request.post_route_sdf"])
def test_validate_options_defaults_and_opt_in(export):
    key = export.removeprefix("request.") + "_preset_clear_arcs"
    for request in ({}, {key: None}, {key: False}):
        for enabled in (True, False):
            options = sdf_export.validate_options(request, export, enabled, ValueError)
            assert options == sdf_export.SdfExportOptions()
    options = sdf_export.validate_options({key: True}, export, True, ValueError)
    assert options == sdf_export.SdfExportOptions(None, True)


@pytest.mark.parametrize(
    "value, enabled, message",
    [
        ("yes", True, r"request\.sdf_preset_clear_arcs must be a boolean"),
        (1, True, r"request\.sdf_preset_clear_arcs must be a boolean"),
        (0, False, r"request\.sdf_preset_clear_arcs must be a boolean"),
        (True, False, r"sdf_preset_clear_arcs requires request\.sdf: true"),
    ],
)
def test_validate_options_rejects(value, enabled, message):
    with pytest.raises(ValueError, match=message):
        sdf_export.validate_options(
            {"sdf_preset_clear_arcs": value}, "request.sdf", enabled, ValueError
        )


# --------------------------------------------------------------------------- #
# `klt sta`
# --------------------------------------------------------------------------- #


def _sta_request(tmp_path, monkeypatch, **overrides) -> str:
    _write(tmp_path / "top.spef", _SPEF)
    return _setup_success_env(tmp_path, monkeypatch, spef="top.spef", **overrides)


def _sta_script(tmp_path, monkeypatch, **overrides) -> str:
    """The one generated session script of a stubbed run."""
    request_path = _sta_request(tmp_path, monkeypatch, sdf=True, **overrides)
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    scripts = _wrap_openroad_with_sdf_writer(monkeypatch)
    report = run_sta(request_path)
    assert report["sdf"]["content_hash"].startswith("sha256:")
    (script,) = scripts
    return script


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"sdf_preset_clear_arcs": True}, "requires request.sdf: true"),
        ({"sdf": False, "sdf_preset_clear_arcs": True}, "requires request.sdf: true"),
        ({"sdf": True, "sdf_preset_clear_arcs": "true"}, "must be a boolean"),
    ],
)
def test_sta_rejects_the_field_with_exit_1(
    tmp_path, monkeypatch, capsys, overrides, message
):
    request_path = _sta_request(tmp_path, monkeypatch, **overrides)

    assert main(["sta", request_path, "--format", "json"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "sdf_preset_clear_arcs" in error and message in error


def test_sta_tcl_is_unchanged_without_the_opt_in(tmp_path, monkeypatch):
    omitted = _sta_script(tmp_path, monkeypatch)
    disabled = _sta_script(tmp_path, monkeypatch, sdf_preset_clear_arcs=False)

    assert disabled == omitted
    assert "preset_clear" not in omitted


def test_sta_opt_in_moves_the_write_behind_every_report(tmp_path, monkeypatch):
    base = _sta_script(tmp_path, monkeypatch).splitlines()
    opted = _sta_script(tmp_path, monkeypatch, sdf_preset_clear_arcs=True).splitlines()

    (write,) = [line for line in base if line.startswith("write_sdf ")]
    expected = [line for line in base if line != write]
    at = expected.index(f'puts "{_COMPLETENESS_BEGIN}"')
    expected[at:at] = [_ON, write, _OFF]
    # The one change: the same command, after the last report and ahead of the
    # completeness query, which stays last (issue #2780).
    assert opted == expected
    assert not any(line.startswith("report_") for line in opted[at:])


def test_netlist_session_has_no_sdf_export(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    scripts = _wrap_openroad_with_sdf_writer(monkeypatch)

    run_sta(request_path)

    (script,) = scripts
    assert "write_sdf " not in script
    assert "sta_preset_clear_arcs_enabled" not in script


def test_multicycle_baseline_sessions_drop_the_whole_export():
    export = sdf_export.arcs_enabled(sdf_export.export_lines("/o/top.sdf"))
    lines = ["read_spef /d/top.spef", "report_tns_metric -setup", *export]

    assert without_script_lines(lines, 0) == lines[:2]


# --------------------------------------------------------------------------- #
# `klt place-and-route`
# --------------------------------------------------------------------------- #


def _spef_lines(**kwargs) -> list[str]:
    return place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
        **kwargs,
    )


def test_spef_session_opt_in_moves_the_write_behind_trailing_lines():
    export = {
        "sdf_path": "/tmp/top.sdf",
        "sdf_markers": ("/tmp/m/started", "/tmp/m/finished"),
        "trailing_lines": ["write_timing_model /tmp/top.lib"],
    }
    base = _spef_lines(**export)
    opted = _spef_lines(**export, sdf_preset_clear_arcs=True)

    block = sdf_export.export_lines(export["sdf_path"], export["sdf_markers"])
    start = base.index(block[0])
    assert base[start : start + 3] == block
    assert base[-1] == "write_timing_model /tmp/top.lib"
    assert opted == [*base[:start], *base[start + 3 :], _ON, *block, _OFF]


def test_spef_session_without_an_sdf_ignores_the_opt_in():
    assert _spef_lines(sdf_preset_clear_arcs=True) == _spef_lines()


def test_pnr_opt_in_reaches_the_spef_session(tmp_path, monkeypatch):
    request_path = pnr._setup_success_env(
        tmp_path,
        monkeypatch,
        post_route_spef=True,
        post_route_sdf=True,
        post_route_sdf_preset_clear_arcs=True,
    )
    pnr._stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    pnr._stub_merge_def_to_gds(monkeypatch)
    pnr._stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    sdf_path = report["spef_sta"]["sdf_path"]
    script = (
        tmp_path / ".klt" / "place-and-route" / "pnr_gcd_route_spef.tcl"
    ).read_text()
    lines = script.splitlines()
    on, off = lines.index(_ON), lines.index(_OFF)
    assert f"write_sdf -divider . -include_typ {sdf_path}" in lines[on:off]
    assert not any(line.startswith("report_") for line in lines[on:])


@pytest.mark.parametrize(
    "overrides, message",
    [
        (
            {"post_route_sdf_preset_clear_arcs": True},
            "requires request.post_route_sdf: true",
        ),
        (
            {"post_route_spef": True, "post_route_sdf_preset_clear_arcs": True},
            "requires request.post_route_sdf: true",
        ),
        (
            {
                "post_route_spef": True,
                "post_route_sdf": True,
                "post_route_sdf_preset_clear_arcs": "yes",
            },
            "must be a boolean",
        ),
    ],
)
def test_pnr_rejects_the_field(tmp_path, monkeypatch, overrides, message):
    request_path = pnr._setup_success_env(tmp_path, monkeypatch, **overrides)

    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)


def test_pnr_resume_treats_the_field_as_part_of_the_post_route_pass():
    """Changing it on ``--resume`` must not re-route (issue #11401)."""
    assert (
        "post_route_sdf_preset_clear_arcs"
        in place_and_route_resume._REQUEST_HASH_EXCLUDE
    )


# --------------------------------------------------------------------------- #
# The real engine
# --------------------------------------------------------------------------- #


def _setup_slack_with_arcs_reported(script: Path) -> float:
    """The session's worst setup slack when preset/clear arcs are on for its
    reports too -- what the export's ordering keeps out of the response."""
    lines = [
        line
        for line in script.read_text(encoding="utf-8").splitlines()
        if not sdf_export.is_export_line(line)
    ]
    probe = script.with_name("probe.tcl")
    probe.write_text("\n".join([_ON, *lines, "exit", ""]), encoding="utf-8")
    metrics = script.with_name("probe_metrics.json")
    subprocess.run(
        ["openroad", "-no_init", "-metrics", str(metrics), str(probe)],
        cwd=script.parent,
        capture_output=True,
        check=True,
    )
    return json.loads(metrics.read_text(encoding="utf-8"))["timing__setup__ws"]


@_LIVE_ONLY
def test_live_engine_sdf_set_reset_arcs(tmp_path):
    """Two ``dfrtp_1`` flops with a late ``rst_n``: the opt-in writes their
    ``RESET_B -> Q`` delays and moves no timing field of the response."""
    paths = _write_clock_fixtures(tmp_path)
    constraints = _propagated_constraints(
        propagated_clock=True,
        input_delays={"rst_n": {"min_ns": 1.8, "max_ns": 1.8}},
        output_delay_ns=0.1,
    )

    def run(name: str, **extra) -> tuple[dict, str]:
        request = {
            "def": paths["buffered.def"],
            "spef": paths["buffered.spef"],
            "sdf": True,
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": constraints,
            **extra,
        }
        report = run_sta(
            _write_request(tmp_path / f"{name}.json", request),
            pdk_variant="sky130A",
            work_dir=str(tmp_path / name),
        )
        (sdf,) = (tmp_path / name).glob("*.sdf")
        return report, sdf.read_text(encoding="utf-8")

    default, default_sdf = run("default")
    opted, opted_sdf = run("opted", sdf_preset_clear_arcs=True)

    arc = re.compile(r"\(IOPATH RESET_B Q \(\) \(([\d.]+):([\d.]+):([\d.]+)\)\)")
    zero, delayed = arc.findall(default_sdf), arc.findall(opted_sdf)
    assert len(zero) == len(delayed) == 2  # ff1 and ff2
    assert all(float(member) == 0 for triplet in zero for member in triplet)
    assert all(float(member) > 0 for triplet in delayed for member in triplet)

    # Everything but the file's identity and the run's own provenance.
    ignored = {"sdf", "engine_log", "engine_version", "provenance"}
    assert {k: v for k, v in opted.items() if k not in ignored} == {
        k: v for k, v in default.items() if k not in ignored
    }
    # Non-vacuity: the arcs would have changed the worst slack had a report
    # seen them.
    script = tmp_path / "opted" / "sta_buffered.tcl"
    probe_slack = _setup_slack_with_arcs_reported(script)
    assert probe_slack < default["worst_slack_ns"] - 0.1
