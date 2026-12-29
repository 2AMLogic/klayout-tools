"""``klt sta`` rejects a clock port that names no port of the design
(issue #11853).

OpenSTA only warns on ``create_clock ... [get_ports <typo>]`` and leaves a
clock with no source, so the generated session checks every port clock by
exact name and direction before the first ``create_clock``. No OpenROAD is
needed here: the emitted check runs in ``tclsh`` against stubbed port
queries, and ``run_sta`` runs with a stubbed engine. The live tests run a
real OpenROAD and are skipped without one.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.sta_exempt_fixture import write_fixture
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_clock_domains as _domains
from klayout_tools import post_route_sta as sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta_port_check import (
    _CLOCK_PORT_CHECK_BEGIN,
    _CLOCK_PORT_CHECK_END,
    clock_port_check_lines,
    parse_port_check_errors,
    port_check_error_message,
)
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_success_env,
    _setup_verilog_success_env,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The bit-level ports of the stubbed design, as ``(handle, name, direction)``.
#: Two distinct objects report the name ``dup``.
_DESIGN = [
    ("p0", "clk_i", "input"),
    ("p1", "clk[0]", "input"),
    ("p2", "clk[1]", "input"),
    ("p3", "pad_clk", "bidirect"),
    ("p4", "d", "input"),
    ("p5", "q", "output"),
    ("p6", "dup", "input"),
    ("p7", "dup", "input"),
    ("p8", "clk[00]", "input"),
]


# -- the emitted check, executed ------------------------------------------- #


def _run_check(clock_ports: list[str]) -> subprocess.CompletedProcess[str]:
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("tclsh unavailable")
    ports = " ".join(
        f"{handle} {{{sta._tcl_literal(name)} {direction}}}"
        for handle, name, direction in _DESIGN
    )
    # As in OpenSTA, a bidirect port is returned by both enumerations.
    script = [
        f"set ports [dict create {ports}]",
        "proc having {directions} {global ports; set found {}; "
        "dict for {h row} $ports {if {[lindex $row 1] in $directions} "
        "{lappend found $h}}; return $found}",
        "proc all_inputs {} {having {input bidirect}}",
        "proc all_outputs {} {having {output bidirect}}",
        "proc get_full_name {port} {global ports; lindex [dict get $ports $port] 0}",
        "proc get_property {port property} "
        "{global ports; lindex [dict get $ports $port] 1}",
        # OpenSTA canonicalizes the bus index even with a distinct literal port.
        "proc get_ports {quiet name} {global ports; "
        "if {$name eq {clk[00]}} {return p1}; "
        "dict for {h row} $ports {if {[lindex $row 0] eq $name} {return $h}}}",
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
        ("dup", "matches_2"),
        ("clk[00]", "lookup_mismatch"),
        (_CLOCK_PORT_CHECK_END, "not_found"),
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


def test_message_explains_a_name_two_ports_report():
    message = port_check_error_message(
        [("clock", "dup", "matches_2")], {"dup": "constraints.clock_port"}
    )

    assert "constraints.clock_port 'dup': 2 distinct ports" in message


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
            {"clock_port": "clk_x", "clock_period_ns": 2.0},
            "clk_x",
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
        (
            {
                "clocks": [
                    {"port": "clk", "period_ns": 2.0},
                    {"port": _CLOCK_PORT_CHECK_END, "period_ns": 5.0},
                ]
            },
            _CLOCK_PORT_CHECK_END,
            "constraints.clocks[1].port",
        ),
    ],
    ids=["shorthand", "only-clocks-entry", "secondary", "end-marker-as-port"],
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


@pytest.mark.parametrize(
    "setup",
    [_setup_success_env, _setup_verilog_success_env],
    ids=["def", "verilog"],
)
@pytest.mark.parametrize(
    "port",
    [
        "clk*",
        "clk_?",
        "bad\tclock",
        "bad\nclock",
        "sp ace",
        "a\\b",
        "{clk",
        "clk}",
        '"clk',
        "-clk",
        "clk\x01",
        "clk\x80",
        "clk\x9f",
        "clk[1:0]",
    ],
)
@pytest.mark.parametrize("secondary", [False, True], ids=["primary", "secondary"])
def test_cli_rejects_unsupported_clock_names_before_running_the_engine(
    tmp_path, monkeypatch, capsys, setup, port, secondary
):
    if secondary:
        clocks = [
            {"port": "clk", "period_ns": 2.0},
            {"port": port, "period_ns": 5.0},
        ]
        constraints, field = {"clocks": clocks}, "constraints.clocks[1].port"
    else:
        constraints = {"clock_port": port, "clock_period_ns": 2.0}
        field = "constraints.clock_port"
    request_path = setup(tmp_path, monkeypatch, constraints=constraints)

    def unexpected_engine_call(cmd, **kwargs):
        pytest.fail(f"invalid clock port reached the engine: {cmd}")

    patch_openroad_run(monkeypatch, unexpected_engine_call)
    assert main(["sta", request_path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "sta"
    assert f"clock port rejected: {field} {port!r}: " in error["message"]


@pytest.mark.parametrize(
    "port", ["clk[0]", "clk[1][0]", "clk:pad[0]", "clk$1", "u.clk", "core/clk", "clk;a"]
)
def test_a_name_the_engine_reads_literally_is_kept(port):
    constraints = {"clock_port": port, "clock_period_ns": 2.0}

    assert _domains.checked_clock_port_fields(constraints) == {
        port: "constraints.clock_port"
    }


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


# -- live engine ------------------------------------------------------------ #


@_LIVE_ONLY
def test_live_engine_rejects_a_name_two_ports_report(tmp_path):
    """DEF ports ``bus[0]`` and ``bus\\[0\\]`` are two objects with one name."""
    request_path = Path(write_fixture(tmp_path, "input_name_collision"))
    request = json.loads(request_path.read_text())
    request["constraints"] = {"clock_port": "bus[0]", "clock_period_ns": 2.0}
    request_path.write_text(json.dumps(request))

    with pytest.raises(sta.PostRouteStaError) as excinfo:
        sta.run_sta(str(request_path), pdk_variant="sky130A")

    assert "constraints.clock_port 'bus[0]': 2 distinct ports" in str(excinfo.value)


@_LIVE_ONLY
def test_live_engine_counts_an_inout_clock_port_once(tmp_path):
    """Both enumerations return an inout; it is still one port."""
    netlist = tmp_path / "top.v"
    netlist.write_text(
        "module top(pad_clk, d, q);\n"
        "  inout pad_clk;\n  input d;\n  output q;\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(pad_clk), .D(d), .Q(q));\n"
        "endmodule\n"
    )
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "verilog": str(netlist),
                "hdl_toplevel": "top",
                "pdk": {
                    "cell_library": "sky130_fd_sc_hd",
                    "corner": "tt_025C_1v80",
                },
                "constraints": {"clock_port": "pad_clk", "clock_period_ns": 2.0},
            }
        )
    )

    assert sta.run_sta(str(request_path), pdk_variant="sky130A")["status"] == "ok"


@_LIVE_ONLY
@pytest.mark.parametrize("mode", ["def", "verilog"])
def test_live_engine_clocks_only_the_literal_port_or_rejects_its_alias(tmp_path, mode):
    """clk[0] and the escaped scalar clk[00] each drive a different register."""
    fixture = Path(__file__).parent / "fixtures" / "sta_clock_ports" / "bus_alias"
    design = (
        {"def": str(fixture.with_suffix(".def"))}
        if mode == "def"
        else {"verilog": str(fixture.with_suffix(".v")), "hdl_toplevel": "top"}
    )
    request_path = tmp_path / "request.json"

    def time_design(constraints):
        request_path.write_text(
            json.dumps(
                {
                    **design,
                    "pdk": {
                        "cell_library": "sky130_fd_sc_hd",
                        "corner": "tt_025C_1v80",
                    },
                    "constraints": {**constraints, "input_delay_ns": 0.1},
                }
            )
        )
        return sta.run_sta(str(request_path), pdk_variant="sky130A")

    report = time_design({"clock_port": "clk[0]", "clock_period_ns": 2})
    unclocked = report["constraint_completeness"]["unclocked_registers"]
    assert unclocked["count"] == 1
    assert unclocked["sample"] == ["ff_pad/CLK"]

    for constraints, field in (
        ({"clock_port": "clk[00]", "clock_period_ns": 2}, "constraints.clock_port"),
        (
            {
                "clocks": [
                    {"port": "clk[0]", "period_ns": 2},
                    {"port": "clk[00]", "period_ns": 3},
                ]
            },
            "constraints.clocks[1].port",
        ),
    ):
        with pytest.raises(sta.PostRouteStaError) as excinfo:
            time_design(constraints)
        assert f"{field} 'clk[00]': the engine port lookup" in str(excinfo.value)
