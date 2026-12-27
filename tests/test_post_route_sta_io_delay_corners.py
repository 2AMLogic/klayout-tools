"""Per-corner ``{corner: ns}`` bounds for ``klt sta`` I/O delays (issue
#11280).

``constraints.input_delays``/``output_delays`` accept the corner-keyed map
``clock_period_ns`` accepts under ``pdk.corners``. Covers the validator
errors (key set, missing ``pdk.corners``, value rules, ``min_ns <= max_ns``
per corner), the Tcl each corner's session emits -- on every interconnect
corner, in both input modes, beside a scalar bound and with the per-entry
``clock`` -- the untouched path of scalar-only requests, and the
``sdc_check`` comparison of a mapped bound in both directions.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools._sta_io_delay_clock import delays_for_corner
from klayout_tools._sta_sdc_check import sdc_drift_block
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _make_pdk_install,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _spef_text,
    _sta_script_text,
    _stub_openroad_matrix,
    _stub_openroad_multi_corner,
)
from test_post_route_sta_derived_input_delay import _stub_derived
from test_post_route_sta_io_delay_clock import _CLOCKS, _DECLARED

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TT, _SS = "tt_025C_1v80", "ss_100C_1v60"
_CORNERS = [_TT, _SS]
#: An async reset release window that widens on the slow corner.
_RST = {_TT: 0.05, _SS: 0.2}
_FIELD = "request.constraints.input_delays['rst_n'].min_ns"
_PORT = "[dict get $klt_ports_by_name {}]"
_TT_MIN = f"set_input_delay -min 0.05 -clock clk {_PORT.format('rst_n')}"
_SS_MIN = f"set_input_delay -min 0.2 -clock clk {_PORT.format('rst_n')}"


def _delay_lines(script: str) -> list[str]:
    return [line for line in script.splitlines() if "set_" in line and "_delay" in line]


def _constraints(**extra) -> dict:
    """The single-clock shorthand plus the per-port maps under test."""
    return {"clock_port": "clk", "clock_period_ns": 2.0, **extra}


# -- validation ------------------------------------------------------------- #


def _validate(entry):
    return post_route_sta._validate_port_delay_maps(
        {"input_delays": {"rst_n": entry}}, "clk", corners=_CORNERS
    )[0]


def test_map_bound_is_accepted_and_kept_as_validated():
    inputs, outputs = post_route_sta._validate_port_delay_maps(
        {
            "input_delays": {"rst_n": {"min_ns": _RST, "max_ns": 0.5}},
            "output_delays": {"q": {"max_ns": _RST, "clock": "dqs"}},
        },
        "clk",
        _DECLARED,
        _CORNERS,
    )
    assert inputs == {"rst_n": {"min_ns": _RST, "max_ns": 0.5}}
    assert outputs == {"q": {"max_ns": _RST, "clock": "dqs"}}


def test_map_values_may_be_negative_and_are_normalised_to_float():
    assert _validate({"min_ns": {_TT: -0.5, _SS: -1}}) == {
        "rst_n": {"min_ns": {_TT: -0.5, _SS: -1.0}}
    }


@pytest.mark.parametrize(
    ("bound", "message"),
    [
        ({_TT: 0.1}, "missing corner(s): ss_100C_1v60"),
        ({_TT: 0.1, _SS: 0.2, "ff": 0.3}, "unknown corner(s): ff"),
        ({}, "corner map must name at least one corner"),
    ],
)
def test_map_key_errors_name_the_port_and_the_bound(bound, message):
    with pytest.raises(PostRouteStaError) as exc:
        _validate({"min_ns": bound})
    assert str(exc.value).startswith(f"{_FIELD} ")
    assert message in str(exc.value)


def test_map_without_pdk_corners_is_a_request_error():
    with pytest.raises(PostRouteStaError) as exc:
        post_route_sta._validate_port_delay_maps(
            {"output_delays": {"q": {"max_ns": _RST}}}, "clk"
        )
    assert str(exc.value) == (
        "request.constraints.output_delays['q'].max_ns is a per-corner map, "
        "which requires request.pdk.corners"
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(True, id="bool"),
        pytest.param("0.1", id="string"),
        pytest.param(None, id="null"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param({_SS: 0.1}, id="nested-map"),
        pytest.param([0.1], id="list"),
    ],
)
def test_map_values_follow_the_scalar_bound_rules(value):
    with pytest.raises(PostRouteStaError) as exc:
        _validate({"min_ns": {_TT: value, _SS: 0.2}})
    assert str(exc.value).startswith(f"{_FIELD}['{_TT}'] must be a finite number")


@pytest.mark.parametrize(
    ("entry", "offending"),
    [
        pytest.param(
            {"min_ns": {_TT: 0.1, _SS: 0.3}, "max_ns": {_TT: 0.5, _SS: 0.2}},
            (0.3, 0.2),
            id="map-against-map",
        ),
        pytest.param(
            {"min_ns": 0.1, "max_ns": {_TT: 0.5, _SS: 0.05}},
            (0.1, 0.05),
            id="scalar-against-map",
        ),
        pytest.param(
            {"min_ns": {_TT: 0.1, _SS: 0.3}, "max_ns": 0.2},
            (0.3, 0.2),
            id="map-against-scalar",
        ),
    ],
)
def test_min_le_max_is_enforced_for_every_corner(entry, offending):
    """Only the slow corner breaks the order in every case; the error names
    it and the two values that cross there."""
    low, high = offending
    with pytest.raises(PostRouteStaError) as exc:
        _validate(entry)
    assert str(exc.value) == (
        f"{_FIELD} ({low}) must not exceed max_ns ({high}) at corner {_SS!r}"
    )


def test_scalar_bounds_keep_their_error_wording():
    with pytest.raises(PostRouteStaError) as exc:
        _validate({"min_ns": 0.5, "max_ns": 0.1})
    assert str(exc.value) == f"{_FIELD} (0.5) must not exceed max_ns (0.1)"


def test_bounds_that_hold_on_every_corner_are_accepted():
    high = {_TT: 0.5, _SS: 0.2}
    assert _validate({"min_ns": _RST, "max_ns": high}) == {
        "rst_n": {"min_ns": _RST, "max_ns": high}
    }
    assert _validate({"min_ns": 0.01, "max_ns": high}) == {
        "rst_n": {"min_ns": 0.01, "max_ns": high}
    }
    assert _validate({"min_ns": _RST, "max_ns": 0.5}) == {
        "rst_n": {"min_ns": _RST, "max_ns": 0.5}
    }


def test_run_sta_map_error_precedes_the_engine(tmp_path, monkeypatch):
    """A missing corner is a request error raised before any engine run."""
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(input_delays={"rst_n": {"min_ns": {_TT: 0.1}}}),
    )
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    with pytest.raises(PostRouteStaError, match="missing corner"):
        run_sta(request_path)
    assert calls == []


def test_run_sta_map_needs_pdk_corners(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(output_delays={"q": {"max_ns": _RST}}),
    )
    with pytest.raises(PostRouteStaError, match="requires request.pdk.corners"):
        run_sta(request_path)


# -- emission --------------------------------------------------------------- #


def _two_corner_scripts(tmp_path, monkeypatch, constraints) -> dict[str, str]:
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=constraints
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert report["status"] == "ok"
    return {
        corner: _sta_script_text(tmp_path, f"sta_top__{corner}.tcl")
        for corner in _CORNERS
    }


def test_each_corner_session_emits_its_own_value(tmp_path, monkeypatch):
    scripts = _two_corner_scripts(
        tmp_path,
        monkeypatch,
        _constraints(
            input_delays={"rst_n": {"min_ns": _RST, "max_ns": 0.5}},
            output_delays={"q": {"max_ns": {_TT: 0.4, _SS: 0.6}}},
        ),
    )
    rst, q = _PORT.format("rst_n"), _PORT.format("q")
    expected = {
        _TT: [
            f"set_input_delay -min 0.05 -clock clk {rst}",
            f"set_input_delay -max 0.5 -clock clk {rst}",
            f"set_output_delay -max 0.4 -clock clk {q}",
        ],
        _SS: [
            f"set_input_delay -min 0.2 -clock clk {rst}",
            f"set_input_delay -max 0.5 -clock clk {rst}",
            f"set_output_delay -max 0.6 -clock clk {q}",
        ],
    }
    for corner in _CORNERS:
        # exactly the corner's own lines: its mapped bounds, the shared
        # scalar bound, and nothing of the map itself
        assert _delay_lines(scripts[corner]) == expected[corner]


def test_the_report_echoes_the_map_in_the_request_shape(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(
            input_delays={"rst_n": {"min_ns": _RST, "max_ns": 0.5}}
        ),
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert report["io_constraints"]["input_delays"] == {
        "rst_n": {"min_ns": _RST, "max_ns": 0.5}
    }
    assert all("io_constraints" not in entry for entry in report["corners"])


def test_map_bound_applies_on_every_interconnect_corner(tmp_path, monkeypatch):
    """The interconnect axis multiplies the sessions: each liberty corner's
    value reaches both of its SPEF sessions, and only those."""
    spef = {"nom": "nom.spef", "max": "max.spef"}
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        spef=spef,
        constraints=_constraints(input_delays={"rst_n": {"min_ns": _RST}}),
    )
    for name in spef.values():
        (tmp_path / name).write_text(_spef_text(), encoding="utf-8")
    script_paths = _stub_openroad_matrix(monkeypatch)
    run_sta(request_path)
    assert len(script_paths) == 4
    seen = []
    for path in script_paths:
        script = Path(path).read_text(encoding="utf-8")
        corner = next(c for c in _CORNERS if f"__{c}.lib" in script)
        assert (_TT_MIN in script, _SS_MIN in script) == (
            corner == _TT,
            corner == _SS,
        )
        seen.append(
            (
                corner,
                script.split("read_spef ")[1].split()[0].rsplit("/", 1)[1],
            )
        )
    assert sorted(seen) == sorted(
        (corner, name) for corner in _CORNERS for name in spef.values()
    )


def test_derived_input_uses_the_reference_outputs_corner_bound(tmp_path, monkeypatch):
    inputs = {"d_in": {"after_port": "d_out", "delay_ns": 0.25}}
    outputs = {"d_out": {"max_ns": _RST}}
    (tmp_path / "c.sdc").write_text(
        "create_clock -period 2.0 [get_ports clk]\n"
        "set_input_delay 0.6 -clock clk [get_ports d_in]\n"
        "set_output_delay -max 0.2 -clock clk [get_ports d_out]\n",
        encoding="utf-8",
    )
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(input_delays=inputs, output_delays=outputs),
        sdc_check={"path": "c.sdc"},
    )
    _stub_derived(monkeypatch)
    report = run_sta(request_path)
    assert report["io_constraints"]["output_delays"] == outputs
    drift = report["sdc_drift"]
    assert drift["mismatches"] == []
    assert [row["subject"] for row in drift["not_compared"]] == ["d_in"]
    for corner, bound in _RST.items():
        script = _sta_script_text(tmp_path, f"sta_top__{corner}.tcl")
        assert (
            f"set_output_delay -max {bound} -clock clk {_PORT.format('d_out')}"
            in script
        )
        assert f"set klt_derived_outputs [list [list d_out -max {bound} clk]]" in script


def test_entry_clock_keeps_working_beside_a_map_bound(tmp_path, monkeypatch):
    bit = _PORT.format("d\\[0\\]")
    scripts = _two_corner_scripts(
        tmp_path,
        monkeypatch,
        {
            "clocks": _CLOCKS,
            "input_delays": {"d[0]": {"clock": "dqs", "min_ns": _RST, "max_ns": 0.5}},
        },
    )
    for corner, low in ((_TT, 0.05), (_SS, 0.2)):
        script = scripts[corner]
        assert f"set_input_delay -min {low} -clock dqs {bit}" in script
        assert f"set_input_delay -max 0.5 -clock dqs {bit}" in script
        assert (
            f"set_input_delay -min {0.2 if corner == _TT else 0.05} -clock"
            not in script
        )
        assert f"-clock clk {bit}" not in script


def test_verilog_mode_emits_each_corner_value(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": _CORNERS},
        constraints=_constraints(input_delays={"rst_n": {"min_ns": _RST}}),
    )
    # the verilog setup fabricates the nominal liberty only
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert report["geometry_source"] == "netlist_estimate"
    tt = _sta_script_text(tmp_path, f"sta_top__{_TT}.tcl")
    ss = _sta_script_text(tmp_path, f"sta_top__{_SS}.tcl")
    assert _TT_MIN in tt and _SS_MIN not in tt
    assert _SS_MIN in ss and _TT_MIN not in ss


def test_scalar_bounds_reach_every_session_unchanged(tmp_path, monkeypatch):
    """A scalar-only request hands the very objects it validated to every
    session, so its Tcl is the pre-#11280 one."""
    scalar = {"rst_n": {"min_ns": 0.05, "max_ns": 0.5, "clock": "clk"}}
    for corner in (None, _SS):
        assert delays_for_corner(scalar, None, corner) == (scalar, None)
        assert delays_for_corner(scalar, None, corner)[0] is scalar
    assert delays_for_corner(None, scalar, None) == (None, scalar)
    scripts = _two_corner_scripts(
        tmp_path,
        monkeypatch,
        {
            "clocks": _CLOCKS,
            "input_delays": scalar,
            "output_delays": {"q": {"max_ns": 0.4}},
        },
    )
    for script in scripts.values():
        rst = _PORT.format("rst_n")
        assert f"set_input_delay -min 0.05 -clock clk {rst}" in script
        assert f"set_input_delay -max 0.5 -clock clk {rst}" in script
        assert f"set_output_delay -max 0.4 -clock clk {_PORT.format('q')}" in script
        assert len(_delay_lines(script)) == 3


def test_resolving_a_map_leaves_the_validated_entry_alone():
    mapped = {"rst_n": {"min_ns": _RST, "max_ns": 0.5, "clock": "clk"}}
    assert delays_for_corner(mapped, None, _SS) == (
        {"rst_n": {"min_ns": 0.2, "max_ns": 0.5, "clock": "clk"}},
        None,
    )
    assert mapped == {"rst_n": {"min_ns": _RST, "max_ns": 0.5, "clock": "clk"}}


# -- sdc_check -------------------------------------------------------------- #

_SDC_CLOCK = "create_clock -name clk -period 2.0 [get_ports clk]\n"
# (the request field, the SDC command, a port, the bound each entry maps)
_DIRECTIONS = [
    ("input_delays", "set_input_delay", "rst_n", "min"),
    ("output_delays", "set_output_delay", "q", "max"),
]


def _drift(tmp_path, sdc, **kw):
    path = tmp_path / "c.sdc"
    path.write_text(sdc, encoding="utf-8")
    args = dict(
        request_dir=str(tmp_path),
        clocks=[{"port": "clk", "period_ns": 2.0}],
        clock_port="clk",
        input_delay_ns=None,
        output_delay_ns=None,
        input_delays=None,
        output_delays=None,
        clock_uncertainty=None,
    )
    args.update(kw)
    return sdc_drift_block(str(path), **args)


@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
@pytest.mark.parametrize("corner", _CORNERS)
def test_sdc_value_equal_to_any_corner_is_a_match(tmp_path, direction, corner):
    field, command, port, bound = direction
    out = _drift(
        tmp_path,
        _SDC_CLOCK
        + f"{command} -{bound} {_RST[corner]} -clock clk [get_ports {port}]\n",
        **{field: {port: {f"{bound}_ns": _RST}}},
    )
    assert out["status"] == "match"
    assert out["mismatches"] == []


@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
def test_sdc_value_equal_to_no_corner_is_drift_naming_the_map(tmp_path, direction):
    field, command, port, bound = direction
    out = _drift(
        tmp_path,
        _SDC_CLOCK + f"{command} -{bound} 0.11 -clock clk [get_ports {port}]\n",
        **{field: {port: {f"{bound}_ns": _RST}}},
    )
    assert out["status"] == "drift"
    # as for a scalar bound, one record per direction, both naming the map
    assert [
        (m["command"], m["subject"], m["sdc_value"], m["request_value"], m["bound"])
        for m in out["mismatches"]
    ] == [(command, port, 0.11, _RST, bound)] * 2
    (sourced,) = [m for m in out["mismatches"] if "line" in m]
    assert sourced["line"] == 2


@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
def test_mapped_bound_no_sdc_line_covers_is_drift(tmp_path, direction):
    """Request -> SDC: a bound no line sets is drift whatever the corner,
    reported once, with the map as the request's value."""
    field, command, port, bound = direction
    out = _drift(tmp_path, _SDC_CLOCK, **{field: {port: {f"{bound}_ns": _RST}}})
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        {
            "command": command,
            "subject": port,
            "sdc_value": None,
            "request_value": _RST,
            "bound": bound,
        }
    ]


def test_run_sta_sdc_check_reads_a_mapped_bound(tmp_path, monkeypatch):
    (tmp_path / "c.sdc").write_text(
        _SDC_CLOCK
        + f"set_input_delay -min {_RST[_SS]} -clock clk [get_ports rst_n]\n"
        + "set_input_delay -max 0.5 -clock clk [get_ports rst_n]\n",
        encoding="utf-8",
    )
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        sdc_check={"path": "c.sdc"},
        constraints=_constraints(
            input_delays={"rst_n": {"min_ns": _RST, "max_ns": 0.5}}
        ),
    )
    _stub_openroad_multi_corner(monkeypatch)
    report = run_sta(request_path)
    assert report["sdc_drift"]["status"] == "match"
    assert report["sdc_drift"]["mismatches"] == []
