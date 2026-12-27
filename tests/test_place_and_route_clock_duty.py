"""Per-clock duty cycle for ``klt place-and-route`` (issue #11014).

``constraints.clock_duty_pct`` (the single-clock shorthand, with or without a
``clock_port``) and ``duty_pct`` on a ``constraints.clocks[]`` root are the
clock's high time as a percentage of its period, in ``klt sta``'s scalar
form (issue #11013). Every session that declares the clock -- the four
stages, the post-route corner sweep and the optional ``post_route_spef``
timing session -- emits ``create_clock ... -waveform {0 <period * duty / 100>}``
for a clock that declares one, and the previous Tcl byte for byte for a clock
that does not. The declared duty is echoed as ``duty_pct`` on the matching
``clock_roots[]`` row, and -- since a port-less clock has no such row -- as a
top-level ``virtual_clock`` object.
"""

from __future__ import annotations

import re

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_request import _validate_constraints
from test_place_and_route import (
    _STAGE_METRICS,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCKS = [{"port": "clk_a", "period_ns": 40}, {"port": "clk_b", "period_ns": 80}]

_DUTY_SESSIONS = ("floorplan", "place", "cts", "route", "route_corners", "route_spef")

#: The three request forms, a declared duty on the primary and on a secondary
#: root (a 10 ns clock at 45 % falls at 4.5 ns): the constraints, the
#: ``create_clock`` lines, the ``clock_roots[]`` echo as ``(port, duty_pct)``
#: and -- for the port-less form, which has no ``clock_roots`` row -- the
#: top-level ``virtual_clock``. The ``clocks`` forms are mixed: a clock that
#: omits its duty keeps the engine's default waveform.
_DUTY_FORMS = [
    pytest.param(
        {"clock_port": "clk", "clock_period_ns": 10.0, "clock_duty_pct": 45},
        ["create_clock -name clk -period 10.0 -waveform {0 4.5} $klt_root"],
        [("clk", 45.0)],
        None,
        None,
        id="shorthand-port",
    ),
    pytest.param(
        {"clock_period_ns": 10.0, "clock_duty_pct": 45},
        ["create_clock -name klt_virtual_clk -period 10.0 -waveform {0 4.5}"],
        [],
        {"name": "klt_virtual_clk", "period_ns": 10.0, "duty_pct": 45.0},
        None,
        id="shorthand-virtual",
    ),
    pytest.param(
        {
            "clocks": [
                {"port": "clk_a", "period_ns": 10.0, "duty_pct": 45},
                {"port": "clk_b", "period_ns": 80},
            ]
        },
        [
            "create_clock -name clk_a -period 10.0 -waveform {0 4.5} $klt_root",
            "create_clock -name clk_b -period 80.0 $klt_root",
        ],
        [("clk_a", 45.0), ("clk_b", None)],
        None,
        {"clk_a": 10, "clk_b": 80},
        id="clocks-primary-duty",
    ),
    pytest.param(
        {
            "clocks": [
                {"port": "clk_a", "period_ns": 40},
                {"port": "clk_b", "period_ns": 80.0, "duty_pct": 25},
            ]
        },
        [
            "create_clock -name clk_a -period 40.0 $klt_root",
            "create_clock -name clk_b -period 80.0 -waveform {0 20.0} $klt_root",
        ],
        [("clk_a", None), ("clk_b", 25.0)],
        None,
        {"clk_a": 40, "clk_b": 80},
        id="clocks-secondary-duty",
    ),
]


def _run_every_session(tmp_path, monkeypatch, constraints, periods=None):
    """A stubbed run through ``route`` with ``post_route_spef``, returning the
    response and each retained script by ``pnr_gcd_<session>`` stem. The two
    declared ports' inventory rows are reported at ``periods``."""
    request = _setup_success_env(
        tmp_path, monkeypatch, constraints=constraints, post_route_spef=True
    )
    measured = {
        f"clock__{field}__{port.encode('utf-8').hex()}": value
        for port, period in (periods or {}).items()
        for field, value in (("period_ns", period), ("registers", 1))
    }
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        stage_metrics={s: {**m, **measured} for s, m in _STAGE_METRICS.items()},
    )
    _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request)
    scripts = {
        p.stem: p.read_text()
        for p in (tmp_path / ".klt/place-and-route").glob("pnr_*.tcl")
    }
    return report, scripts


@pytest.mark.parametrize(
    ("constraints", "lines", "echo", "virtual_clock", "periods"), _DUTY_FORMS
)
def test_every_session_emits_the_declared_duty(
    tmp_path, monkeypatch, constraints, lines, echo, virtual_clock, periods
):
    report, scripts = _run_every_session(tmp_path, monkeypatch, constraints, periods)
    assert report["status"] == "ok"
    assert {f"pnr_gcd_{s}" for s in _DUTY_SESSIONS} <= scripts.keys()
    for session in _DUTY_SESSIONS:
        tcl = scripts[f"pnr_gcd_{session}"]
        for line in lines:
            assert line in tcl, session
        # Only the clocks that declared a duty get a waveform.
        assert tcl.count("-waveform") == sum("-waveform" in line for line in lines)
    # The declared duty rides the matching clock_roots[] row, at top level
    # and on every stage; a clock without one gains no key.
    for stage in [report, *report["stages"]]:
        assert [
            (row["port"], row.get("duty_pct")) for row in stage["clock_roots"]
        ] == echo
    assert report.get("virtual_clock") == virtual_clock


_BAD_DUTIES = [
    True,
    False,
    "45",
    float("nan"),
    float("inf"),
    10**400,
    0,
    100,
    -1,
    100.5,
    {"tt": 45},
    [45],
]


_DUTY_SITES = [
    pytest.param(
        lambda period, duty: {
            "clock_port": "clk",
            "clock_period_ns": period,
            "clock_duty_pct": duty,
        },
        "request.constraints.clock_duty_pct",
        id="shorthand-port",
    ),
    pytest.param(
        lambda period, duty: {"clock_period_ns": period, "clock_duty_pct": duty},
        "request.constraints.clock_duty_pct",
        id="shorthand-virtual",
    ),
    pytest.param(
        lambda period, duty: {
            "clocks": [{"port": "clk_a", "period_ns": period, "duty_pct": duty}]
        },
        "request.constraints.clocks[0].duty_pct",
        id="clocks-primary",
    ),
    pytest.param(
        lambda period, duty: {
            "clocks": [
                {"port": "clk_a", "period_ns": 10},
                {"port": "clk_b", "period_ns": period, "duty_pct": duty},
            ]
        },
        "request.constraints.clocks[1].duty_pct",
        id="clocks-secondary",
    ),
]


@pytest.mark.parametrize("duty", _BAD_DUTIES)
@pytest.mark.parametrize("build,field", _DUTY_SITES)
def test_invalid_duty_is_a_request_error_naming_the_field(build, field, duty):
    """A boolean, a string, a non-finite number, 0, 100, anything outside the
    open interval and a ``klt sta`` per-corner map are all refused the same
    way, before any engine runs."""
    message = f"{field} must be a number strictly between 0 and 100"
    with pytest.raises(PlaceAndRouteError, match=re.escape(message)):
        _validate_constraints(build(10, duty))


@pytest.mark.parametrize("build,field", _DUTY_SITES)
@pytest.mark.parametrize(
    "period,duty,falling_edge",
    [
        pytest.param(0.1, 99.99999999999999, "0.09999999999999999", id="rounding"),
        pytest.param(1e307, 45, "4.5e+306", id="intermediate-overflow"),
        pytest.param(1e307, 5e-324, "4.940656458412465e-19", id="subnormal-duty"),
    ],
)
def test_representable_falling_edge_is_emitted(
    build, field, period, duty, falling_edge
):
    clocks, *_ = _validate_constraints(build(period, duty))
    tcl = "\n".join(clocks.declaration_lines())
    assert f"-period {period} -waveform {{0 {falling_edge}}}" in tcl


@pytest.mark.parametrize("build,field", _DUTY_SITES)
@pytest.mark.parametrize(
    "period,duty,problem",
    [
        pytest.param(10, "45", "must be a number", id="invalid-duty"),
        pytest.param(10, 5e-324, "falling edge", id="zero-high-time"),
        pytest.param(1.5e-323, 99, "falling edge", id="zero-low-time"),
    ],
)
def test_bad_duty_is_refused_before_the_engine(
    tmp_path, monkeypatch, build, field, period, duty, problem
):
    def refuse_run(cmd, **kwargs):
        pytest.fail(f"OpenROAD was invoked before the duty was refused: {cmd}")

    patch_openroad_run(monkeypatch, refuse_run)
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints=build(period, duty),
    )
    with pytest.raises(PlaceAndRouteError, match=re.escape(field) + ".*" + problem):
        run_place_and_route(request_path)


def test_shorthand_duty_cannot_be_combined_with_the_clocks_list():
    with pytest.raises(
        PlaceAndRouteError, match="clocks cannot be combined with clock_duty_pct"
    ):
        _validate_constraints({"clocks": CLOCKS, "clock_duty_pct": 45})
    # A null duty is no duty: the list is accepted as if the key were absent.
    clocks, *_ = _validate_constraints({"clocks": CLOCKS, "clock_duty_pct": None})
    assert clocks.roots == (("clk_a", 40.0, None), ("clk_b", 80.0, None))


_OMITTED_OR_NULL = [
    pytest.param(
        {"clock_port": "clk", "clock_period_ns": 10},
        {"clock_port": "clk", "clock_period_ns": 10, "clock_duty_pct": None},
        "create_clock -name clk -period 10.0 $klt_root",
        id="shorthand-port",
    ),
    pytest.param(
        {"clock_period_ns": 10},
        {"clock_period_ns": 10, "clock_duty_pct": None},
        "create_clock -name klt_virtual_clk -period 10.0",
        id="shorthand-virtual",
    ),
    pytest.param(
        {"clocks": CLOCKS},
        {"clocks": [{**CLOCKS[0], "duty_pct": None}, CLOCKS[1]]},
        "create_clock -name clk_a -period 40.0 $klt_root",
        id="clocks",
    ),
]


@pytest.mark.parametrize(("omitted", "null", "line"), _OMITTED_OR_NULL)
def test_omitted_or_null_duty_keeps_the_previous_tcl_and_response(omitted, null, line):
    before, *_ = _validate_constraints(omitted)
    explicit, *_ = _validate_constraints(null)
    assert explicit == before
    tcl = "\n".join(explicit.declaration_lines())
    assert line in tcl
    assert "-waveform" not in tcl
    metrics = {
        f"clock__{field}__{port.encode('utf-8').hex()}": value
        for port in explicit.ports
        for field, value in (("period_ns", 10.0), ("registers", 1))
    }
    roots = explicit.inventory(metrics)
    assert all("duty_pct" not in row for row in roots)
    response = explicit.response_inventory(
        {"clock_mode": "ideal", "clock_roots": roots, "unclocked_registers": 0}
    )
    assert "virtual_clock" not in response
    assert "duty_pct" not in str(response)


def test_request_without_clocks_still_declares_nothing():
    clocks, *_ = _validate_constraints({})
    assert clocks.declaration_lines() == []
    assert "virtual_clock" not in clocks.response_inventory(
        {"clock_mode": "ideal", "clock_roots": [], "unclocked_registers": None}
    )
