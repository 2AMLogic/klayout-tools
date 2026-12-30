"""``net_electrical`` through ``run_sta`` and the ``klt sta`` CLI (issue #11998).

The record blocks are those of ``test_post_route_sta_net_electrical.py``.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_net_electrical_text import print_net_electrical
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _make_pdk_install,
    _setup_success_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
)
from test_post_route_sta_net_electrical import (
    _BLOCK,
    _SELECTIONS,
    _one,
    _pin,
    _results,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _append_block(monkeypatch) -> None:
    """Make every stubbed engine run also print the captured record block."""
    inner = post_route_sta.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if completed.stdout and post_route_sta._WORST_PATHS_BEGIN in completed.stdout:
            completed.stdout += _BLOCK
        return completed

    patch_openroad_run(monkeypatch, run)


def _boundary_request(tmp_path, monkeypatch, pdk=None, **constraints) -> str:
    overrides = {"pdk": pdk} if pdk else {}
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={"clock_port": "clk", "clock_period_ns": 2.0, **constraints},
        **overrides,
    )
    return request_path


def test_run_sta_single_corner_response(tmp_path, monkeypatch):
    request_path = _boundary_request(tmp_path, monkeypatch, report_nets=_SELECTIONS)
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_block(monkeypatch)

    report = run_sta(request_path)

    assert "proc klt_net_measure" in scripts[0]
    assert report["net_electrical"] == _results()


def test_run_sta_every_corner_entry_carries_the_results(tmp_path, monkeypatch):
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    request_path = _boundary_request(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": corners},
        report_nets=_SELECTIONS,
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
    _stub_openroad_capture(
        monkeypatch, {name: "boundary_tt_025C_1v80" for name in corners}
    )
    _append_block(monkeypatch)

    report = run_sta(request_path)

    assert "net_electrical" not in report
    assert [c["net_electrical"] for c in report["corners"]] == [_results()] * 2


def test_run_sta_omitted_field_adds_no_key(tmp_path, monkeypatch):
    request_path = _boundary_request(tmp_path, monkeypatch)
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})

    report = run_sta(request_path)

    assert "net_electrical" not in report
    assert "klt_net_" not in scripts[0]


@pytest.mark.parametrize("value", [[{"net": "n"}], [], None])
def test_run_sta_rejects_the_key_in_def_mode(tmp_path, monkeypatch, value):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "report_nets": value,
        },
    )

    with pytest.raises(PostRouteStaError, match="report_nets is supported only with"):
        run_sta(request_path)


def test_cli_text_output_renders_the_block(tmp_path, monkeypatch, capsys):
    request_path = _boundary_request(tmp_path, monkeypatch, report_nets=_SELECTIONS)
    _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_block(monkeypatch)

    assert main(["sta", request_path, "--format", "text"]) == 0

    out = capsys.readouterr().out
    assert (
        "net_electrical[0] net=ctrl_a: driver=u_a/X net=ctrl_a loads=10 "
        "capacitance_pf=0.34999" in out
    )
    assert "worst_rise_slew: 4.01425 ns at load_a0/A" in out
    assert "u_a/X: value=0.34999 limit=0.13002 pF" in out
    assert "net_electrical[3] net=clk_b: driver=u_cb/X" in out
    assert "worst_fall_slew: ideal_clock" in out
    assert "max_capacitance: not_checked (checked=0, unlimited=0, skipped=1)" in out
    assert "net_electrical[6] net=nope: not_found" in out


def test_text_output_marks_unavailable_measurements(capsys):
    result = _one(("net", "n"), _pin("u/X", driver="1"), ("table", "cap"))

    print_net_electrical([result], indent="")

    out = capsys.readouterr().out
    assert "capacitance_pf=unavailable" in out
    assert "max_transition: unavailable" in out
