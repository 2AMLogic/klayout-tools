"""Issue #11785: the boundary data constraints in ``klt place-and-route`` --
``input_transition_ns``/``input_transitions``, ``driving_cell``/
``driving_cells`` and ``output_load_pf``/``output_loads``.

They take ``klt sta``'s validator and port check, a scalar stays the default for
the ports its map leaves out, and no declared clock port takes an input
default. The pipeline sessions that apply them are in
``test_place_and_route_boundary_sessions.py``; the real engine runs in
``test_place_and_route_boundary_live.py``.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from helpers.place_and_route_boundary import (
    BUF,
    CLOCKS,
    FIELDS,
    INV,
    MIXED,
    _clocks,
)
from klayout_tools import post_route_sta
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_io_delays import io_delay_port_error
from klayout_tools.post_route_sta_errors import PostRouteStaError
from klayout_tools.post_route_sta_io_constraints import (
    _PORT_CHECK_BEGIN,
    _PORT_CHECK_END,
)

# --------------------------------------------------------------------------- #
# Request validation: klt sta's rules
# --------------------------------------------------------------------------- #


def test_every_field_is_accepted_and_keyed_by_its_request_name():
    drivers = _clocks(MIXED).boundary
    assert drivers == {
        "input_transitions": {"rst_n": 0.0},
        "driving_cell": BUF,
        "driving_cells": {"data[0]": INV},
        "output_load_pf": 0.0,
        "output_loads": {"q": 0.2},
    }
    assert _clocks({"input_transition_ns": 0}).boundary == {"input_transition_ns": 0.0}


@pytest.mark.parametrize(
    "constraints",
    [
        {},
        {field: None for field in FIELDS},
        {"input_transitions": {}, "driving_cells": {}, "output_loads": {}},
    ],
    ids=["omitted", "null", "empty-maps"],
)
def test_omitted_null_and_empty_fields_are_not_carried(constraints):
    assert _clocks({"clock_port": "clk", "clock_period_ns": 5, **constraints}) == (
        _clocks({"clock_port": "clk", "clock_period_ns": 5})
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"input_transition_ns": -1}, "input_transition_ns must be a finite"),
        ({"input_transition_ns": True}, "input_transition_ns must be a finite"),
        ({"input_transitions": [1]}, "input_transitions must be a JSON object"),
        ({"input_transitions": {"a": None}}, r"input_transitions\['a'\] must be"),
        ({"input_transitions": {"a": "1"}}, r"input_transitions\['a'\] must be"),
        ({"input_transitions": {" a": 1}}, "input_transitions keys must be"),
        ({"output_load_pf": float("inf")}, "output_load_pf must be a finite"),
        ({"output_load_pf": False}, "output_load_pf must be a finite"),
        ({"output_loads": {"q": -0.1}}, r"output_loads\['q'\] must be"),
        ({"driving_cell": "buf"}, "driving_cell must be a JSON object"),
        ({"driving_cell": {"cell": "buf"}}, r"driving_cell\.pin is required"),
        ({"driving_cell": {"pin": "X"}}, r"driving_cell\.cell is required"),
        ({"driving_cell": {**BUF, "lib": "l"}}, "driving_cell has unknown key"),
        ({"driving_cell": {"cell": "[a]", "pin": "X"}}, r"driving_cell\.cell must be"),
        ({"driving_cells": [1]}, "driving_cells must be a JSON object"),
        ({"driving_cells": {"a": {}}}, r"driving_cells\['a'\]\.cell is required"),
        (
            {"driving_cell": BUF, "input_transition_ns": 0},
            "input_transition_ns cannot be combined",
        ),
        (
            {"driving_cells": {"a": BUF}, "input_transition_ns": 0.1},
            "input_transition_ns cannot be combined",
        ),
        (
            {"driving_cells": {"a": BUF}, "input_transitions": {"a": 0.1}},
            r"driving_cells and request\.constraints\.input_transitions both name",
        ),
    ],
)
def test_invalid_fields_are_this_verb_s_request_errors_in_klt_sta_s_words(
    extra, message
):
    constraints = {"clock_port": "clk", "clock_period_ns": 5, **extra}
    with pytest.raises(PlaceAndRouteError, match=message) as refused:
        _clocks(constraints)
    with pytest.raises(PostRouteStaError) as sta:
        transition, transitions = post_route_sta._validate_input_transitions(
            constraints, "clk"
        )
        post_route_sta._validate_boundary(constraints, "clk", transition, transitions)
    assert str(refused.value) == str(sta.value)


@pytest.mark.parametrize("clock", ["clk_slow", "clk_fast"])
@pytest.mark.parametrize(
    ("field", "value"), [("input_transitions", 0.1), ("driving_cells", BUF)]
)
def test_every_declared_clock_is_refused_as_a_data_input(clock, field, value):
    message = rf"{field} must not name the clock port '{clock}'"
    with pytest.raises(PlaceAndRouteError, match=message):
        _clocks({"clocks": CLOCKS, field: {clock: value}})


def test_klt_sta_s_clock_driving_cell_is_not_a_field_here():
    with pytest.raises(PlaceAndRouteError, match="unknown field.*clock_driving_cell"):
        _clocks({"clock_port": "clk", "clock_period_ns": 5, "clock_driving_cell": BUF})


def test_units_are_pinned_with_or_without_a_clock():
    unit = "set_cmd_units -time ns -capacitance pF"
    load = {"output_load_pf": 0.1}
    assert _clocks({}).declaration_lines() == []
    assert _clocks(load).declaration_lines() == [unit]
    assert _clocks({"clock_period_ns": 5, **load}).declaration_lines()[0] == unit
    assert _clocks({"clocks": CLOCKS, **load}).declaration_lines()[0] == unit


# --------------------------------------------------------------------------- #
# The emitted Tcl, executed
# --------------------------------------------------------------------------- #

PORTS = {
    "clk_slow": "input",
    "clk_fast": "input",
    "rst_n": "input",
    "data[0]": "input",
    "data[1]": "input",
    "q": "output",
    "z": "output",
}


def _tclsh(tmp_path, constraints, delays=(None, None)):
    """``delay_lines`` under tclsh with OpenROAD's commands stubbed: every
    ``set_*`` port command is echoed, and the port check's ``exit`` aborts the
    rest of the script, echoed as ``klt_exit <code>``."""
    tclsh = shutil.which("tclsh")
    if not tclsh:
        pytest.skip("requires tclsh")
    inputs = " ".join(name for name, way in PORTS.items() if way == "input")
    outputs = " ".join(name for name, way in PORTS.items() if way == "output")
    directions = " ".join(f"{name} {way}" for name, way in PORTS.items())
    commands = (
        "set_input_delay set_output_delay set_input_transition "
        "set_driving_cell set_load"
    )
    prelude = f"""
proc all_inputs {{}} {{return {{{inputs}}}}}
proc all_outputs {{}} {{return {{{outputs}}}}}
proc get_ports {{name}} {{return $name}}
proc get_full_name {{port}} {{return $port}}
proc get_property {{port prop}} {{return [dict get {{{directions}}} $port]}}
foreach name {{{commands}}} {{
    proc $name {{args}} [format {{puts "%s [join $args {{ }}]"}} $name]
}}
proc exit {{code}} {{error "klt_exit $code"}}
"""
    body = "\n".join(_clocks(constraints).delay_lines(*delays))
    script = tmp_path / "boundary.tcl"
    script.write_text(
        f"{prelude}if {{[catch {{\n{body}\n}} klt_msg]}} {{puts $klt_msg}}\n"
    )
    result = subprocess.run(
        [tclsh, script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    # A Tcl list braces a bus bit (``{data[0]}``); the port is ``data[0]``.
    return [
        line.replace("{", "").replace("}", "") if line.startswith("set_") else line
        for line in result.stdout.splitlines()
    ]


def _set_lines(stdout: list[str]) -> list[str]:
    return [line for line in stdout if line.startswith("set_")]


def test_tcl_applies_drivers_loads_and_delays_to_the_eligible_ports(tmp_path):
    """The default driver skips both clocks, the overridden bus bit (its
    sibling keeps it) and the explicitly transitioned port."""
    stdout = _tclsh(tmp_path, MIXED, delays=(1.0, 2.0))
    assert _set_lines(stdout) == [
        "set_input_delay 1.0 -clock clk_slow rst_n data[1]",
        "set_input_delay -max 1.5 -clock clk_fast data[0]",
        "set_output_delay 2.0 -clock clk_slow z",
        "set_output_delay -max 0.4 -clock clk_slow q",
        "set_input_transition 0.0 rst_n",
        "set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 -pin X data[1]",
        "set_driving_cell -lib_cell sky130_fd_sc_hd__inv_2 -pin Y -from_pin A data[0]",
        "set_load 0.0 z",
        "set_load 0.2 q",
    ]


def test_tcl_default_transition_skips_clocks_and_mapped_ports(tmp_path):
    stdout = _tclsh(
        tmp_path,
        {
            "clocks": CLOCKS,
            "input_transition_ns": 0.15,
            "input_transitions": {"data[0]": 0.3},
            "output_load_pf": 0.05,
        },
    )
    assert _set_lines(stdout) == [
        "set_input_transition 0.15 rst_n data[1]",
        "set_input_transition 0.3 data[0]",
        "set_load 0.05 q z",
    ]


@pytest.mark.parametrize(
    "clock", [{}, {"clock_period_ns": 5}], ids=["no-clock", "virtual-clock"]
)
def test_tcl_port_less_run_defaults_every_input(tmp_path, clock):
    stdout = _tclsh(tmp_path, {**clock, "input_transition_ns": 0.1})
    every_input = " ".join(n for n, way in PORTS.items() if way == "input")
    assert stdout == [f"set_input_transition 0.1 {every_input}"]


@pytest.mark.parametrize(
    ("field", "value", "port", "problem"),
    [
        ("input_transitions", 0.1, "data", "not_found"),
        ("input_transitions", 0.1, "q", "direction_output"),
        ("driving_cells", BUF, "nope", "not_found"),
        ("driving_cells", BUF, "z", "direction_output"),
        ("output_loads", 0.1, "rst_n", "direction_input"),
        ("output_loads", 0.1, "d*", "not_found"),
    ],
)
def test_tcl_port_check_stops_before_any_command_and_names_the_field(
    tmp_path, field, value, port, problem
):
    stdout = _tclsh(
        tmp_path, {"clocks": CLOCKS, "output_load_pf": 0.1, field: {port: value}}
    )
    side = {
        "input_transitions": "input_transition",
        "driving_cells": "driving_cell",
        "output_loads": "output_load",
    }[field]
    assert stdout == [
        _PORT_CHECK_BEGIN,
        f"{side}\t{port}\t{problem}",
        _PORT_CHECK_END,
        "klt_exit 3",
    ]
    message = io_delay_port_error("\n".join(stdout))
    assert message.startswith(f"constraints.{field} rejected: ")
    assert f"constraints.{field}[{port!r}]: " in message
