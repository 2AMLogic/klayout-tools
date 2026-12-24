"""Per-clock duty cycle for `klt sta` (issue #11013).

`constraints.clock_duty_pct` (the single-clock shorthand) and `duty_pct` on
a `constraints.clocks[]` / `constraints.virtual_clocks[]` entry declare the
clock's high time as a percentage of its period. Every declaration form
emits `create_clock ... -waveform {0 <period * duty_pct / 100>}` and is
echoed in `clock_targets`; a clock without one keeps the engine's 50 %
default and its previous Tcl byte for byte.

Covers validation at all three sites (a scalar, or a per-corner map checked
against `pdk.corners`, each refused before the engine runs), the emission
in every corner session, the `clock_targets` echo, and -- against a live
engine -- the opposite-edge setup slack and the min-pulse-width check
moving with the declared duty.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_multi_corner_env,
    _setup_success_env,
    _sta_script_text,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PC = ("tt_025C_1v80", "ss_100C_1v60")


def _shorthand(duty):
    return {"clock_port": "clk", "clock_period_ns": 2.0, "clock_duty_pct": duty}


def _clocks(duty):
    return {"clocks": [{"port": "clk", "period_ns": 2.0, "duty_pct": duty}]}


def _virtual(duty):
    return {
        "clock_port": "clk",
        "clock_period_ns": 2.0,
        "virtual_clocks": [{"name": "ext", "period_ns": 4.0, "duty_pct": duty}],
    }


#: Every declaration site: the constraints built from one duty value, the
#: request path a bad value is named by, and the path its per-corner map is
#: named by when its keys do not match `pdk.corners`.
_SHORT_WHERE = "request.constraints.clock_duty_pct"
_PRIMARY_MAP = r"request\.constraints\.clocks \(clock 'clk'\)\.duty_pct"
_VIRTUAL_MAP = r"request\.constraints\.virtual_clocks \(clock 'ext'\)\.duty_pct"
_SITES = [
    pytest.param(_shorthand, _SHORT_WHERE, _PRIMARY_MAP, id="shorthand"),
    pytest.param(
        _clocks,
        r"request\.constraints\.clocks\[0\]\.duty_pct",
        _PRIMARY_MAP,
        id="clocks",
    ),
    pytest.param(
        _virtual,
        r"request\.constraints\.virtual_clocks\[0\]\.duty_pct",
        _VIRTUAL_MAP,
        id="virtual",
    ),
]

_NOT_A_NUMBER = "must be a number strictly between 0 and 100"
_OUT_OF_RANGE = "must be strictly between 0 and 100"

_BAD_DUTIES = [
    pytest.param(True, _NOT_A_NUMBER, id="true"),
    pytest.param(False, _NOT_A_NUMBER, id="false"),
    pytest.param("45", _NOT_A_NUMBER, id="string"),
    pytest.param([45], _NOT_A_NUMBER, id="array"),
    pytest.param(10**400, _NOT_A_NUMBER, id="int-too-large-for-a-float"),
    # Bare NaN / Infinity literals, which the JSON reader accepts (#10237).
    pytest.param(float("inf"), _NOT_A_NUMBER, id="Infinity"),
    pytest.param(float("-inf"), _NOT_A_NUMBER, id="-Infinity"),
    pytest.param(float("nan"), _NOT_A_NUMBER, id="NaN"),
    pytest.param(0, _OUT_OF_RANGE, id="zero"),
    pytest.param(100, _OUT_OF_RANGE, id="hundred"),
    pytest.param(-5, _OUT_OF_RANGE, id="negative"),
    pytest.param(120, _OUT_OF_RANGE, id="over-hundred"),
]


def _validate(constraints: dict) -> None:
    """The two validation calls `run_sta` makes before any engine run."""
    post_route_sta._validate_constraints(constraints)
    post_route_sta._validate_clock_extras(constraints)


# -- validation ------------------------------------------------------------- #


@pytest.mark.parametrize("duty, message", _BAD_DUTIES)
@pytest.mark.parametrize("build, where, map_where", _SITES)
def test_bad_duty_is_a_request_error_naming_the_field(
    build, where, map_where, duty, message
):
    """A boolean, a non-number or an out-of-range duty is refused at the
    field, at every declaration site."""
    with pytest.raises(PostRouteStaError, match=where + ".*" + message):
        _validate(build(duty))


@pytest.mark.parametrize("build, where, map_where", _SITES)
def test_empty_duty_map_is_a_request_error(build, where, map_where):
    with pytest.raises(PostRouteStaError, match=where + " corner map must name"):
        _validate(build({}))


@pytest.mark.parametrize("build, where, map_where", _SITES)
def test_bad_duty_map_value_names_the_corner(build, where, map_where):
    duty = {_PC[0]: 45.0, _PC[1]: 100}
    with pytest.raises(
        PostRouteStaError,
        match=where + r"\['ss_100C_1v60'\] " + _OUT_OF_RANGE,
    ):
        _validate(build(duty))


@pytest.mark.parametrize("build, where, map_where", _SITES)
@pytest.mark.parametrize(
    "duty, corners, message",
    [
        ({_PC[0]: 45.0}, list(_PC), "missing corner"),
        ({_PC[0]: 45.0, _PC[1]: 45.0, "ff": 45.0}, list(_PC), "unknown corner"),
        ({_PC[0]: 45.0, _PC[1]: 45.0}, None, "requires request.pdk.corners"),
    ],
)
def test_duty_map_key_mismatch_is_a_named_error(
    build, where, map_where, duty, corners, message
):
    """A duty map follows the ``period_ns`` rule: its keys must equal the
    ``pdk.corners`` names exactly, and it needs ``pdk.corners`` at all."""
    port, period, primary_duty, _, _ = post_route_sta._validate_constraints(build(duty))
    extras = post_route_sta._validate_clock_extras(build(duty))
    with pytest.raises(PostRouteStaError, match=map_where + ".*" + message):
        post_route_sta.check_period_maps(period, extras, port, corners, primary_duty)


@pytest.mark.parametrize("build, where, map_where", _SITES)
def test_bad_duty_is_refused_before_the_engine(
    tmp_path, monkeypatch, build, where, map_where
):
    """The refusal precedes OpenROAD's version probe and any session run."""

    def refuse_run(cmd, **kwargs):
        pytest.fail(f"OpenROAD was invoked before the duty was refused: {cmd}")

    patch_openroad_run(monkeypatch, refuse_run)
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=build(0))
    with pytest.raises(PostRouteStaError, match=where):
        run_sta(request_path)


def test_shorthand_duty_cannot_be_combined_with_the_clocks_list():
    """Like ``clock_port`` / ``clock_period_ns``: the shorthand duty names the
    one shorthand clock, so it has no clock to qualify next to a list."""
    constraints = {"clocks": [{"port": "clk", "period_ns": 2.0}], "clock_duty_pct": 45}
    with pytest.raises(
        PostRouteStaError, match="clocks cannot be combined with clock_duty_pct"
    ):
        post_route_sta._validate_constraints(constraints)


def test_unknown_key_next_to_a_duty_is_still_refused():
    """``duty_pct`` joins the allow-lists; nothing else does."""
    with pytest.raises(
        PostRouteStaError,
        match=r"clocks\[0\] has unknown key\(s\): duty_cycle "
        r"\(allowed: port, period_ns, duty_pct\)",
    ):
        post_route_sta._validate_constraints(
            {"clocks": [{"port": "clk", "period_ns": 2.0, "duty_cycle": 45}]}
        )
    with pytest.raises(
        PostRouteStaError,
        match=r"virtual_clocks\[0\] has unknown key\(s\): duty_cycle "
        r"\(allowed: name, period_ns, duty_pct\)",
    ):
        post_route_sta._validate_clock_extras(
            {
                "clock_port": "clk",
                "clock_period_ns": 2.0,
                "virtual_clocks": [{"name": "ext", "duty_cycle": 45}],
            }
        )


# -- emission and echo ------------------------------------------------------ #


_CLK_PLAIN = "create_clock -name clk -period 2.0 [get_ports clk]"
_CLK_09 = "create_clock -name clk -period 2.0 -waveform {0 0.9} [get_ports clk]"
_CLK_08 = "create_clock -name clk -period 2.0 -waveform {0 0.8} [get_ports clk]"
_CLK_DUTY_45 = {"port": "clk", "period_ns": 2.0, "duty_pct": 45.0}
_EXT_DUTY_45 = {"name": "ext", "period_ns": 4.0, "duty_pct": 45.0}
_CLK2_DUTY = {"port": "clk2", "period_ns": 4.0, "duty_pct": 55.5}


def _session(tmp_path, monkeypatch, constraints: dict) -> dict:
    """One single-corner stubbed run; returns the response."""
    request_path = _setup_success_env(tmp_path, monkeypatch, constraints=constraints)
    _stub_openroad_success(monkeypatch)
    return run_sta(request_path)


@pytest.mark.parametrize(
    "constraints, lines, targets",
    [
        pytest.param(
            _shorthand(45),
            [_CLK_09],
            {"clocks": [_CLK_DUTY_45], "clock_groups": []},
            id="shorthand",
        ),
        pytest.param(
            {
                "clocks": [
                    {"port": "clk", "period_ns": 2.0, "duty_pct": 45},
                    {"port": "clk2", "period_ns": 4.0, "duty_pct": 55.5},
                ]
            },
            [
                _CLK_09,
                "create_clock -name clk2 -period 4.0 -waveform {0 2.22} "
                "[get_ports clk2]",
            ],
            {
                "clocks": [_CLK_DUTY_45, _CLK2_DUTY],
                "clock_groups": [],
            },
            id="clocks",
        ),
        pytest.param(
            _virtual(45),
            [_CLK_PLAIN, "create_clock -name ext -period 4.0 -waveform {0 1.8}"],
            {
                "clocks": [{"port": "clk", "period_ns": 2.0}],
                "clock_groups": [],
                "virtual_clocks": [_EXT_DUTY_45],
            },
            id="virtual",
        ),
    ],
)
def test_every_declaration_form_emits_its_waveform_and_echoes_the_duty(
    tmp_path, monkeypatch, constraints, lines, targets
):
    report = _session(tmp_path, monkeypatch, constraints)
    script = _sta_script_text(tmp_path).splitlines()
    assert all(line in script for line in lines)
    assert report["clock_targets"] == targets


@pytest.mark.parametrize(
    "constraints",
    [
        pytest.param({"clock_port": "clk", "clock_period_ns": 2.0}, id="omitted"),
        pytest.param(_shorthand(None), id="shorthand-null"),
        pytest.param(_clocks(None), id="clocks-null"),
        pytest.param(_virtual(None), id="virtual-null"),
    ],
)
def test_request_without_a_duty_keeps_the_previous_tcl_and_response(
    tmp_path, monkeypatch, constraints
):
    """Omitted or ``null``: no ``-waveform`` anywhere, the previous
    ``create_clock`` lines, and a ``clock_targets`` without ``duty_pct``."""
    report = _session(tmp_path, monkeypatch, constraints)
    script = _sta_script_text(tmp_path)
    assert "-waveform" not in script
    assert _CLK_PLAIN in script
    assert "duty_pct" not in str(report["clock_targets"])


def test_primary_duty_survives_the_single_entry_clocks_list(tmp_path, monkeypatch):
    """``clocks`` with one entry equals the shorthand (no ``clock_extras``):
    its duty must still reach the primary ``create_clock``."""
    report = _session(tmp_path, monkeypatch, _clocks(45))
    assert _CLK_09 in _sta_script_text(tmp_path)
    assert report["clock_targets"]["clocks"] == [_CLK_DUTY_45]


def _corner_scripts(tmp_path) -> list[list[str]]:
    """The ``create_clock`` lines of each corner's session script, in `_PC` order."""
    return [
        [
            ln
            for ln in _sta_script_text(tmp_path, f"sta_top__{c}.tcl").splitlines()
            if ln.startswith("create_clock")
        ]
        for c in _PC
    ]


def test_corner_duty_and_period_maps_resolve_together(tmp_path, monkeypatch):
    """Each corner's session carries that corner's period and duty, for a
    port clock and a virtual clock alike, and each ``corners[]`` entry
    echoes the resolved pair in its own ``clock_targets``."""
    periods = {_PC[0]: 2.0, _PC[1]: 4.0}
    duties = {_PC[0]: 40.0, _PC[1]: 25.0}
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clocks": [{"port": "clk", "period_ns": periods, "duty_pct": duties}],
            "virtual_clocks": [{"name": "ext", "period_ns": 10.0, "duty_pct": duties}],
        },
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert _corner_scripts(tmp_path) == [
        [
            _CLK_08,
            "create_clock -name ext -period 10.0 -waveform {0 4.0}",
        ],
        [
            "create_clock -name clk -period 4.0 -waveform {0 1.0} [get_ports clk]",
            "create_clock -name ext -period 10.0 -waveform {0 2.5}",
        ],
    ]
    ext = {"name": "ext", "period_ns": 10.0}
    assert report["clock_targets"] == {
        "clocks": [{"port": "clk", "period_ns": periods, "duty_pct": duties}],
        "clock_groups": [],
        "virtual_clocks": [ext | {"duty_pct": duties}],
    }
    assert [e["clock_targets"] for e in report["corners"]] == [
        {
            "clocks": [{"port": "clk", "period_ns": period, "duty_pct": duty}],
            "clock_groups": [],
            "virtual_clocks": [ext | {"duty_pct": duty}],
        }
        for period, duty in ((2.0, 40.0), (4.0, 25.0))
    ]


def test_scalar_duty_composes_with_a_per_corner_period_map(tmp_path, monkeypatch):
    """One duty for every corner, a period per corner: the high time is
    recomputed from that corner's own period in its session, while the echo
    keeps the period map and the scalar duty side by side."""
    periods = {_PC[0]: 2.0, _PC[1]: 4.0}
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": periods,
            "clock_duty_pct": 40,
        },
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert _corner_scripts(tmp_path) == [
        [_CLK_08],
        ["create_clock -name clk -period 4.0 -waveform {0 1.6} [get_ports clk]"],
    ]
    assert report["clock_targets"]["clocks"] == [
        {"port": "clk", "period_ns": periods, "duty_pct": 40.0}
    ]
    assert [e["clock_targets"]["clocks"] for e in report["corners"]] == [
        [{"port": "clk", "period_ns": 2.0, "duty_pct": 40.0}],
        [{"port": "clk", "period_ns": 4.0, "duty_pct": 40.0}],
    ]


def test_duty_map_with_scalar_periods_still_gives_each_corner_clock_targets(
    tmp_path, monkeypatch
):
    """A duty map alone is a per-corner map: every corner session gets its
    own waveform, and the top-level echo keeps the map form."""
    duties = {_PC[0]: 40.0, _PC[1]: 60.0}
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_shorthand(duties)
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert _corner_scripts(tmp_path) == [
        [_CLK_08],
        ["create_clock -name clk -period 2.0 -waveform {0 1.2} [get_ports clk]"],
    ]
    assert report["clock_targets"]["clocks"] == [
        {"port": "clk", "period_ns": 2.0, "duty_pct": duties}
    ]
    assert [e["clock_targets"]["clocks"] for e in report["corners"]] == [
        [{"port": "clk", "period_ns": 2.0, "duty_pct": 40.0}],
        [{"port": "clk", "period_ns": 2.0, "duty_pct": 60.0}],
    ]


def test_scalar_duty_leaves_corner_entries_without_clock_targets(tmp_path, monkeypatch):
    """With no per-corner map in play, a scalar duty changes neither the
    ``corners[]`` shape nor the one waveform every corner session emits."""
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_shorthand(40)
    )
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert all("clock_targets" not in e for e in report["corners"])
    assert report["clock_targets"]["clocks"] == [
        {"port": "clk", "period_ns": 2.0, "duty_pct": 40.0}
    ]
    assert _corner_scripts(tmp_path) == [[_CLK_08], [_CLK_08]]


# -- live engine (openroad on PATH + PDK_ROOT with sky130A) ------------------ #


#: One rising-edge flop feeding one falling-edge flop on the same clock: the
#: only timed path is the opposite-edge (rise -> fall) setup check, whose
#: capture edge is the declared high time. `sdfrtn_1`'s liberty model carries
#: the `min_pulse_width` arc its inverted clock pin is checked against.
_DUTY_NETLIST = """\
module top(input clk);
  wire q_a, hi, lo;
  sky130_fd_sc_hd__conb_1 tie (.HI(hi), .LO(lo));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(lo), .Q(q_a));
  sky130_fd_sc_hd__sdfrtn_1 ff_b (.CLK_N(clk), .D(q_a), .RESET_B(hi),
                                  .SCE(lo), .SCD(lo), .Q());
endmodule
"""


@_LIVE_ONLY
def test_live_engine_duty_moves_the_opposite_edge_and_the_min_pulse_width(tmp_path):
    """A 20 % duty moves the falling edge of a 1 ns clock from 0.5 ns to
    0.2 ns: the rise -> fall setup check loses exactly that 0.3 ns, and the
    0.2 ns high pulse drops under the library's minimum for `ff_b`'s clock
    pin (0.21229 ns on the pinned deck), which 50 % clears."""
    _write(tmp_path / "top.v", _DUTY_NETLIST)

    def run(**extra) -> dict:
        constraints = {"clock_port": "clk", "clock_period_ns": 1.0, **extra}
        request = {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": constraints,
        }
        return run_sta(
            _write_request(tmp_path / "request.json", request), pdk_variant="sky130A"
        )

    half = run()
    narrow = run(clock_duty_pct=20)

    # The opposite-edge path is the one that moves: ff_a launches on the
    # rising edge, ff_b captures on the falling edge.
    path = half["worst_setup_path"]
    assert (path["status"], path["check_type"]) == ("ok", "setup")
    assert (path["startpoint"], path["endpoint"]) == ("ff_a/Q", "ff_b/D")
    assert abs((half["worst_slack_ns"] - narrow["worst_slack_ns"]) - 0.3) < 1e-4
    assert path["slack_ns"] > narrow["worst_setup_path"]["slack_ns"]
    # The high pulse width: 0.5 ns clears the library minimum, 0.2 ns does not.
    assert half["electrical_checks"]["min_pulse_width"]["violation_count"] == 0
    narrow_width = narrow["electrical_checks"]["min_pulse_width"]
    assert narrow_width["violation_count"] == 1
    assert narrow_width["worst_pin"] == "ff_b/CLK_N"
    assert narrow_width["worst_slack_ns"] == pytest.approx(0.2 - 0.21229, abs=1e-4)
    # Documented limit: `fmax_mhz` is estimated from same-clock, same-edge,
    # single-cycle paths, so it does not follow the declared edges.
    assert narrow["fmax_mhz"] == half["fmax_mhz"]
