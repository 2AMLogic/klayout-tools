"""``klt sta`` rejects a clock port that names no port of the design
(issue #11853).

OpenSTA only warns on ``create_clock ... [get_ports <typo>]`` and leaves a
clock with no source, so the generated session checks every port clock by
exact name and direction before the first ``create_clock``. No OpenROAD is
needed here: the emitted check runs in ``tclsh`` against stubbed port
queries, and ``run_sta`` runs with a stubbed engine.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta_port_check import (
    _CLOCK_PORT_CHECK_BEGIN,
    _CLOCK_PORT_CHECK_END,
    clock_port_check_lines,
    parse_port_check_errors,
    port_check_error_message,
)
from test_post_route_sta import _setup_success_env, _setup_verilog_success_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The bit-level ports of the stubbed design.
_DESIGN = {
    "clk_i": "input",
    "clk[0]": "input",
    "clk[1]": "input",
    "pad_clk": "bidirect",
    "d": "input",
    "q": "output",
}


# -- the emitted check, executed ------------------------------------------- #


def _run_check(clock_ports: list[str]) -> subprocess.CompletedProcess[str]:
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("tclsh unavailable")
    directions = " ".join(
        f"{sta._tcl_literal(name)} {direction}" for name, direction in _DESIGN.items()
    )
    script = [
        f"set directions [dict create {directions}]",
        "proc all_inputs {} {global directions; dict keys "
        "[dict filter $directions script {n d} {expr {$d ne {output}}}]}",
        "proc all_outputs {} {global directions; dict keys "
        "[dict filter $directions value output]}",
        "proc get_full_name {port} {return $port}",
        "proc get_property {port property} "
        "{global directions; dict get $directions $port}",
        *clock_port_check_lines(clock_ports),
        "puts reached_create_clock",
    ]
    return subprocess.run(
        [tclsh], input="\n".join(script), capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "clock_ports",
    [["clk_i"], ["clk[0]"], ["clk[0]", "clk[1]"], ["pad_clk"]],
    ids=["scalar", "bus-bit", "two-bus-bits", "inout"],
)
def test_a_literal_input_port_passes_and_prints_no_block(clock_ports):
    completed = _run_check(clock_ports)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == "reached_create_clock\n"


@pytest.mark.parametrize(
    ("port", "problem"),
    [
        ("clk", "not_found"),  # a typo, and a whole bus name
        ("clk*", "not_found"),
        ("clk_?", "not_found"),
        ("CLK_I", "not_found"),
        ("q", "direction_output"),
    ],
)
def test_a_bad_clock_port_stops_the_session(port, problem):
    completed = _run_check([port])

    assert completed.returncode == sta._PORT_CHECK_EXIT_CODE, completed.stderr
    assert "reached_create_clock" not in completed.stdout
    assert parse_port_check_errors(completed.stdout) == [("clock", port, problem)]


def test_every_bad_secondary_clock_is_listed():
    completed = _run_check(["clk_i", "nope", "d", "q"])

    assert completed.returncode == sta._PORT_CHECK_EXIT_CODE, completed.stderr
    assert parse_port_check_errors(completed.stdout) == [
        ("clock", "nope", "not_found"),
        ("clock", "q", "direction_output"),
    ]


# -- the message ------------------------------------------------------------ #


def test_message_names_each_request_field_and_value():
    message = port_check_error_message(
        [("clock", "nope", "not_found"), ("clock", "q", "direction_output")],
        {
            "nope": "constraints.clocks[1].port",
            "q": "constraints.clocks[2].port",
        },
    )

    assert message.startswith("clock port rejected: ")
    assert (
        "constraints.clocks[1].port 'nope': no port with exactly this name" in message
    )
    assert "constraints.clocks[2].port 'q': port direction is 'output'" in message
    assert "constraints.generated_clocks" in message


# -- the generated sessions ------------------------------------------------- #


@pytest.mark.parametrize("mode", ["def", "verilog"])
def test_check_sits_between_design_load_and_first_clock(mode):
    session = {
        "tech_lef": "/pdk/tech.lef",
        "cell_lef": "/pdk/cells.lef",
        "liberty_path": "/pdk/lib.lib",
        "clock_port": "clk[0]",
        "clock_period_ns": 2.0,
        "clock_extras": {
            "clocks": [{"port": "clk[1]", "period_ns": 5.0}],
            "virtual_clocks": [{"name": "vclk", "period_ns": 8.0}],
            "groups": [],
        },
    }
    if mode == "def":
        lines = sta._sta_script_lines(def_path="/d/top.def", **session)
    else:
        lines = sta._sta_netlist_script_lines(
            verilog_path="/d/top.v", hdl_toplevel="top", **session
        )

    check = clock_port_check_lines(["clk[0]", "clk[1]"])
    # Four lines load a DEF session, five a netlist one.
    start = 4 if mode == "def" else 5
    assert lines[start : start + len(check)] == check
    end = start + len(check)
    assert lines[end] == sta._UNIT_PIN_LINE
    assert lines[end + 1].startswith("create_clock")
    assert "vclk" not in "\n".join(check)


# -- run_sta (stubbed engine) ----------------------------------------------- #


def _stub_rejection(monkeypatch, port: str) -> list[str]:
    """An engine whose clock check rejects ``port``; returns the scripts run."""
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="unknown \n")
        with open(cmd[-1], encoding="utf-8") as handle:
            scripts.append(handle.read())
        return fake_completed(
            returncode=sta._PORT_CHECK_EXIT_CODE,
            stdout=(
                f"{_CLOCK_PORT_CHECK_BEGIN}\nclock\t{port}\tnot_found\n"
                f"{_CLOCK_PORT_CHECK_END}\n"
            ),
        )

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


@pytest.mark.parametrize(
    "setup",
    [_setup_success_env, _setup_verilog_success_env],
    ids=["def", "verilog"],
)
@pytest.mark.parametrize(
    ("constraints", "port", "field"),
    [
        (
            {"clock_port": "clk*", "clock_period_ns": 2.0},
            "clk*",
            "constraints.clock_port",
        ),
        (
            {"clocks": [{"port": "nope", "period_ns": 2.0}]},
            "nope",
            "constraints.clocks[0].port",
        ),
        (
            {
                "clocks": [
                    {"port": "clk", "period_ns": 2.0},
                    {"port": "nope", "period_ns": 5.0},
                ]
            },
            "nope",
            "constraints.clocks[1].port",
        ),
    ],
    ids=["shorthand", "only-clocks-entry", "secondary"],
)
def test_run_sta_reports_the_field_and_value(
    tmp_path, monkeypatch, setup, constraints, port, field
):
    request_path = setup(tmp_path, monkeypatch, constraints=constraints)
    scripts = _stub_rejection(monkeypatch, port)

    with pytest.raises(sta.PostRouteStaError) as excinfo:
        sta.run_sta(request_path)

    assert f"{field} {port!r}: no port with exactly this name" in str(excinfo.value)
    assert _CLOCK_PORT_CHECK_BEGIN in scripts[0]
    assert scripts[0].index(_CLOCK_PORT_CHECK_BEGIN) < scripts[0].index("create_clock")


def test_cli_answers_with_the_error_envelope_and_no_timing(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _stub_rejection(monkeypatch, "clk")

    exit_code = main(["sta", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "sta"
    assert "constraints.clock_port 'clk'" in error["message"]
