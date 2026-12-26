"""Offline tests for ``klt sta`` deriving an input delay from an output's
arrival after parasitic annotation (issues #10952 and #10956).

Exercises request validation, Tcl session order, corner responses, engine
errors, ``sdc_check`` and text output. See the real-engine checks in
``tests/test_post_route_sta_derived_input_delay_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_derived_input_delay as derived
from klayout_tools._sta_multicycle import multicycle_session_lines
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_selected_paths import (
    SELECTED_PATHS_BEGIN,
    validate_report_paths,
)
from test_post_route_sta import (
    _MULTI_CORNER_METRICS,
    _STA_METRICS,
    _setup_multi_corner_env,
    _setup_success_env,
    _sta_script_text,
    _stub_openroad_success,
)
from test_sdc_check import _block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DERIVED = {"after_port": "d_out", "delay_ns": 0.25}
_CONSTRAINTS = {
    "clock_port": "clk",
    "clock_period_ns": 2.0,
    "input_delays": {"d_in": dict(_DERIVED)},
}
_ROW = "DERIVED\td_in\td_out\t0.25\tclk\t0.1\t0.6"


# -- request validation (pure Python, before any engine runs) -------------- #


def test_derived_entry_keeps_after_port_delay_and_optional_clock():
    inputs, outputs = post_route_sta._validate_port_delay_maps(
        {
            "input_delays": {
                "d_in": dict(_DERIVED),
                "b[0]": {
                    **_DERIVED,
                    "after_port": "q[1]",
                    "clock": "dqs",
                    "delay_ns": -0.5,
                },
                "a": {"max_ns": 0.1},
            }
        },
        "clk",
        {"clk", "dqs"},
    )
    assert outputs is None
    assert inputs == {
        "d_in": {"after_port": "d_out", "delay_ns": 0.25},
        "b[0]": {
            "after_port": "q[1]",
            "delay_ns": -0.5,
            "clock": "dqs",
        },
        "a": {"max_ns": 0.1},
    }


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"after_port": "d_out"}, "delay_ns is required with 'after_port'"),
        ({"after_port": "d_out", "delay_ns": True}, "delay_ns must be a finite number"),
        ({"after_port": "d_out", "delay_ns": "0.3"}, "must be a finite number"),
        ({"after_port": "d_out", "delay_ns": None}, "must be a finite number"),
        ({"after_port": "d_out", "delay_ns": float("inf")}, "must be a finite number"),
        ({"after_port": "d_out", "delay_ns": 0.3, "min_ns": 0.1}, "must not also give"),
        ({"after_port": "d_out", "delay_ns": 0.3, "max_ns": 0.1}, "must not also give"),
        ({"delay_ns": 0.3}, "is only valid together with 'after_port'"),
        (
            {"delay_ns": 0.3, "min_ns": 0.1},
            "is only valid together with 'after_port'",
        ),
        ({"after_port": "", "delay_ns": 0.3}, "non-empty port name"),
        ({"after_port": " d_out", "delay_ns": 0.3}, "leading/trailing whitespace"),
        ({"after_port": "d\nout", "delay_ns": 0.3}, "control character"),
        ({"after_port": 5, "delay_ns": 0.3}, "non-empty port name"),
        ({"after_port": "d_out", "delay_ns": 0.3, "extra": 1}, "unknown key"),
        ({"after_port": "d_out", "delay_ns": 0.3, "clock": "nope"}, "not a declared"),
    ],
)
def test_derived_entry_rejections_name_the_entry(entry, message):
    with pytest.raises(PostRouteStaError, match=message) as exc:
        post_route_sta._validate_port_delay_maps(
            {"input_delays": {"d_in": entry}}, "clk"
        )
    assert "request.constraints.input_delays['d_in']" in str(exc.value)


def test_run_sta_derived_validation_precedes_engine(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={**_CONSTRAINTS, "input_delays": {"d_in": {"after_port": "d_out"}}},
    )
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    with pytest.raises(PostRouteStaError, match="delay_ns is required"):
        run_sta(request_path)
    assert calls == []


# -- emitted Tcl ------------------------------------------------------------- #


def test_lines_empty_without_a_derived_entry():
    assert derived.lines((None, None, None), "clk") == []
    assert derived.lines(({"a": {"min_ns": 0.1}}, 1.0, None), "clk") == []
    assert (
        derived.lines(({"a": {"clock": "clk", "max_ns": 0.1}}, None, None), "clk") == []
    )


def test_lines_carry_each_entry_as_data():
    entries = {
        "d_in": dict(_DERIVED),
        "b[0]": {**_DERIVED, "after_port": "q[1]", "clock": "dqs", "delay_ns": -0.5},
    }
    text = "\n".join(derived.lines((entries, None, None), "clk"))
    assert (
        "set klt_derived [list [list d_in d_out 0.25 clk] "
        r"[list b\[0\] q\[1\] -0.5 dqs]]" in text
    )
    # The two applied commands, exactly: each bound on its own side, both
    # carrying both latency flags, measured from the clock's rising edge.
    flags = "-source_latency_included -network_latency_included $klt_obj"
    for side in ("min", "max"):
        assert (
            f"    set_input_delay -{side} $klt_{side} -clock $klt_want {flags}\n"
            in text
        )
        assert (
            f"    set klt_{side} [expr {{$klt_derived_bound($klt_port,{side}) "
            "- $klt_rise + $klt_delay}]\n" in text
        )
    assert "set klt_derived_outputs [list ]" in text
    assert f'puts "{derived.DERIVED_BEGIN}"' in text
    assert text.count(f'puts "{derived.DERIVED_END}"') == 2
    assert "exit 3" in text
    assert "dict get $klt_ports_by_name" in text and "get_ports" not in text
    # Neither a false path nor a clock named ``unclocked`` can mislead these.
    assert "get_fanin -to $klt_derived_after($klt_port) -flat -startpoints_only" in text
    assert "get_property $klt_pe startpoint_clock" in text


def _script(**session) -> str:
    base = dict(
        tech_lef="t.lef",
        cell_lef="c.lef",
        liberty_path="l.lib",
        clock_port="clk",
        clock_period_ns=2.0,
    )
    return "\n".join(
        post_route_sta._sta_script_lines(def_path="top.def", **{**base, **session})
    )


@pytest.mark.parametrize(
    ("scalar", "outputs", "rows"),
    [
        (1.5, None, "[list d_out {} 1.5 clk]"),
        (
            1.5,
            {"d_out": {"min_ns": 0.1, "max_ns": 0.9, "clock": "ext"}},
            "[list d_out -min 0.1 ext] [list d_out -max 0.9 ext]",
        ),
        (None, {"d_out": {"max_ns": 0.9}}, "[list d_out -max 0.9 clk]"),
        (1.5, {"other": {"max_ns": 0.9}}, "[list d_out {} 1.5 clk]"),
        (None, {"other": {"max_ns": 0.9}}, ""),
    ],
)
def test_the_output_delays_to_lift_are_spelled_as_applied(scalar, outputs, rows):
    """Two entries follow one output, which is lifted and restored once."""
    entries = {"a": dict(_DERIVED), "b": dict(_DERIVED)}
    lines = derived.lines((entries, scalar, outputs), "clk")
    assert f"set klt_derived_outputs [list {rows}]" in lines


def test_output_delays_are_lifted_for_the_measurement_and_restored():
    text = _script(output_delay_ns=1.0, input_delays={"d_in": dict(_DERIVED)})
    applied = text.index("set_output_delay 1.0 -clock clk")
    lifted = text.index("unset_output_delay -clock $klt_clock")
    measured = text.index("find_timing_paths", lifted)
    restored = text.index("set_output_delay {*}$klt_flag $klt_value -clock")
    assert applied < lifted < measured < restored
    assert restored < text.index("report_worst_slack_metric -setup")
    assert "find_timing_paths" not in text[applied:lifted]


def test_block_follows_read_spef_and_precedes_every_report():
    selected_paths = validate_report_paths(
        {"report_paths": [{"from_port": "d_in", "to": "u_ff"}]}
    )
    text = _script(
        spef_path="top.spef",
        input_delays={"d_in": dict(_DERIVED)},
        selected_paths=selected_paths,
    )
    assert (
        text.index("set klt_spath_errors {}")
        < text.index("read_spef ")
        < text.index(derived.DERIVED_BEGIN)
        < text.index(derived.DERIVED_END)
        < text.index("report_worst_slack_metric -setup")
        < text.index(SELECTED_PATHS_BEGIN)
    )


def _multicycle_lines() -> list[str]:
    entries = post_route_sta._validate_multicycle_paths(
        {"multicycle_paths": [{"from": "a", "to": "b", "setup": 2, "hold": 1}]}
    )
    return post_route_sta._multicycle_lines(entries)


@pytest.mark.parametrize("spef", [None, "top.spef"])
def test_block_precedes_the_multicycle_measurement(spef):
    text = _script(
        spef_path=spef,
        multicycle_lines=_multicycle_lines(),
        input_delays={"d_in": dict(_DERIVED)},
    )
    assert text.index(derived.DERIVED_END) < text.index(
        'puts "===KLT_STA_MCP_BEGIN==="'
    )


def test_session_without_a_derived_entry_keeps_the_multicycle_arrangement():
    mcp = _multicycle_lines()
    for parasitics in ([], ["read_spef top.spef"], ["set_wire_load_mode top"]):
        plain = multicycle_session_lines(mcp, parasitics)
        assert derived.session(mcp, parasitics, (None, 1.0, None), "clk") == plain
        literal = ({"a": {"max_ns": 0.1}}, None, None)
        assert derived.session(None, parasitics, literal, "clk") == parasitics


def test_block_follows_the_wire_load_lines_in_verilog_mode():
    text = "\n".join(
        post_route_sta._sta_netlist_script_lines(
            verilog_path="top.v",
            hdl_toplevel="top",
            wire_load_model="wl",
            wire_load_mode="top",
            tech_lef="t.lef",
            cell_lef="c.lef",
            liberty_path="l.lib",
            clock_port="clk",
            clock_period_ns=2.0,
            input_delays={"d_in": dict(_DERIVED)},
        )
    )
    assert text.index("set_wire_load_model") < text.index(derived.DERIVED_BEGIN)


@pytest.mark.parametrize(
    "input_delays",
    [None, {"a": {"max_ns": 0.1}}, {"a": {"min_ns": 0.1, "clock": "clk"}}],
)
def test_script_without_after_port_carries_no_derived_marker(input_delays):
    assert derived.DERIVED_BEGIN not in _script(input_delays=input_delays)
    assert "klt_derived" not in _script(input_delays=input_delays)


# -- stubbed engine: the response and the in-session rejections ------------ #


def _stub_derived(monkeypatch, rows=None, *, errors=(), code=0):
    """Answer every session with the derived rows a real one would print.

    Without ``rows`` the stub scales ``_ROW``'s bounds by the session's
    corner, so a multi-corner response carries different applied values."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        script = Path(cmd[5]).read_text(encoding="utf-8")
        corner = next((c for c in _MULTI_CORNER_METRICS if f"__{c}.lib" in script), "")
        metrics = {**_STA_METRICS, **_MULTI_CORNER_METRICS.get(corner, {})}
        with open(cmd[4], "w", encoding="utf-8") as handle:
            json.dump(metrics, handle)
        scale = {"": 1.0, "tt_025C_1v80": 1.0, "ss_100C_1v60": 2.0}[corner]
        out = rows or [
            _ROW.replace("\t0.1\t0.6", f"\t{0.1 * scale!r}\t{0.6 * scale!r}")
        ]
        block = [derived.DERIVED_BEGIN, *out, *errors, derived.DERIVED_END]
        return fake_completed(returncode=code, stdout="\n".join(block))

    patch_openroad_run(monkeypatch, fake_run)


def test_single_corner_response_carries_the_applied_values(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_derived(monkeypatch)
    report = run_sta(request_path)
    assert report["derived_input_delays"] == [
        {
            "port": "d_in",
            "after_port": "d_out",
            "delay_ns": 0.25,
            "clock": "clk",
            "min_ns": 0.1,
            "max_ns": 0.6,
        }
    ]


def test_every_corner_carries_its_own_applied_values(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_CONSTRAINTS
    )
    _stub_derived(monkeypatch)
    report = run_sta(request_path)
    assert "derived_input_delays" not in report
    tt, ss = report["corners"]
    assert tt["derived_input_delays"][0]["min_ns"] == 0.1
    assert ss["derived_input_delays"][0]["min_ns"] == 0.2
    assert ss["derived_input_delays"][0]["max_ns"] == 1.2
    assert tt["derived_input_delays"][0]["max_ns"] == 0.6


@pytest.mark.parametrize("input_delays", [None, {"a": {"max_ns": 0.1}}])
def test_response_without_after_port_is_unchanged(tmp_path, monkeypatch, input_delays):
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1}
    if input_delays:
        constraints["input_delays"] = input_delays
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=constraints)
    _stub_openroad_success(monkeypatch)
    report = run_sta(request_path)
    assert "derived_input_delays" not in report
    assert "klt_derived" not in _sta_script_text(tmp_path)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (
            "DERIVEDERR\td_in\tnope\tafter_port_not_found",
            "after_port 'nope': no port with exactly this name",
        ),
        (
            "DERIVEDERR\td_in\trst_n\tafter_port_direction\tinput",
            "after_port 'rst_n': port direction is 'input', not an output",
        ),
        (
            "DERIVEDERR\tx_in\to_feed\tcombinational_from\td_in",
            "a combinational path runs from input port 'd_in' to this output",
        ),
        (
            "DERIVEDERR\td_in\to_float\tno_arrival\tmax",
            "after_port 'o_float': no max path arrives at this output",
        ),
        (
            "DERIVEDERR\td_in\to_feed\tlaunch_clock\tmax\t\tclk",
            "its max path is launched with no clock, not by the entry's clock 'clk'",
        ),
        (
            "DERIVEDERR\td_in\to_clk2\tlaunch_clock\tmin\tclk2\tclk",
            "its min path is launched by clock 'clk2', not by the entry's clock 'clk'",
        ),
        (
            "DERIVEDERR\td_in\to\tlaunch_clock\tmax\tunclocked\tclk",
            "its max path is launched by clock 'unclocked', not by the entry's",
        ),
        (
            "DERIVEDERR\td_in\to\tconstrained\tmin",
            "its min arrival cannot be measured: this output stays a constrained",
        ),
        (
            "DERIVEDERR\td_in\to\tpath_query\tboom",
            "the engine could not search its paths: boom",
        ),
    ],
)
def test_in_session_rejection_names_the_entry(tmp_path, monkeypatch, row, message):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_derived(monkeypatch, errors=[row], code=3)
    with pytest.raises(PostRouteStaError, match=message) as exc:
        run_sta(request_path)
    text = str(exc.value)
    assert text.startswith("derived input delay constraint(s) rejected: ")
    assert f"constraints.input_delays[{row.split(chr(9))[1]!r}]" in text


def test_several_rejections_are_joined_and_never_a_response(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_derived(
        monkeypatch,
        errors=[
            "DERIVEDERR\td_in\tnope\tafter_port_not_found",
            "DERIVEDERR\tx_in\tq\tno_arrival\tmax",
        ],
        code=3,
    )
    with pytest.raises(
        PostRouteStaError, match="nope': no port.*x_in'\\].after_port 'q': no max path"
    ):
        run_sta(request_path)


@pytest.mark.parametrize(
    "row",
    [
        "DERIVED\td_in\td_out\t0.25\tclk\tnan\t0.6",
        "DERIVED\td_in\td_out\t0.25\tclk\t0.6\t0.1",
        "DERIVED\td_in\td_out\t0.25\tclk\t0.1",
    ],
)
def test_an_applied_row_that_is_not_a_pair_of_delays_is_an_error(
    tmp_path, monkeypatch, row
):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_derived(monkeypatch, rows=[row])
    with pytest.raises(
        PostRouteStaError, match=r"derived input delay constraint\(s\) rejected"
    ):
        run_sta(request_path)


def test_check_ignores_a_stream_without_the_block():
    derived.check("===KLT_STA_PORT_CHECK_END===\nno paths found\n")
    assert derived.corner_field("") == {}


# -- sdc_check --------------------------------------------------------------- #


def test_sdc_check_reports_a_derived_entry_as_not_compared(tmp_path):
    head = "create_clock -period 2.0 [get_ports clk]\n"
    line = "set_input_delay 0.6 -clock clk [get_ports d_in]\n"
    for sdc in (head, head + line):
        out = _block(tmp_path, sdc, input_delays=_CONSTRAINTS["input_delays"])
        assert out["status"] == "drift"
        assert out["mismatches"] == []
        assert out["not_compared"] == [
            {
                "command": "set_input_delay",
                "subject": "d_in",
                "after_port": "d_out",
                "reason": "derived input delay: applied per corner, never compared",
            }
        ]
    literal = _block(
        tmp_path, head + line, input_delays={"d_in": {"min_ns": 0.6, "max_ns": 0.6}}
    )
    assert literal["status"] == "match" and "not_compared" not in literal


def test_run_sta_hoists_not_compared_sdc_drift(tmp_path, monkeypatch):
    sdc = tmp_path / "c.sdc"
    sdc.write_text("create_clock -period 2.0 [get_ports clk]\n", encoding="utf-8")
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_CONSTRAINTS, sdc_check={"path": "c.sdc"}
    )
    _stub_derived(monkeypatch)
    report = run_sta(request_path)
    assert report["sdc_drift"]["status"] == "drift"
    assert [row["subject"] for row in report["sdc_drift"]["not_compared"]] == ["d_in"]


# -- text output ------------------------------------------------------------- #


def test_text_output_names_each_derived_entry(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=_CONSTRAINTS)
    _stub_derived(monkeypatch)
    assert main(["sta", request_path]) == 0
    assert (
        "derived_input_delays[d_in]: after d_out + 0.25 ns (clock clk) "
        "min_ns=0.1 max_ns=0.6" in capsys.readouterr().out
    )


def test_text_output_without_after_port_is_unchanged(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    assert main(["sta", request_path]) == 0
    assert "derived_input_delays" not in capsys.readouterr().out
