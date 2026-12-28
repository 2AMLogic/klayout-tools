"""Issue #11785: the boundary data constraints in ``klt place-and-route`` --
``input_transition_ns``/``input_transitions``, ``driving_cell``/
``driving_cells`` and ``output_load_pf``/``output_loads``.

They take ``klt sta``'s validator and port check, every session that times or
repairs applies them after it links or reloads the design, a scalar stays the
default for the ports its map leaves out, no declared clock port takes an input
default, and a request without them generates the previous Tcl. The real engine
runs in ``test_place_and_route_boundary_live.py``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.place_and_route_macro_view_fakes import _setup as _view_setup
from helpers.place_and_route_macro_view_fakes import _stub_view_writers
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route, post_route_sta
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_eco_edits import parse_eco_request
from klayout_tools.place_and_route_eco_request import (
    build_session,
    resolve_fields,
    resolve_liberty,
)
from klayout_tools.place_and_route_eco_script import repair_script_lines
from klayout_tools.place_and_route_io_delays import io_delay_port_error
from klayout_tools.place_and_route_request import _validate_constraints
from klayout_tools.post_route_sta_errors import PostRouteStaError
from klayout_tools.post_route_sta_io_constraints import (
    _PORT_CHECK_BEGIN,
    _PORT_CHECK_END,
)
from test_place_and_route import (
    _STAGE_METRICS,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCKS = [{"port": "clk_slow", "period_ns": 40}, {"port": "clk_fast", "period_ns": 10}]
BUF = {"cell": "sky130_fd_sc_hd__buf_2", "pin": "X"}
INV = {"cell": "sky130_fd_sc_hd__inv_2", "pin": "Y", "input_pin": "A"}
FIELDS = (
    "input_transition_ns",
    "input_transitions",
    "driving_cell",
    "driving_cells",
    "output_load_pf",
    "output_loads",
)
#: A bus-bit driver override, an explicit transition the default driver must
#: skip, a zero load default and I/O delays beside them.
MIXED = {
    "clocks": CLOCKS,
    "input_delay_ns": 1,
    "output_delay_ns": 2,
    "input_delays": {"data[0]": {"max_ns": 1.5, "clock": "clk_fast"}},
    "output_delays": {"q": {"max_ns": 0.4}},
    "driving_cell": BUF,
    "driving_cells": {"data[0]": INV},
    "input_transitions": {"rst_n": 0},
    "output_load_pf": 0,
    "output_loads": {"q": 0.2},
}
BOUNDARY_PREFIXES = ("set_input_transition ", "set_driving_cell ", "set_load ")
#: The commands that place, repair, time or characterise a design.
USES = (
    "initialize_floorplan",
    "global_placement",
    "detailed_placement",
    "clock_tree_synthesis",
    "repair_design",
    "repair_timing",
    "repair_clock_nets",
    "estimate_parasitics",
    "global_route",
    "detailed_route",
    "report_worst_slack",
    "report_tns",
    "report_checks",
    "read_spef",
    "write_timing_model",
)


def _clocks(constraints) -> ClockConstraints:
    return _validate_constraints(constraints)[0]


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


# --------------------------------------------------------------------------- #
# Every session
# --------------------------------------------------------------------------- #

CORNERS = ["ss_100C_1v60", "tt_025C_1v80"]
TIMING_SESSIONS = (
    "floorplan",
    "place",
    "cts",
    "route",
    "route_corners",
    *(f"route_corner_{corner}" for corner in CORNERS),
    "route_spef",
)
#: ``pdk.corner``'s model, then one per swept corner.
MODEL_SESSIONS = ("timing_@lib", *(f"timing_{corner}" for corner in CORNERS))


def _setup(tmp_path, monkeypatch, constraints) -> str:
    """A stubbed-engine run through ``route`` with a two-corner sweep, the SPEF
    pass and both kinds of timing model, so it writes every timing session."""
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=constraints,
        post_route_spef=True,
        macro_views=True,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": CORNERS,
        },
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner="ss_100C_1v60")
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
    _stub_view_writers(monkeypatch)
    return request


def _scripts(tmp_path) -> dict[str, list[str]]:
    directory = tmp_path / ".klt/place-and-route"
    return {
        path.stem.removeprefix("pnr_gcd_"): path.read_text().splitlines()
        for path in directory.glob("*.tcl")
    }


def test_every_session_applies_them_before_it_places_repairs_or_times(
    tmp_path, monkeypatch
):
    report = run_place_and_route(_setup(tmp_path, monkeypatch, MIXED))
    clocks = _clocks(MIXED)
    # From the first default to the last mapped load: the whole block.
    block = clocks.delay_lines(1.0, 2.0)
    block = block[block.index("set_input_transition " + _port("rst_n", 0.0)) :]
    assert sum(line.lstrip().startswith(BOUNDARY_PREFIXES) for line in block) == 5

    scripts = _scripts(tmp_path)
    assert set(scripts) == set(TIMING_SESSIONS) | set(MODEL_SESSIONS)
    for name in TIMING_SESSIONS:
        lines = scripts[name]
        start = lines.index(block[0])
        assert lines[start : start + len(block)] == block, name
        commands = [
            i
            for i, line in enumerate(lines)
            if line.lstrip().startswith(BOUNDARY_PREFIXES)
        ]
        assert len(commands) == 5, name
        load = next(
            i
            for i, line in enumerate(lines)
            if line.startswith(("link_design ", "read_db "))
        )
        check = lines.index(f'puts "{_PORT_CHECK_BEGIN}"')
        assert load < check < commands[0], name
        first_use = next(
            (i for i, line in enumerate(lines) if line.startswith(USES)), len(lines)
        )
        assert commands[-1] < first_use, name
    # The stages that repair really do so after the constraints.
    assert any(line.startswith("repair_design") for line in scripts["place"])
    assert any(line.startswith("repair_timing") for line in scripts["cts"])

    assert {key: report[key] for key in FIELDS if key in report} == clocks.boundary


def _port(name: str, value: float) -> str:
    return f"{value!r} [dict get $klt_ports_by_name {name}]"


def _writes_model(lines: list[str]) -> bool:
    return any(line.startswith("write_timing_model ") for line in lines)


def test_no_timing_model_is_written_by_a_session_that_applies_them(
    tmp_path, monkeypatch
):
    """``write_timing_model`` bakes a boundary load or driver into the arcs, so
    the ``pdk.corner`` model moves to a session of its own."""
    report = run_place_and_route(_setup(tmp_path, monkeypatch, MIXED))
    scripts = _scripts(tmp_path)
    for name in TIMING_SESSIONS:
        assert not _writes_model(scripts[name]), name
    for name in MODEL_SESSIONS:
        assert _writes_model(scripts[name]), name
        assert not any(
            line.lstrip().startswith(BOUNDARY_PREFIXES) for line in scripts[name]
        ), name
    lib = scripts["timing_@lib"]
    assert any(line.startswith("read_spef ") for line in lib)
    assert lib[-1].startswith("write_timing_model -library_name gcd.timing ")
    assert report["macro_views"]["lib"]["path"].endswith("gcd.timing.lib")


def test_resume_rewrites_the_clean_run_corner_model_from_the_estimate(
    tmp_path, monkeypatch
):
    """Without the SPEF pass the clean session writes the estimate ``lib`` is
    published from, so no stage record depends on it."""
    constraints = {"clock_port": "clk", "clock_period_ns": 1.1, "output_load_pf": 0.1}
    request, calls = _view_setup(
        tmp_path, monkeypatch, macro_views=True, constraints=constraints
    )
    first = run_place_and_route(request)
    assert ("pnr_gcd_timing_@lib.tcl", "write_timing_model") in calls
    assert ("pnr_gcd_route.tcl", "write_timing_model") not in calls

    calls.clear()
    second = run_place_and_route(request, resume=True)

    assert "route" in second["resume"]["resumed_stages"]
    assert ("pnr_gcd_timing_@lib.tcl", "write_timing_model") in calls
    assert second["macro_views"]["lib"] == first["macro_views"]["lib"]
    assert second["macro_views"]["parasitics_source"] == "global_routing_estimate"


def test_omitting_the_fields_leaves_scripts_and_response_as_before(
    tmp_path, monkeypatch
):
    base = {key: value for key, value in MIXED.items() if key not in FIELDS}
    empty = {"input_transitions": {}, "driving_cells": {}, "output_load_pf": None}
    before = run_place_and_route(_setup(tmp_path, monkeypatch, base))
    scripts = _scripts(tmp_path)
    after = run_place_and_route(_setup(tmp_path, monkeypatch, {**base, **empty}))
    assert _scripts(tmp_path) == scripts
    for name, lines in scripts.items():
        assert not any(line.lstrip().startswith(BOUNDARY_PREFIXES) for line in lines), (
            name
        )
    assert not set(FIELDS) & (set(before) | set(after))


@pytest.mark.parametrize(
    ("constraints", "row", "message"),
    [
        (
            {"driving_cells": {"nope": BUF}},
            "driving_cell\tnope\tnot_found",
            r"constraints\.driving_cells\['nope'\]: no port",
        ),
        (
            {"output_loads": {"rst_n": 0.1}},
            "output_load\trst_n\tdirection_input",
            r"constraints\.output_loads\['rst_n'\]: port direction is 'input'",
        ),
    ],
)
def test_a_bad_mapped_port_fails_in_floorplan_before_any_optimization(
    tmp_path, monkeypatch, constraints, row, message
):
    request = _setup(tmp_path, monkeypatch, {"clocks": CLOCKS, **constraints})
    stubbed = place_and_route.subprocess.run
    stopped = f"{_PORT_CHECK_BEGIN}\n{row}\n{_PORT_CHECK_END}\n"

    def fake_run(cmd, **kwargs):
        if cmd[-1].endswith("_floorplan.tcl"):
            return fake_completed(returncode=3, stdout=stopped)
        return stubbed(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request)
    assert set(_scripts(tmp_path)) == {"floorplan"}


def test_the_eco_sessions_resolve_them_as_a_stage_does(tmp_path, monkeypatch):
    """``--eco`` takes the run's own ``constraints`` block, so it measures the
    repair under the same boundary."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, hdl_toplevel="top", constraints=MIXED
    )
    install = str(tmp_path / "install")
    fields = resolve_fields(
        json.loads(Path(request_path).read_text()),
        str(tmp_path),
        pdk_variant=None,
        pdk_root=install,
    )
    liberty, corner, pdk_info = resolve_liberty(
        fields, pdk_variant=None, pdk_root=install
    )
    (tmp_path / "top.odb").write_bytes(b"odb")
    edit = {"op": "resize", "instance": "_1_", "cell": "lib__buf_2"}
    session = build_session(
        parse_eco_request({"odb": "top.odb", "edits": [edit]}, str(tmp_path)),
        fields,
        liberty_path=liberty,
        corner=corner,
        pdk_info=pdk_info,
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        output_dir=str(tmp_path / "artifacts"),
    )

    text = "\n".join(repair_script_lines(session))

    assert "\n".join(_clocks(MIXED).delay_lines(1.0, 2.0)) in text
    assert "set_load 0.2 [dict get $klt_ports_by_name q]" in text
