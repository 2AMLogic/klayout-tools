"""`klt sta` `reg_to_reg` against the real engine (issue #10955): the three
cases the issue names, the same request with the query removed, a design
without a register, and the def-mode session that reads a SPEF and carries
an exception. Offline coverage of the field, the Tcl, the parser and the
text output is in `test_post_route_sta_reg_to_reg.py`.

`tests/fixtures/sta_reg_to_reg/` holds the two netlists and the stub hard
macro they instantiate, whose Liberty has a clocked output arc and a setup
arc on its input.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURES = Path(__file__).parent / "fixtures" / "sta_reg_to_reg"

#: The stub hard macro `reg_to_reg.v` instantiates, timed as a register.
_MACRO = [
    {
        "cell": "toy_reg",
        "lef": str(_FIXTURES / "toy_reg.lef"),
        "lib": {"tt_025C_1v80": str(_FIXTURES / "toy_reg.lib")},
    }
]


def _live_request(tmp_path, design: dict, macros=(), **constraints) -> str:
    """A `report_reg_to_reg` request for `design`, written under `tmp_path`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    return _write_request(
        tmp_path / "request.json",
        {
            **design,
            "macros": list(macros),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clock_port": "clk",
                "clock_period_ns": 2.0,
                "input_delay_ns": 0.1,
                "report_reg_to_reg": True,
                **constraints,
            },
        },
    )


def _netlist_request(tmp_path, name: str, macros=(), **constraints) -> str:
    _write(tmp_path / name, (_FIXTURES / name).read_text(encoding="utf-8"))
    return _live_request(
        tmp_path, {"verilog": name, "hdl_toplevel": "top"}, macros, **constraints
    )


def _identity(row: dict) -> tuple:
    return row["check_type"], row["startpoint"], row["endpoint"]


@_LIVE_ONLY
def test_live_engine_reg_to_reg_skips_port_paths_and_keeps_registers(tmp_path):
    """The three cases the issue names. A port path is the session's worst
    setup path and is worse than every path between registers; a hard macro
    that is a register to the engine is an endpoint; an asynchronous reset
    that a register launches is a row of its own, while one a port launches
    is absent."""
    request_path = _netlist_request(
        tmp_path, "reg_to_reg.v", _MACRO, input_delays={"slow_in": {"max_ns": 1.6}}
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    reg = report["reg_to_reg"]
    assert (reg["status"], reg["reason"]) == ("ok", None)
    assert _identity(report["worst_setup_path"]) == ("setup", "slow_in", "ff3/D")
    # A register pin is named `<instance>/<pin>`; a port has no slash.
    for row in reg["setup"] + reg["hold"]:
        assert "/" in row["startpoint"] and "/" in row["endpoint"], row
    assert all(
        row["slack_ns"] > report["worst_setup_path"]["slack_ns"] for row in reg["setup"]
    )
    assert sorted(map(_identity, reg["setup"])) == [
        ("recovery", "ff5/Q", "ff_rst/RESET_B"),
        ("setup", "ff2/Q", "u_mac/D"),
    ]
    assert sorted(map(_identity, reg["hold"])) == [
        ("hold", "ff2/Q", "u_mac/D"),
        ("removal", "ff5/Q", "ff_rst/RESET_B"),
    ]
    for side in ("setup", "hold"):
        slacks = [row["slack_ns"] for row in reg[side]]
        assert slacks == sorted(slacks)
    # The macro is a register to the engine, so the register-net fields
    # resolve through it.
    data_setup = next(row for row in reg["setup"] if row["check_type"] == "setup")
    assert (
        data_setup["startpoint_register_net"],
        data_setup["endpoint_register_net"],
    ) == ("n2", "mac_q")
    # One session: the reset network's row is the global row of that path.
    recovery = next(row for row in reg["setup"] if row["check_type"] == "recovery")
    global_recovery = next(
        row
        for row in report["worst_paths_by_group"]["setup"]
        if row["check_type"] == "recovery"
    )
    assert (_identity(recovery), recovery["slack_ns"]) == (
        _identity(global_recovery),
        global_recovery["slack_ns"],
    )


@_LIVE_ONLY
def test_live_engine_reg_to_reg_changes_no_other_field(tmp_path, monkeypatch):
    request_path = _netlist_request(tmp_path, "reg_to_reg.v", _MACRO)
    with_query = run_sta(request_path, pdk_variant="sky130A")
    monkeypatch.setattr(post_route_sta, "_reg_to_reg_lines", lambda enabled: [])

    without = run_sta(request_path, pdk_variant="sky130A")

    assert without["reg_to_reg"]["status"] == "unavailable"
    # `engine_log` describes the script, which differs. `engine_version` is a
    # separate probe that reads `None` when it times out on a loaded host.
    volatile = {"engine_log", "engine_version", "provenance", "reg_to_reg"}
    for key in with_query.keys() - volatile:
        assert with_query[key] == without[key], key


@_LIVE_ONLY
def test_live_engine_reg_to_reg_without_a_register_is_two_empty_lists(tmp_path):
    """The engine refuses an empty `-from`/`-to`. A combinational design is
    still a design with no register-to-register path, not a failed query."""
    _write(
        tmp_path / "comb.v",
        "module top (input clk, a, output y);\n"
        "  sky130_fd_sc_hd__inv_1 i0 (.A(a), .Y(y));\n"
        "endmodule\n",
    )
    request_path = _live_request(tmp_path, {"verilog": "comb.v", "hdl_toplevel": "top"})

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["reg_to_reg"] == {
        "status": "ok",
        "reason": None,
        "setup": [],
        "hold": [],
    }


def _routed_def_and_spef(tmp_path) -> tuple[str, str]:
    """`chain.v` placed and routed by the engine, with the parasitics it
    extracted: the def-mode inputs `klt sta` annotates through `read_spef`."""
    liberty_path, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    tech_lef, cell_lef = post_route_sta._resolve_lef("sky130_fd_sc_hd", pdk_info)
    def_path, spef_path = tmp_path / "chain.def", tmp_path / "chain.spef"
    script = _write(
        tmp_path / "build.tcl",
        "\n".join(
            [
                f"read_liberty {liberty_path}",
                f"read_lef {tech_lef}",
                f"read_lef {cell_lef}",
                f"read_verilog {_FIXTURES / 'chain.v'}",
                "link_design top",
                "initialize_floorplan -die_area {0 0 100 100} "
                "-core_area {5 5 95 95} -site unithd",
                "make_tracks",
                "place_pins -hor_layers met3 -ver_layers met2",
                "global_placement -density 0.3",
                "detailed_placement",
                "set_routing_layers -signal met1-met5",
                "global_route",
                "detailed_route",
                f"write_def {def_path}",
                "extract_parasitics -version 2.0 -lef_rc",
                f"write_spef {spef_path}",
            ]
        )
        + "\n",
    )
    completed = post_route_sta.run_openroad(
        script, str(tmp_path / "build.json"), error_cls=PostRouteStaError
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return str(def_path), str(spef_path)


@_LIVE_ONLY
def test_live_engine_reg_to_reg_is_the_annotated_session_with_its_exceptions(
    tmp_path,
):
    """def mode: the rows come from the main session, so they carry the
    SPEF's parasitics and the exceptions the request declared."""
    def_path, spef_path = _routed_def_and_spef(tmp_path)
    routed = {"def": def_path, "spef": spef_path}

    def run(subdir: str, design: dict, **constraints) -> dict:
        request = _live_request(tmp_path / subdir, design, **constraints)
        return run_sta(request, pdk_variant="sky130A")

    plain = run("plain", routed)
    unannotated = run("bare", {"def": def_path})
    relaxed = run(
        "multicycle",
        routed,
        multicycle_paths=[{"from": "ff_a", "to": "ff_b", "setup": 2, "hold": 1}],
    )

    setup = plain["reg_to_reg"]["setup"]
    assert [_identity(row) for row in setup] == [("setup", "ff_a/Q", "ff_b/D")]
    # The path is also the session's worst data setup path, measured once:
    # the global row of that path carries the same slack.
    assert setup == [
        row
        for row in plain["worst_paths_by_group"]["setup"]
        if row["check_type"] == "setup"
    ]
    # The SPEF moved the timing, and the row follows it.
    assert plain["spef_annotation"]["delay_changed"] is True
    assert setup[0]["slack_ns"] < unannotated["reg_to_reg"]["setup"][0]["slack_ns"]
    # The multicycle exception reached the query: the setup check gets one
    # more cycle, and the hold check, at its default, stays where it was.
    assert relaxed["reg_to_reg"]["setup"][0]["slack_ns"] == pytest.approx(
        setup[0]["slack_ns"] + 2.0, abs=1e-4
    )
    assert relaxed["reg_to_reg"]["hold"] == plain["reg_to_reg"]["hold"]
