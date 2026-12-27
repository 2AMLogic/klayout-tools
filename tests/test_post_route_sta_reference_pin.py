"""``reference_pin`` on ``klt sta`` I/O delay entries: the request (issue #11037).

Covers the entry validation (accepted spellings, every rejection shape), the
request-level rules (the propagated clock, a clock with a network) and the
generated Tcl: ``-reference_pin`` on each of an entry's lines, the pre-delay
resolution block, the post-delay network check, byte-identity of requests
without the key. The session blocks, the response echo and ``sdc_check`` are
covered next door; the live engine tests are in
``test_post_route_sta_reference_pin_live.py``.
"""

from __future__ import annotations

import pytest

from klayout_tools import _sta_reference_pin as reference_pin
from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_derived_input_delay as derived
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PROPAGATED = {"clock_port": "clk", "clock_period_ns": 2.0, "propagated_clock": True}
_ENTRY = {"min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK"}
_DERIVED = {"after_port": "d_out", "delay_ns": 0.25}
_ECHO = reference_pin.ECHO_KEY


# -- entry validation ------------------------------------------------------- #


@pytest.mark.parametrize("pin", ["ff1/CLK", "clk", "u/a[0]", "b1/X"])
def test_reference_pin_is_kept_on_the_entry(pin):
    (inputs, outputs) = post_route_sta._validate_port_delay_maps(
        {"input_delays": {"d0": dict(_ENTRY, reference_pin=pin)}}, "clk"
    )
    assert inputs == {"d0": {**_ENTRY, "reference_pin": pin}}
    assert outputs is None


def test_reference_pin_combines_with_bounds_and_clock():
    (inputs, _) = post_route_sta._validate_port_delay_maps(
        {
            "input_delays": {
                "d0": {"max_ns": 0.4, "clock": "dqs", "reference_pin": "u1/CLK"}
            }
        },
        "clk",
        {"clk", "dqs"},
    )
    assert inputs == {"d0": {"max_ns": 0.4, "clock": "dqs", "reference_pin": "u1/CLK"}}


@pytest.mark.parametrize(
    "pin",
    [
        5,
        True,
        None,
        "",
        "ff*/D",
        "ff1/CL[K]",
        "ff1/C?K",
        " ff1/CLK",
        "ff1/CLK ",
        "ff1 CLK",
        "-quiet",
        "ff1\\CLK",
        "$ref",
        "ff1/{X}",
        "ff1/\x00X",
    ],
)
def test_malformed_reference_pin_is_rejected_naming_the_entry(pin):
    with pytest.raises(
        PostRouteStaError, match=r"output_delays\['q0'\]\.reference_pin"
    ):
        post_route_sta._validate_port_delay_maps(
            {"output_delays": {"q0": dict(_ENTRY, reference_pin=pin)}}, "clk"
        )


def test_reference_pin_without_a_bound_is_rejected():
    with pytest.raises(PostRouteStaError, match=r"input_delays\['d0'\] has no bound"):
        post_route_sta._validate_port_delay_maps(
            {"input_delays": {"d0": {"reference_pin": "ff1/CLK"}}}, "clk"
        )


def test_unknown_key_message_lists_reference_pin():
    with pytest.raises(PostRouteStaError, match="'clock', 'reference_pin', "):
        post_route_sta._validate_port_delay_maps(
            {"input_delays": {"d0": {"min_ns": 0.1, "slew_ns": 0.2}}}, "clk"
        )


def test_entries_without_the_key_carry_nothing():
    """A validated entry without ``reference_pin`` is exactly what it was."""
    (inputs, _) = post_route_sta._validate_port_delay_maps(
        {"input_delays": {"d0": {"min_ns": 0.1, "clock": "clk"}}}, "clk"
    )
    assert inputs == {"d0": {"min_ns": 0.1, "clock": "clk"}}
    assert reference_pin.reference_entries(inputs, None, "clk") == []


# -- request-level rules ---------------------------------------------------- #


def _refuse_engine(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    return calls


def test_reference_pin_needs_the_propagated_clock(tmp_path, monkeypatch):
    """An ideal clock gives the reference pin a zero arrival, so the entry is
    refused before any engine run."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 2.0,
            "input_delays": {"d0": _ENTRY},
        },
    )
    calls = _refuse_engine(monkeypatch)
    with pytest.raises(
        PostRouteStaError,
        match=r"input_delays\['d0'\]\.reference_pin requires constraints\.",
    ):
        run_sta(request_path)
    assert calls == []


def test_ideal_clock_refusal_names_the_verilog_mode_reason():
    with pytest.raises(
        PostRouteStaError, match="verilog-mode request has no clock tree"
    ):
        reference_pin.check_request({"d0": _ENTRY}, None, "clk", False, None)


def test_verilog_mode_keeps_its_own_propagated_clock_error(tmp_path, monkeypatch):
    """``verilog`` never propagates a clock: the reference pin is refused
    with the same request error, naming the entry."""
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 2.0,
            "input_delays": {"d0": _ENTRY},
        },
    )
    _refuse_engine(monkeypatch)
    with pytest.raises(PostRouteStaError, match=r"\['d0'\]\.reference_pin requires"):
        run_sta(request_path)


def test_virtual_clock_entry_cannot_carry_a_reference_pin():
    extras = {"virtual_clocks": [{"name": "ext", "period_ns": 2.0}]}
    entry = {"min_ns": 0.1, "clock": "ext", "reference_pin": "ff1/CLK"}
    with pytest.raises(
        PostRouteStaError, match=r"\['d0'\]\.reference_pin needs a clock"
    ):
        reference_pin.check_request({"d0": entry}, None, "clk", True, extras)
    # A port clock on the same entry is fine.
    reference_pin.check_request(
        {"d0": dict(entry, clock="clk")}, None, "clk", True, extras
    )


def test_virtual_clock_rule_runs_through_run_sta_before_the_engine(
    tmp_path, monkeypatch
):
    clocks = {
        "clocks": [{"port": "clk", "period_ns": 2.0}],
        "virtual_clocks": [{"name": "ext", "period_ns": 2.0}],
    }
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            **clocks,
            "propagated_clock": True,
            "input_delays": {
                "d0": {"max_ns": 0.1, "clock": "ext", "reference_pin": "u/CLK"}
            },
        },
    )
    calls = _refuse_engine(monkeypatch)
    with pytest.raises(PostRouteStaError, match="'ext' is virtual"):
        run_sta(request_path)
    assert calls == []


# -- generated Tcl ---------------------------------------------------------- #

_D1_MIN = (
    "set_input_delay -min 0.5 -clock clk "
    "-reference_pin [dict get $klt_ref_pins ff1/CLK] "
    "[dict get $klt_ports_by_name d1]"
)
_D1_MAX = _D1_MIN.replace("-min", "-max")
_Q1_MAX = (
    "set_output_delay -max 0.5 -clock clk "
    "-reference_pin [dict get $klt_ref_pins ff1/CLK] "
    "[dict get $klt_ports_by_name q1]"
)


def _script_lines(tmp_path, name="sta_top.tcl") -> list[str]:
    return _sta_script_text(tmp_path, name).splitlines()


def test_entry_lines_carry_the_reference_pin(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            **_PROPAGATED,
            "input_delays": {"d1": _ENTRY},
            "output_delays": {"q1": {"max_ns": 0.5, "reference_pin": "ff1/CLK"}},
        },
    )
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _script_lines(tmp_path)
    assert _D1_MIN in lines and _D1_MAX in lines and _Q1_MAX in lines
    # Both entries share one resolved object, keyed by the pin's name.
    assert lines.count("set klt_ref_pins [dict create]") == 1
    assert "foreach klt_ref_name [list ff1/CLK] {" in lines


def test_reference_pin_follows_the_entry_clock_and_escapes_bus_bits(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clocks": [
                {"port": "clk", "period_ns": 2.0},
                {"port": "dqs", "period_ns": 2.0},
            ],
            "propagated_clock": True,
            "input_delays": {
                "d[0]": {"max_ns": 0.4, "clock": "dqs", "reference_pin": "u/a[0]"}
            },
        },
    )
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _script_lines(tmp_path)
    assert (
        "set_input_delay -max 0.4 -clock dqs "
        "-reference_pin [dict get $klt_ref_pins u/a\\[0\\]] "
        "[dict get $klt_ports_by_name d\\[0\\]]"
    ) in lines
    assert "foreach klt_ref_name [list u/a\\[0\\]] {" in lines
    # The check row carries the entry's own clock, not the primary.
    assert any("[list input d\\[0\\] dqs u/a\\[0\\]]" in line for line in lines)


def test_the_check_runs_after_every_delay_line_and_before_every_report(
    tmp_path, monkeypatch
):
    """The engine ordering rule (see the module docstring): objects are
    resolved before the first ``set_*_delay``, the network check follows the
    last one, and no report precedes it."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            **_PROPAGATED,
            "input_delay_ns": 0.2,
            "input_delays": {"d1": _ENTRY},
            "output_delays": {"q1": {"max_ns": 0.5, "reference_pin": "b1/X"}},
        },
    )
    _stub_openroad_success(monkeypatch)
    run_sta(request_path)
    lines = _script_lines(tmp_path)
    delays = [
        i
        for i, line in enumerate(lines)
        if line.startswith(("set_input_delay", "set_output_delay"))
    ]
    reports = [i for i, line in enumerate(lines) if line.startswith("report_")]
    resolve = lines.index(f'puts "{reference_pin._RESOLVE_BEGIN}"')
    check = lines.index(f'puts "{reference_pin._CHECK_BEGIN}"')
    assert resolve < min(delays)
    assert max(delays) < check < min(reports)
    # The clocks that reach the pin are read after the last delay line only.
    query = [i for i, line in enumerate(lines) if "$klt_ref_pin clocks]" in line]
    assert query and max(delays) < min(query) < check


def test_every_corner_session_resolves_and_checks(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={**_PROPAGATED, "input_delays": {"d1": _ENTRY}},
    )
    _stub_openroad_multi_corner(monkeypatch)
    run_sta(request_path)
    for corner in ("tt_025C_1v80", "ss_100C_1v60"):
        lines = _script_lines(tmp_path, f"sta_top__{corner}.tcl")
        assert _D1_MIN in lines and _D1_MAX in lines, corner
        assert any("$klt_ref_pin clocks]" in line for line in lines), corner


@pytest.mark.parametrize(
    "maps",
    [{}, {"input_delays": {"d1": {"min_ns": 0.5}}}, {"input_delays": {"d1": _ENTRY}}],
    ids=["no-map", "map-without-pin", "map-with-pin"],
)
def test_without_the_key_nothing_is_emitted(tmp_path, monkeypatch, maps):
    """No ``klt_ref`` variable, block or engine query without a reference
    pin; with one, both the Tcl and the echo say so."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints={**_PROPAGATED, **maps}
    )
    _stub_openroad_success(monkeypatch)
    report = run_sta(request_path)
    script = _sta_script_text(tmp_path)
    if "reference_pin" in script:
        assert report[_ECHO]
    else:
        assert "REFERENCE" not in script and _ECHO not in report


def test_leaf_emits_nothing_without_entries():
    assert reference_pin.resolve_lines({"d1": {"min_ns": 0.5}}, None, "clk") == []
    assert reference_pin.check_lines(None, {"q1": {"max_ns": 0.5}}, "clk") == []


def test_a_lifted_output_delay_is_restored_with_its_reference_pin():
    """Issue #11037: restored without ``-reference_pin``, the followed output
    would be timed from the ideal edge with nothing to say so."""
    outputs = {"d_out": {"max_ns": 0.9, "reference_pin": "ff1/CLK"}}
    lines = derived.lines(({"a": dict(_DERIVED)}, None, outputs), "clk")
    flags = "[list -max -reference_pin [dict get $klt_ref_pins ff1/CLK]]"
    assert f"set klt_derived_outputs [list [list d_out {flags} 0.9 clk]]" in lines


def test_derived_entry_refuses_a_reference_pin():
    """The derived form emits no ``-reference_pin``, so the key is refused
    rather than dropped (issue #11037)."""
    entry = {**_DERIVED, "reference_pin": "ff1/CLK"}
    with pytest.raises(PostRouteStaError, match="must not also give 'reference_pin'"):
        post_route_sta._validate_port_delay_maps(
            {"input_delays": {"d_in": entry}}, "clk"
        )


def test_per_corner_bounds_keep_the_reference_pin_in_every_session(
    tmp_path, monkeypatch
):
    """Issue #11280 with #11037: each corner's session emits its own number on
    the ``-reference_pin`` line and restores a followed output with that number;
    the echo keeps the map."""
    by_corner = {"tt_025C_1v80": 0.5, "ss_100C_1v60": 0.9}
    outputs = {"q1": {"max_ns": by_corner, "reference_pin": "ff1/CLK"}}
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={
            **_PROPAGATED,
            "input_delays": {"d1": {"after_port": "q1", "delay_ns": 0.25}},
            "output_delays": outputs,
        },
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert report["io_constraints"]["output_delays"] == outputs
    pin = "-reference_pin [dict get $klt_ref_pins ff1/CLK]"
    for corner, value in by_corner.items():
        lines = _script_lines(tmp_path, f"sta_top__{corner}.tcl")
        assert (
            f"set_output_delay -max {value} -clock clk {pin} "
            "[dict get $klt_ports_by_name q1]"
        ) in lines, corner
        assert (
            f"set klt_derived_outputs [list [list q1 [list -max {pin}] {value} clk]]"
        ) in lines, corner
