"""Issue #10678: ``constraints.input_delays``/``output_delays`` in ``klt
place-and-route``.

The per-port maps take ``klt sta``'s shape and its validator, every generated
session carries them behind ``klt sta``'s own port check, a scalar stays the
default for the ports a map leaves out, and the response echoes what was
applied. A request without the maps generates the same scalar-only Tcl.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route, post_route_sta
from klayout_tools._sta_io_delay_clock import validate_port_delay_maps
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_io_delays import io_delay_port_error
from klayout_tools.place_and_route_request import _validate_constraints
from klayout_tools.post_route_sta_io_constraints import (
    _PORT_CHECK_BEGIN,
    _PORT_CHECK_END,
)
from test_place_and_route import (
    _STAGE_METRICS,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCKS = [{"port": "clk_slow", "period_ns": 40}, {"port": "clk_fast", "period_ns": 10}]
DECLARED = {"clk_slow", "clk_fast"}
INPUT_DELAYS = {
    "rst_n": {"max_ns": 0.3, "clock": "clk_slow"},
    "data": {"clock": "clk_fast", "min_ns": 0.2, "max_ns": 1.5},
}
OUTPUT_DELAYS = {"q": {"max_ns": 0.4}}
SESSIONS = ("floorplan", "place", "cts", "route", "route_corners", "route_spef")
CHECK_BEGIN = "set klt_ports_by_name [dict create]"

#: The scalar defaults: every input no map and no clock claims, every
#: output the map leaves out.
INPUT_DEFAULT = [
    "set klt_input_excluded [list clk_slow clk_fast rst_n data]",
    "set klt_input_default_ports {}",
    "foreach klt_port [all_inputs] {",
    "    if {[lsearch -exact $klt_input_excluded [get_full_name $klt_port]] < 0} {",
    "        lappend klt_input_default_ports $klt_port",
    "    }",
    "}",
    "if {[llength $klt_input_default_ports] > 0} {",
    "    set_input_delay 1.0 -clock clk_slow $klt_input_default_ports",
    "}",
]
INPUT_ENTRIES = [
    "set_input_delay -max 0.3 -clock clk_slow [dict get $klt_ports_by_name rst_n]",
    "set_input_delay -min 0.2 -clock clk_fast [dict get $klt_ports_by_name data]",
    "set_input_delay -max 1.5 -clock clk_fast [dict get $klt_ports_by_name data]",
]
OUTPUT_DEFAULT = [
    "set klt_output_excluded [list q]",
    "set klt_output_default_ports {}",
    "foreach klt_port [all_outputs] {",
    "    if {[lsearch -exact $klt_output_excluded [get_full_name $klt_port]] < 0} {",
    "        lappend klt_output_default_ports $klt_port",
    "    }",
    "}",
    "if {[llength $klt_output_default_ports] > 0} {",
    "    set_output_delay 2.0 -clock clk_slow $klt_output_default_ports",
    "}",
]
OUTPUT_ENTRIES = [
    "set_output_delay -max 0.4 -clock clk_slow [dict get $klt_ports_by_name q]"
]
DELAY_LINES = [*INPUT_DEFAULT, *INPUT_ENTRIES, *OUTPUT_DEFAULT, *OUTPUT_ENTRIES]

CHECK_LINES = post_route_sta._port_check_lines(INPUT_DELAYS, OUTPUT_DELAYS)
LAST_LINE = DELAY_LINES[-1]

REJECTED = (
    f"{_PORT_CHECK_BEGIN}\n"
    "input\tnope\tnot_found\n"
    "output\ta_in\tdirection_input\n"
    f"{_PORT_CHECK_END}\n"
)
#: What the floorplan session prints for ``input_delays: {"nope": ...}``.
STOPPED = f"{_PORT_CHECK_BEGIN}\ninput\tnope\tnot_found\n{_PORT_CHECK_END}\n"
REJECTED_MESSAGE = (
    r"per-port I/O delay constraint\(s\) rejected: constraints\.input_delays"
    r"\['nope'\]: no port with exactly this name in the design"
)


def _clocks(constraints) -> ClockConstraints:
    return _validate_constraints(constraints)[0]


def _mapped(**constraints) -> ClockConstraints:
    return _clocks({"clocks": CLOCKS, **constraints})


def _delay_block(tcl: str) -> list[str]:
    """One session's Tcl from the port check through the last delay line."""
    lines = tcl.splitlines()
    return lines[lines.index(CHECK_BEGIN) : lines.index(LAST_LINE) + 1]


def _setup(tmp_path, monkeypatch, constraints) -> str:
    """A stubbed-engine run through ``route`` with the corner sweep and the
    SPEF pass; the request path it returns is ready for ``run_place_and_route``."""
    request = _setup_success_env(
        tmp_path, monkeypatch, constraints=constraints, post_route_spef=True
    )
    # Inventory keys captured from the two-flop GF180D OpenROAD run.
    measured = {
        "clock__period_ns__636c6b5f736c6f77": 40,
        "clock__registers__636c6b5f736c6f77": 1,
        "clock__period_ns__636c6b5f66617374": 10,
        "clock__registers__636c6b5f66617374": 1,
    }
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        stage_metrics={s: {**m, **measured} for s, m in _STAGE_METRICS.items()},
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request


def _run(tmp_path, monkeypatch, constraints):
    return run_place_and_route(_setup(tmp_path, monkeypatch, constraints))


def _scripts(tmp_path) -> dict[str, str]:
    directory = tmp_path / ".klt/place-and-route"
    return {path.stem: path.read_text() for path in sorted(directory.glob("*.tcl"))}


# --------------------------------------------------------------------------- #
# Request validation: klt sta's shape and rules
# --------------------------------------------------------------------------- #


def test_maps_come_from_klt_sta_s_own_validator():
    constraints = {
        "clocks": CLOCKS,
        "input_delays": INPUT_DELAYS,
        "output_delays": OUTPUT_DELAYS,
    }
    clocks = _clocks(constraints)
    assert (clocks.input_delays, clocks.output_delays) == validate_port_delay_maps(
        constraints, "clk_slow", DECLARED
    )


@pytest.mark.parametrize("field", ["input_delays", "output_delays"])
@pytest.mark.parametrize("omitted", [None, {}], ids=["null", "empty"])
def test_omitted_or_empty_map_is_not_carried(field, omitted):
    clocks = _mapped(**{field: omitted})
    assert (clocks.input_delays, clocks.output_delays) == (None, None)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"input_delays": 1}, "input_delays must be a JSON object"),
        ({"input_delays": {"a": 1}}, r"input_delays\['a'\] must be a JSON object"),
        ({"input_delays": {"a": {}}}, r"input_delays\['a'\] is empty"),
        ({"input_delays": {"a": {"max_ns": 0.5, "rise": 1}}}, "unknown key"),
        ({"input_delays": {"a": {"max_ns": True}}}, "must be a finite number"),
        ({"input_delays": {"a": {"max_ns": float("inf")}}}, "must be a finite number"),
        ({"input_delays": {"a": {"min_ns": 2, "max_ns": 1}}}, "must not exceed max_ns"),
        ({"input_delays": {"a": {"clock": "clk_fast"}}}, "has no bound"),
        ({"input_delays": {"a": {"max_ns": 1, "clock": ""}}}, "non-empty string"),
        ({"input_delays": {"a": {"max_ns": 1, "clock": "nope"}}}, "not a declared"),
        ({"input_delays": {" a": {"max_ns": 1}}}, "without leading/trailing"),
        ({"input_delays": {"clk_slow": {"max_ns": 1}}}, "must not name the clock port"),
        ({"output_delays": []}, "output_delays must be a JSON object"),
        ({"output_delays": {"q": {"max_ns": "1"}}}, "must be a finite number"),
        # Issue #11280: the per-corner {corner: ns} map is `klt sta`-only.
        (
            {"input_delays": {"a": {"max_ns": {"tt": 1, "ss": 2}}}},
            r"input_delays\['a'\]\.max_ns is a per-corner map, which requires "
            "request.pdk.corners",
        ),
    ],
)
def test_invalid_maps_are_this_verb_s_request_errors(extra, message):
    with pytest.raises(PlaceAndRouteError, match=message) as exc:
        _mapped(**extra)
    assert type(exc.value) is PlaceAndRouteError


@pytest.mark.parametrize("field", ["input_delays", "output_delays"])
@pytest.mark.parametrize("pin", ["missing/PIN", "clk_slow", 1])
def test_klt_sta_s_reference_pin_is_refused_by_name(field, pin):
    """No stage script emits ``-reference_pin`` (issue #11037), so the key is
    a request error rather than a pin echoed as applied."""
    entry = {"min_ns": 0.5, "reference_pin": pin}
    with pytest.raises(
        PlaceAndRouteError,
        match=rf"{field}\['data'\]\.reference_pin is not supported by klt "
        "place-and-route",
    ):
        _mapped(**{field: {"data": entry}})


def test_negative_bounds_are_accepted_as_in_klt_sta():
    entry = {"min_ns": -0.5, "max_ns": -0.2}
    assert _mapped(output_delays={"q": entry}).output_delays == {
        "q": {"min_ns": -0.5, "max_ns": -0.2}
    }
    assert validate_port_delay_maps({"output_delays": {"q": entry}}, "x", {"x"}) == (
        None,
        {"q": {"min_ns": -0.5, "max_ns": -0.2}},
    )


def test_undeclared_clock_error_names_the_declared_clocks():
    with pytest.raises(PlaceAndRouteError, match="declared: clk_fast, clk_slow"):
        _mapped(input_delays={"a": {"max_ns": 1, "clock": "aux"}})


@pytest.mark.parametrize("field", ["input_delays", "output_delays"])
def test_a_map_without_any_clock_is_a_request_error(field):
    for clocks in ({}, {"clock_port": None, "clock_period_ns": None}):
        with pytest.raises(
            PlaceAndRouteError,
            match="request.constraints.input_delays/output_delays require "
            "request.constraints.clocks or clock_period_ns",
        ):
            _validate_constraints({**clocks, field: {"a": {"max_ns": 1}}})
    for omitted in (None, {}):
        clocks, *_ = _validate_constraints({field: omitted})
        assert clocks == ClockConstraints()


# --------------------------------------------------------------------------- #
# SDC emission
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("input_delay_ns", "output_delay_ns", "delays"),
    [
        (None, None, [*INPUT_ENTRIES, *OUTPUT_ENTRIES]),
        (None, 2.0, [*INPUT_ENTRIES, *OUTPUT_DEFAULT, *OUTPUT_ENTRIES]),
        (1.0, None, [*INPUT_DEFAULT, *INPUT_ENTRIES, *OUTPUT_ENTRIES]),
        (1.0, 2.0, DELAY_LINES),
    ],
    ids=["no-scalar", "output-scalar", "input-scalar", "both"],
)
def test_scalars_default_only_the_ports_the_maps_leave_out(
    input_delay_ns, output_delay_ns, delays
):
    clocks = _mapped(input_delays=INPUT_DELAYS, output_delays=OUTPUT_DELAYS)
    assert clocks.delay_lines(input_delay_ns, output_delay_ns) == CHECK_LINES + delays


def test_clock_less_entries_use_the_first_clock_and_may_name_a_generated_clock():
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 10,
        "generated_clocks": [{"source": "clk", "pin": "div_ff/Q", "divide_by": 2}],
        "input_delays": {
            "slow_in": {"max_ns": 0.5, "clock": "klt_gen_clk_0"},
            "fast_in": {"max_ns": 0.1},
            "bus[2]": {"max_ns": 0.2, "clock": "clk"},
        },
    }
    lines = _clocks(constraints).delay_lines(None, None)
    assert [line for line in lines if line.startswith("set_")] == [
        "set_input_delay -max 0.5 -clock klt_gen_clk_0 "
        "[dict get $klt_ports_by_name slow_in]",
        "set_input_delay -max 0.1 -clock clk [dict get $klt_ports_by_name fast_in]",
        "set_input_delay -max 0.2 -clock clk [dict get $klt_ports_by_name bus\\[2\\]]",
    ]
    # The bus bit reaches the port check as one literal key.
    assert " input bus\\[2\\] {input inout bidirect}]" in "\n".join(lines)


def test_port_less_entries_use_the_virtual_clock():
    constraints = {
        "clock_period_ns": 5,
        "input_delay_ns": 0.5,
        "input_delays": {"a": {"max_ns": 1}, "b": {"min_ns": 0.1}},
        "output_delays": {"y": {"min_ns": 0, "clock": "klt_virtual_clk"}},
    }
    delays = [
        "set klt_input_excluded [list a b]",
        "set klt_input_default_ports {}",
        "foreach klt_port [all_inputs] {",
        "    if {[lsearch -exact $klt_input_excluded [get_full_name $klt_port]] < 0} {",
        "        lappend klt_input_default_ports $klt_port",
        "    }",
        "}",
        "if {[llength $klt_input_default_ports] > 0} {",
        "    set_input_delay 0.5 -clock klt_virtual_clk $klt_input_default_ports",
        "}",
        "set_input_delay -max 1.0 -clock klt_virtual_clk "
        "[dict get $klt_ports_by_name a]",
        "set_input_delay -min 0.1 -clock klt_virtual_clk "
        "[dict get $klt_ports_by_name b]",
        "set_output_delay -min 0.0 -clock klt_virtual_clk "
        "[dict get $klt_ports_by_name y]",
    ]
    lines = _clocks(constraints).delay_lines(0.5, None)
    assert lines[lines.index(delays[0]) :] == delays


def test_port_less_entry_may_name_only_the_virtual_clock():
    constraints = {
        "clock_period_ns": 5,
        "input_delays": {"a": {"max_ns": 1, "clock": "clk"}},
    }
    with pytest.raises(PlaceAndRouteError, match="declared: klt_virtual_clk"):
        _clocks(constraints)


def test_every_session_carries_the_per_port_delays(tmp_path, monkeypatch):
    constraints = {
        "clocks": CLOCKS,
        "input_delay_ns": 1,
        "output_delay_ns": 2,
        "input_delays": INPUT_DELAYS,
        "output_delays": OUTPUT_DELAYS,
    }
    report = _run(tmp_path, monkeypatch, constraints)
    scripts = _scripts(tmp_path)
    assert {f"pnr_gcd_{session}" for session in SESSIONS} <= scripts.keys()
    for name, tcl in scripts.items():
        assert _delay_block(tcl) == CHECK_LINES + DELAY_LINES, name
        lines = tcl.splitlines()
        # The check resolves ports and clocks the declarations before it name.
        clock = "create_clock -name clk_fast -period 10.0 $klt_root"
        assert clock in lines[: lines.index(CHECK_BEGIN)], name
    assert report["input_delay_ns"] == 1.0
    assert report["output_delay_ns"] == 2.0
    assert report["input_delays"] == {
        "rst_n": {"max_ns": 0.3, "clock": "clk_slow"},
        "data": {"min_ns": 0.2, "max_ns": 1.5, "clock": "clk_fast"},
    }
    assert report["output_delays"] == {"q": {"max_ns": 0.4}}


@pytest.mark.parametrize(
    "constraints",
    [
        {"clocks": CLOCKS},
        {"clocks": CLOCKS, "input_delay_ns": 1, "output_delay_ns": 2},
        {"clocks": CLOCKS, "input_delay_ns": None, "output_delay_ns": None},
        {"clocks": CLOCKS, "input_delays": {}, "output_delays": None},
    ],
    ids=["clocks-only", "scalars", "null-scalars", "empty-maps"],
)
def test_no_maps_means_no_port_check_or_map_echo(tmp_path, monkeypatch, constraints):
    report = _run(tmp_path, monkeypatch, constraints)
    for tcl in _scripts(tmp_path).values():
        assert CHECK_BEGIN not in tcl
        assert "klt_ports_by_name" not in tcl
        assert "_PORT_CHECK" not in tcl
    assert "input_delays" not in report
    assert "output_delays" not in report
    for key in ("input_delay_ns", "output_delay_ns"):
        assert (key in report) == (constraints.get(key) is not None)


# --------------------------------------------------------------------------- #
# The emitted Tcl, executed
# --------------------------------------------------------------------------- #

PORTS = {
    "clk_slow": "input",
    "clk_fast": "input",
    "rst_n": "input",
    "data[0]": "input",
    "other": "input",
    "q": "output",
    "z": "output",
}


def _tclsh(clocks: ClockConstraints, tmp_path, input_delay_ns=1.0, output_delay_ns=2.0):
    """``delay_lines`` under tclsh, OpenROAD's commands stubbed: each
    ``set_*_delay`` call is echoed, and the port check's ``exit`` aborts the
    rest of the script, echoed as ``klt_exit <code>``."""
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("requires tclsh")
    inputs = " ".join(name for name, way in PORTS.items() if way == "input")
    outputs = " ".join(name for name, way in PORTS.items() if way == "output")
    directions = " ".join(f"{name} {way}" for name, way in PORTS.items())
    prelude = f"""
proc all_inputs {{}} {{return {{{inputs}}}}}
proc all_outputs {{}} {{return {{{outputs}}}}}
proc get_full_name {{port}} {{return $port}}
proc get_property {{port prop}} {{return [dict get {{{directions}}} $port]}}
proc set_input_delay {{args}} {{puts "set_input_delay [join $args {{ }}]"}}
proc set_output_delay {{args}} {{puts "set_output_delay [join $args {{ }}]"}}
proc exit {{code}} {{error "klt_exit $code"}}
"""
    body = "\n".join(clocks.delay_lines(input_delay_ns, output_delay_ns))
    script = tmp_path / "delays.tcl"
    script.write_text(
        f"{prelude}if {{[catch {{\n{body}\n}} klt_msg]}} {{puts $klt_msg}}\n"
    )
    result = subprocess.run(
        [tclsh, script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return result.stdout.splitlines()


def _applied(stdout: list[str]) -> list[str]:
    return [line for line in stdout if line.startswith("set_")]


def test_tcl_applies_each_port_against_its_own_clock(tmp_path):
    """``data[0]`` is a bus bit: the design's port, the map's key and the
    name the default set is filtered by are all the same literal."""
    bus_bit = {"rst_n": INPUT_DELAYS["rst_n"], "data[0]": INPUT_DELAYS["data"]}
    stdout = _tclsh(
        _mapped(input_delays=bus_bit, output_delays=OUTPUT_DELAYS),
        tmp_path,
    )
    assert _applied(stdout) == [
        "set_input_delay 1.0 -clock clk_slow other",
        "set_input_delay -max 0.3 -clock clk_slow rst_n",
        "set_input_delay -min 0.2 -clock clk_fast data[0]",
        "set_input_delay -max 1.5 -clock clk_fast data[0]",
        "set_output_delay 2.0 -clock clk_slow z",
        "set_output_delay -max 0.4 -clock clk_slow q",
    ]
    assert "klt_exit" not in "\n".join(stdout)


def test_tcl_port_check_stops_before_any_delay_and_its_output_decodes(tmp_path):
    stdout = _tclsh(
        _mapped(input_delays={"nope": {"max_ns": 0.3}, "q": {"max_ns": 0.3}}), tmp_path
    )
    assert stdout == [
        _PORT_CHECK_BEGIN,
        "input\tnope\tnot_found",
        "input\tq\tdirection_output",
        _PORT_CHECK_END,
        "klt_exit 3",
    ]
    assert io_delay_port_error("\n".join(stdout)) == (
        "per-port I/O delay constraint(s) rejected: constraints.input_delays"
        "['nope']: no port with exactly this name in the design; "
        "constraints.input_delays['q']: port direction is 'output', not an "
        "input -- move it to the other map or drop it"
    )


# --------------------------------------------------------------------------- #
# A rejected key stops the run as a request error
# --------------------------------------------------------------------------- #


def test_port_error_names_the_map_and_the_key():
    assert io_delay_port_error("") is None
    empty = f"{_PORT_CHECK_BEGIN}\n{_PORT_CHECK_END}"
    assert io_delay_port_error(empty) is None
    rows = [("input", "nope", "not_found"), ("output", "a_in", "direction_input")]
    assert io_delay_port_error(REJECTED) == (
        post_route_sta._port_check_error_message(rows)
    )


@pytest.mark.parametrize(
    "session", ["floorplan", "place", "route_corners", "route_spef"]
)
def test_rejected_key_fails_the_request_in_every_session(
    tmp_path, monkeypatch, session
):
    request = _setup(
        tmp_path,
        monkeypatch,
        {"clocks": CLOCKS, "input_delays": {"nope": {"max_ns": 0.3}}},
    )
    stubbed = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith(f"_{session}.tcl"):
            return fake_completed(returncode=3, stdout=STOPPED)
        return stubbed(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match=REJECTED_MESSAGE):
        run_place_and_route(request)
