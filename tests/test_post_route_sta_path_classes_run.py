"""`klt sta` `path_classes` against the real engine (issue #11747): the three
cases the issue names -- input paths fail while register-to-register hold
passes, every class passes, a cut path is reachable but not timed -- plus
what the block discloses rather than drops (a clock gate and a macro that
`all_registers` omits, a register-free design), the membership rules the
docs make (a latch, an `inout` port), the def-mode session that reads a
SPEF and carries an exception, a `pdk.corners` response, and the query
removed leaving every other field unchanged. Offline coverage of the field,
the Tcl, the parser and the text output is in `test_post_route_sta_path_classes.py`.

`tests/fixtures/sta_path_classes/classes.v` holds one member of each class.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_path_classes import CLASSES, OUTSIDE
from test_post_route_sta import _LIVE_ONLY, _write, _write_request
from test_post_route_sta_reg_to_reg_run import (
    _UNLISTED_ENDPOINTS,
    _routed_def_and_spef,
    _stub_macro,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURES = Path(__file__).parent / "fixtures" / "sta_path_classes"

#: A 2 ns clock with 0.1 ns of output delay; the reset needs an arrival of
#: 0.5 ns on both bounds for its removal check to pass at this corner.
_PASSING = {
    "input_delay_ns": 0.1,
    "output_delay_ns": 0.1,
    "input_delays": {"rst_n": {"min_ns": 0.5, "max_ns": 0.5}},
}


def _live_request(tmp_path, design: dict, macros=(), pdk=None, **constraints) -> str:
    """A `report_path_classes` request for `design`, written under `tmp_path`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    return _write_request(
        tmp_path / "request.json",
        {
            **design,
            "macros": list(macros),
            "pdk": pdk or {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clock_port": "clk",
                "clock_period_ns": 2.0,
                "report_path_classes": True,
                **constraints,
            },
        },
    )


def _classes_request(tmp_path, name: str, macros=(), **constraints) -> str:
    _write(tmp_path / name, (_FIXTURES / name).read_text(encoding="utf-8"))
    return _live_request(
        tmp_path, {"verilog": name, "hdl_toplevel": "top"}, macros, **constraints
    )


def _identity(row: dict) -> tuple:
    return row["check_type"], row["startpoint"], row["endpoint"]


def _counts(block: dict, name: str, side: str = "setup") -> tuple[int, int, int]:
    """`(reachable, timed, violating)` of one class side."""
    record = block[name][side]
    return (
        record["reachable_endpoints"],
        record["timed_endpoints"],
        record["violating_endpoints"],
    )


@_LIVE_ONLY
def test_live_engine_input_paths_fail_while_register_hold_passes(tmp_path):
    """The case the issue was filed over: the input path fails setup, and
    the response says so for the input class alone while showing that
    register-to-register hold was timed and passed."""
    request_path = _classes_request(
        tmp_path,
        "classes.v",
        input_delay_ns=0.1,
        output_delay_ns=0.1,
        input_delays={
            "d_in": {"max_ns": 1.9, "min_ns": 0.5},
            "rst_n": {"min_ns": 0.5, "max_ns": 0.5},
        },
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    assert _identity(report["worst_setup_path"]) == ("setup", "d_in", "ff_a/D")
    assert _counts(block, "input_to_reg") == (1, 1, 1)
    assert block["input_to_reg"]["setup"]["worst_path"]["slack_ns"] < 0
    assert _identity(block["input_to_reg"]["setup"]["worst_path"]) == (
        "setup",
        "d_in",
        "ff_a/D",
    )
    assert _counts(block, "reg_to_reg", "hold") == (1, 1, 0)
    hold = block["reg_to_reg"]["hold"]["worst_path"]
    assert hold is not None and hold["slack_ns"] > 0
    assert _identity(hold) == ("hold", "ff_a/Q", "ff_b/D")
    # The corner total is the input class's violator and nothing else.
    assert (
        report["setup_violation_count"]
        == 1
        == sum(
            block[name]["setup"]["violating_endpoints"] for name in (*CLASSES, OUTSIDE)
        )
    )
    assert report["hold_violation_count"] == 0


@_LIVE_ONLY
def test_live_engine_every_class_passes_with_a_worst_path(tmp_path):
    request_path = _classes_request(tmp_path, "classes.v", **_PASSING)

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    assert (report["setup_violation_count"], report["hold_violation_count"]) == (0, 0)
    for name, worst in (
        ("reg_to_reg", ("setup", "ff_a/Q", "ff_b/D")),
        ("input_to_reg", ("setup", "d_in", "ff_a/D")),
        ("input_to_async", ("recovery", "rst_n", "ff_b/RESET_B")),
        ("reg_to_output", ("output_setup", "ff_b/Q", "q")),
    ):
        for side in ("setup", "hold"):
            assert _counts(block, name, side) == (1, 1, 0), (name, side)
            row = block[name][side]["worst_path"]
            assert row is not None and row["slack_ns"] > 0, (name, side)
        assert _identity(block[name]["setup"]["worst_path"]) == worst
        # A class with no members is distinguishable from a failed query:
        # the complement timed nothing and says so with zeros under `ok`.
    assert block[OUTSIDE] == {
        "setup": {"timed_endpoints": 0, "violating_endpoints": 0, "worst_path": None},
        "hold": {"timed_endpoints": 0, "violating_endpoints": 0, "worst_path": None},
    }
    # The rows are path records: the register nets resolve through them.
    reg = block["reg_to_reg"]["setup"]["worst_path"]
    assert (reg["startpoint_register_net"], reg["endpoint_register_net"]) == ("n1", "q")
    async_row = block["input_to_async"]["hold"]["worst_path"]
    assert (
        async_row["startpoint_register_net"],
        async_row["endpoint_register_net"],
    ) == (
        None,
        "q",
    )


@_LIVE_ONLY
def test_live_engine_cut_path_is_reachable_but_not_timed(tmp_path):
    """`false_path_from` removes the input path from timing but not from
    the structure, so the input class shows fewer timed than reachable
    endpoints, and its worst path is the explicit empty value."""
    request_path = _classes_request(
        tmp_path, "classes.v", false_path_from=["d_in"], **_PASSING
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert block["status"] == "ok"
    assert _counts(block, "input_to_reg") == (1, 0, 0)
    assert _counts(block, "input_to_reg", "hold") == (1, 0, 0)
    assert block["input_to_reg"] == {
        "setup": {
            "reachable_endpoints": 1,
            "timed_endpoints": 0,
            "violating_endpoints": 0,
            "worst_path": None,
        },
        "hold": {
            "reachable_endpoints": 1,
            "timed_endpoints": 0,
            "violating_endpoints": 0,
            "worst_path": None,
        },
    }
    # Nothing else moved: the other classes still time their one endpoint,
    # and the complement still times nothing.
    for name in ("reg_to_reg", "input_to_async", "reg_to_output"):
        assert block[name]["setup"]["timed_endpoints"] == 1, name
    assert block[OUTSIDE]["setup"]["timed_endpoints"] == 0


@_LIVE_ONLY
def test_live_engine_outside_classes_discloses_what_the_classes_omit(tmp_path):
    """Every path `ff1` launches ends at an instance `all_registers` does
    not list, so the four classes time nothing while the session's worst
    setup path fails. The complement carries it, with its worst path."""
    directory = tmp_path / "gates"
    directory.mkdir()
    macros = [_stub_macro(directory, "toy_in", setup_ns=1.9, clocked_output=False)]
    _write(directory / "top.v", _UNLISTED_ENDPOINTS.replace("{extra}", ""))
    request_path = _live_request(
        directory, {"verilog": "top.v", "hdl_toplevel": "top"}, macros
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    assert _counts(block, "reg_to_reg", "setup") == (0, 0, 0)
    assert _counts(block, "reg_to_reg", "hold") == (0, 0, 0)
    outside = block[OUTSIDE]
    # `u_in/D` (a macro with only a setup arc), `u_icg/GATE` (a clock gate)
    # and `u_and/B` (an inferred clock-gating check).
    assert (
        outside["setup"]["timed_endpoints"],
        outside["setup"]["violating_endpoints"],
    ) == (3, 1)
    assert _identity(outside["setup"]["worst_path"]) == ("setup", "ff1/Q", "u_in/D")
    assert (
        outside["setup"]["worst_path"]["slack_ns"]
        == report["worst_setup_path"]["slack_ns"]
    )
    # The same three endpoints on the hold side, where the inferred
    # clock-gating check on the AND's data input fails.
    assert (
        outside["hold"]["timed_endpoints"],
        outside["hold"]["violating_endpoints"],
    ) == (3, 1)
    assert _identity(outside["hold"]["worst_path"]) == (
        "clock_gating_hold",
        "ff1/Q",
        "u_and/B",
    )
    assert outside["hold"]["worst_path"]["slack_ns"] < 0
    # Both of the session's violators are outside the four classes.
    assert (report["setup_violation_count"], report["hold_violation_count"]) == (1, 1)


@_LIVE_ONLY
def test_live_engine_register_free_design_is_empty_not_failed(tmp_path):
    """No register, no member of any class: four zeroed classes under
    `status: "ok"`, and the one input-to-output path is the complement's."""
    _write(
        tmp_path / "comb.v",
        "module top (input clk, a, output y);\n"
        "  wire n;\n"
        "  sky130_fd_sc_hd__inv_1 i0 (.A(a), .Y(n));\n"
        "  sky130_fd_sc_hd__buf_1 b0 (.A(n), .X(y));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "comb.v", "hdl_toplevel": "top"},
        input_delay_ns=0.1,
        output_delay_ns=0.1,
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    for name in CLASSES:
        for side in ("setup", "hold"):
            assert _counts(block, name, side) == (0, 0, 0)
            assert block[name][side]["worst_path"] is None
    assert _identity(block[OUTSIDE]["setup"]["worst_path"]) == (
        "output_setup",
        "a",
        "y",
    )
    assert block[OUTSIDE]["setup"]["timed_endpoints"] == 1


@_LIVE_ONLY
def test_live_engine_latch_and_inout_membership(tmp_path):
    """A latch is a register: its data pin is an input-class capture under
    `latch_setup`, and its output launches the register class. An `inout`
    port launches the input class and captures the output class."""
    latch = tmp_path / "latch"
    latch.mkdir()
    _write(
        latch / "latch.v",
        "module top (input clk, lat_in, output q);\n"
        "  wire latq;\n"
        "  sky130_fd_sc_hd__dlxtp_1 lat (.GATE(clk), .D(lat_in), .Q(latq));\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(latq), .Q(q));\n"
        "endmodule\n",
    )
    latch_report = run_sta(
        _live_request(
            latch,
            {"verilog": "latch.v", "hdl_toplevel": "top"},
            input_delay_ns=0.1,
            output_delay_ns=0.1,
        ),
        pdk_variant="sky130A",
    )
    latch_block = latch_report["path_classes"]
    assert latch_block["status"] == "ok"
    assert _identity(latch_block["input_to_reg"]["setup"]["worst_path"]) == (
        "latch_setup",
        "lat_in",
        "lat/D",
    )
    assert _counts(latch_block, "input_to_reg") == (1, 1, 0)
    assert _identity(latch_block["reg_to_reg"]["setup"]["worst_path"]) == (
        "setup",
        "lat/Q",
        "ff/D",
    )
    assert latch_block[OUTSIDE]["setup"]["timed_endpoints"] == 0

    inout = tmp_path / "inout"
    inout.mkdir()
    _write(
        inout / "inout.v",
        "module top (input clk, d_in, inout pad, output q, io_q);\n"
        "  wire n1, pad_out;\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff1 (.CLK(clk), .D(d_in), .Q(n1));\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff2 (.CLK(clk), .D(pad), .Q(q));\n"
        "  sky130_fd_sc_hd__buf_1 b0 (.A(pad), .X(io_q));\n"
        "  sky130_fd_sc_hd__inv_1 i0 (.A(n1), .Y(pad_out));\n"
        "  sky130_fd_sc_hd__ebufn_4 e0 (.A(pad_out), .Z(pad));\n"
        "endmodule\n",
    )
    inout_report = run_sta(
        _live_request(
            inout,
            {"verilog": "inout.v", "hdl_toplevel": "top"},
            input_delay_ns=0.1,
            output_delay_ns=0.1,
        ),
        pdk_variant="sky130A",
    )
    inout_block = inout_report["path_classes"]
    assert inout_block["status"] == "ok"
    # `pad` and `d_in` both launch into a register: two input-class endpoints.
    assert _counts(inout_block, "input_to_reg") == (2, 2, 0)
    assert _identity(inout_block["input_to_reg"]["setup"]["worst_path"]) == (
        "setup",
        "pad",
        "ff2/D",
    )
    # `q`, `io_q` and the `inout` port itself are output-class captures.
    assert _counts(inout_block, "reg_to_output") == (3, 3, 0)
    assert inout_block["reg_to_output"]["setup"]["timed_endpoints"] == 3


@_LIVE_ONLY
def test_live_engine_path_classes_are_the_annotated_session_with_its_exceptions(
    tmp_path,
):
    """def mode: the rows come from the main session, so they carry the
    SPEF's parasitics and the exceptions the request declared, on the
    single-corner response and on every `corners[]` entry."""
    def_path, spef_path = _routed_def_and_spef(tmp_path)
    routed = {"def": def_path, "spef": spef_path}

    def run(subdir: str, design: dict, pdk=None, **constraints) -> dict:
        request = _live_request(
            tmp_path / subdir, design, pdk=pdk, output_delay_ns=0.1, **constraints
        )
        return run_sta(request, pdk_variant="sky130A")

    plain = run("plain", routed)
    unannotated = run("bare", {"def": def_path})
    relaxed = run(
        "multicycle",
        routed,
        multicycle_paths=[{"from": "ff_a", "to": "ff_b", "setup": 2, "hold": 1}],
    )
    corners = run(
        "corners",
        routed,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corners": ["tt_025C_1v80", "ss_100C_1v60"],
        },
    )

    def reg_setup(report: dict) -> dict:
        return report["path_classes"]["reg_to_reg"]["setup"]

    assert _identity(reg_setup(plain)["worst_path"]) == ("setup", "ff_a/Q", "ff_b/D")
    assert reg_setup(plain)["timed_endpoints"] == 1
    # The path is also the session's worst data setup path, measured once.
    assert reg_setup(plain)["worst_path"]["slack_ns"] == next(
        row["slack_ns"]
        for row in plain["worst_paths_by_group"]["setup"]
        if row["check_type"] == "setup"
    )
    # The SPEF moved the timing, and the row follows it.
    assert plain["spef_annotation"]["delay_changed"] is True
    assert (
        reg_setup(plain)["worst_path"]["slack_ns"]
        < reg_setup(unannotated)["worst_path"]["slack_ns"]
    )
    # The multicycle exception reached the query: the setup check gets one
    # more cycle, and the hold check, at its default, stays where it was.
    assert reg_setup(relaxed)["worst_path"]["slack_ns"] == pytest.approx(
        reg_setup(plain)["worst_path"]["slack_ns"] + 2.0, abs=1e-4
    )
    assert (
        relaxed["path_classes"]["reg_to_reg"]["hold"]
        == plain["path_classes"]["reg_to_reg"]["hold"]
    )
    # A `pdk.corners` response carries the block on every entry.
    assert "path_classes" not in corners
    assert [entry["corner"] for entry in corners["corners"]] == [
        "tt_025C_1v80",
        "ss_100C_1v60",
    ]
    for entry in corners["corners"]:
        assert entry["path_classes"]["status"] == "ok"
        assert _identity(
            entry["path_classes"]["reg_to_reg"]["setup"]["worst_path"]
        ) == (
            "setup",
            "ff_a/Q",
            "ff_b/D",
        )
    assert corners["corners"][0]["path_classes"] == plain["path_classes"]


@_LIVE_ONLY
def test_live_engine_path_classes_change_no_other_field(tmp_path, monkeypatch):
    request_path = _classes_request(tmp_path, "classes.v", **_PASSING)
    with_query = run_sta(request_path, pdk_variant="sky130A")
    monkeypatch.setattr(post_route_sta, "_path_class_lines", lambda enabled: [])

    without = run_sta(request_path, pdk_variant="sky130A")

    assert without["path_classes"]["status"] == "unavailable"
    # `engine_log` describes the script, which differs. `engine_version` is a
    # separate probe that reads `None` when it times out on a loaded host.
    volatile = {"engine_log", "engine_version", "provenance", "path_classes"}
    for key in with_query.keys() - volatile:
        assert with_query[key] == without[key], key
