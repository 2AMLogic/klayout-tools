"""Analytic tests for ``crossings.reduce`` reductions (issue #56) and the
``pulse_width`` reduction, which is read off the raw samples (#9115)."""

from __future__ import annotations

import math

import pytest

from klayout_tools import sim, sim_crossings
from klayout_tools.sim_crossings_reduce import (
    pulse_width_measurements,
    pulse_widths,
    reduce_crossings,
)
from test_sim_crossings import _rawfile, _stub_ngspice, _write_body, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_periodic_series_has_zero_spread():
    times = [i * 1e-9 for i in range(10)]
    r = reduce_crossings(times, "rise", ["period", "cycle_to_cycle", "tie"])
    assert r["period"]["mean"] == pytest.approx(1e-9)
    assert r["period"]["std"] == pytest.approx(0, abs=1e-18)
    assert r["cycle_to_cycle"]["rms"] == pytest.approx(0, abs=1e-18)
    assert r["tie"]["rms"] == pytest.approx(0, abs=1e-18)
    assert r["period"]["n"] == 9 and r["cycle_to_cycle"]["n"] == 8


def test_linear_drift_is_detrended_by_tie():
    times = [3e-9 + i * 1.25e-9 for i in range(8)]
    r = reduce_crossings(times, "fall", ["tie"])
    assert r["tie"]["rms"] == pytest.approx(0, abs=1e-18)
    assert r["tie"]["fit_period"] == pytest.approx(1.25e-9)


def test_displaced_edge_matches_analytic_values():
    # Five edges at 0..4 ns, edge 2 displaced by +d.
    d = 0.2e-9
    times = [0.0, 1e-9, 2e-9 + d, 3e-9, 4e-9]
    r = reduce_crossings(times, "rise", ["period", "cycle_to_cycle", "tie"])
    # periods: 1, 1+d, 1-d, 1 -> c2c: d, -2d, d
    assert r["cycle_to_cycle"]["peak"] == pytest.approx(2 * d)
    assert r["cycle_to_cycle"]["rms"] == pytest.approx(math.sqrt(6 * d * d / 3))
    # LSQ of a single displaced centre sample: fit is unchanged (centre point
    # has zero index weight), so the residual at i=2 is exactly d and the
    # others shift by -d/5 (intercept): peak-to-peak = d.
    assert r["tie"]["peak_to_peak"] == pytest.approx(d)
    assert r["tie"]["fit_period"] == pytest.approx(1e-9)
    assert r["period"]["max"] - r["period"]["min"] == pytest.approx(2 * d)


def test_either_edge_uses_full_cycle():
    times = [i * 0.5e-9 for i in range(9)]
    r = reduce_crossings(times, "either", ["period", "tie"])
    assert r["period"]["mean"] == pytest.approx(1e-9)
    assert r["tie"]["fit_period"] == pytest.approx(1e-9)


def test_too_few_crossings_omitted_not_zero():
    r = reduce_crossings([0.0, 1e-9], "rise", ["period", "cycle_to_cycle", "tie"])
    assert "omitted" in r["cycle_to_cycle"] and "omitted" in r["tie"]
    assert r["period"]["n"] == 1
    assert "omitted" in reduce_crossings([0.0], "rise", ["period"])["period"]


def test_unknown_reduce_name_refused_by_name():
    body = {"signal": "v(x)", "level": 0.5, "reduce": ["jitter"]}
    with pytest.raises(sim.SimError, match="jitter"):
        sim_crossings.validate_crossings_spec("m", body)
    body["reduce"] = "tie"
    with pytest.raises(sim.SimError, match="list"):
        sim_crossings.validate_crossings_spec("m", body)
    body["reduce"] = ["period", "tie"]
    sim_crossings.validate_crossings_spec("m", body)


def test_reduction_consumes_interpolated_not_nearest_sample_times():
    true_period = 1.0e-6
    dt = 0.07e-6  # coarse grid, ~14 points per cycle, off-commensurate
    n = 400
    scale = [i * dt for i in range(n)]
    values = [math.sin(2 * math.pi * t / true_period) for t in scale]
    out = sim_crossings.find_crossings(scale, values, 0.0, edge="rise")
    r = reduce_crossings(out.times, "rise", ["period"])
    assert abs(r["period"]["mean"] - true_period) < dt / 100
    assert r["period"]["std"] < dt / 20


def test_report_carries_reductions_only_when_set():
    o = sim_crossings.CrossingsOutcome(times=[0.0, 1.0, 2.0], edges=["rise"] * 3)
    assert "reductions" not in o.report()
    o.reductions = reduce_crossings(o.times, "rise", ["tie"])
    assert "tie" in o.report()["reductions"]


# --------------------------------------------------------------------------- #
# pulse_width (issue #9115): durations read off the raw samples
# --------------------------------------------------------------------------- #

#: Crosses 0 at 1, 4, 10 and 13 s: above on [0, 1), [4, 10) and [13, 14].
_PULSE_TRACE = [
    (0.0, 1.0),
    (2.0, -1.0),
    (3.0, -1.0),
    (5.0, 1.0),
    (8.0, 1.0),
    (12.0, -1.0),
    (14.0, 1.0),
]
_PULSE_TIMES = [t for t, _ in _PULSE_TRACE]
_PULSE_VALUES = [v for _, v in _PULSE_TRACE]
_PULSE = {"signal": "v(out)", "level": 0, "from": 0.5, "to": 13.75}
_PULSE_WIDTH = {"n": 3, "min": 0.5, "max": 6.0, "mean": pytest.approx(7.25 / 3)}


def _widths(values, *, edge="rise", level=0.0, scale=None, **window):
    scale = _PULSE_TIMES if scale is None else scale
    widths, error = pulse_widths(scale, values, level, edge=edge, **window)
    assert error is None
    return widths


def test_pulse_width_is_each_interpolated_excursion_clipped_to_the_window():
    assert _widths(_PULSE_VALUES, start=0.5, stop=13.75) == pytest.approx(
        [0.5, 6.0, 0.75]
    )
    assert _widths(_PULSE_VALUES, edge="fall", start=0.5, stop=13.75) == (
        pytest.approx([3.0, 3.0])
    )
    # Without a window, an excursion open at a span edge reaches that edge.
    assert _widths(_PULSE_VALUES) == pytest.approx([1.0, 6.0, 1.0])
    assert _widths(_PULSE_VALUES, edge="fall") == pytest.approx([3.0, 3.0])


@pytest.mark.parametrize(
    ("values", "edge", "window", "expected"),
    [
        pytest.param(
            [3.0] * 3, "rise", {"start": 0.25, "stop": 1.5}, [1.25], id="on-side"
        ),
        pytest.param(
            [3.0] * 3, "fall", {"start": 0.25, "stop": 1.5}, [], id="off-side"
        ),
        pytest.param(
            [-3.0] * 3, "fall", {"start": 0.25, "stop": 1.5}, [1.25], id="below"
        ),
        pytest.param([1.0, 0.0, 0.0, 1.0, 1.0], "rise", {}, [1.0, 2.0], id="plateau"),
        pytest.param([1.0, 0.0, 1.0], "rise", {}, [1.0, 1.0], id="exact-touch"),
        pytest.param([-1.0, 0.0, -1.0], "rise", {}, [], id="touch-only"),
        pytest.param([1.0], "rise", {}, [], id="single-sample"),
    ],
)
def test_pulse_width_edge_cases(values, edge, window, expected):
    """Constant on each side; a plateau at the level contributes no duration
    and separates two excursions; an exact touch likewise."""
    scale = [float(index) for index in range(len(values))]
    assert _widths(values, edge=edge, scale=scale, **window) == pytest.approx(expected)


def test_pulse_width_window_is_clipped_to_the_sampled_span():
    # Linear between samples: a window between two samples, entirely on the
    # selected side, yields one pulse for its full duration.
    ramp = _widths([0.0, 10.0], scale=[0.0, 10.0], level=5.0, start=6.0, stop=8.0)
    assert ramp == pytest.approx([2.0])
    # Straddling the interpolated crossing (5 s) keeps only the time above.
    straddle = _widths([0.0, 10.0], scale=[0.0, 10.0], level=5.0, start=4.0, stop=6.0)
    assert straddle == pytest.approx([1.0])
    # An excursion open at a window edge is clipped, never dropped.
    assert _widths(_PULSE_VALUES, start=-5.0, stop=0.25) == pytest.approx([0.25])
    assert _widths(_PULSE_VALUES, start=13.5, stop=99.0) == pytest.approx([0.5])
    # A window sharing one instant with the span holds no duration.
    assert _widths(_PULSE_VALUES, start=14.0) == []


@pytest.mark.parametrize(
    ("values", "start", "stop"),
    [
        ([1.0, math.nan, 1.0, -1.0], 0.0, 3.0),
        ([math.inf, 1.0, -1.0, -1.0], 0.25, 0.75),
        ([-1.0, 1.0, -1.0, -math.inf], 1.5, 2.5),
    ],
)
def test_nonfinite_sample_needed_for_interpolation_invalidates_width(
    values, start, stop
):
    widths, error = pulse_widths([0, 1, 2, 3], values, 0.0, start=start, stop=stop)
    assert widths == []
    assert error is not None and "non-finite" in error


@pytest.mark.parametrize(
    ("scale", "level"),
    [([0, math.nan, 2], 0.5), ([0, 1, 2], math.nan)],
)
def test_nonfinite_time_or_resolved_level_invalidates_width(scale, level):
    widths, error = pulse_widths(scale, [0, 1, 2], level)
    assert widths == []
    assert error is not None and "non-finite" in error


def test_pulse_ending_at_an_exact_threshold_uses_the_sample_time():
    assert _widths([0.9, 0, 0], scale=[0, 5e-9, 1e-8]) == [5e-9]


@pytest.mark.parametrize(
    "window", [{"start": 20.0, "stop": 30.0}, {"stop": -1.0}, {"start": 14.5}]
)
def test_pulse_width_window_entirely_outside_the_span_is_a_diagnostic(window):
    widths, error = pulse_widths(_PULSE_TIMES, _PULSE_VALUES, 0.0, **window)
    assert widths == []
    assert "] s lies entirely outside the sampled time span [0.0, 14.0] s" in error


def test_pulse_width_reduction_reports_count_min_max_mean_and_zero_when_empty():
    r = reduce_crossings([], "rise", ["pulse_width"], pulse_widths=[0.5, 6.0, 0.75])
    assert r["pulse_width"] == {
        "n": 3,
        "min": 0.5,
        "max": 6.0,
        "mean": pytest.approx(7.25 / 3),
    }
    # No excursion is a gradeable zero, not an omission and not an error.
    assert reduce_crossings([], "rise", ["pulse_width"], pulse_widths=[])[
        "pulse_width"
    ] == {
        "n": 0,
        "min": None,
        "max": 0.0,
        "mean": None,
    }
    # Asked for without the samples it is omitted, like any reduction short
    # of its input -- never a zero that would pass a limit.
    assert "omitted" in reduce_crossings([], "rise", ["pulse_width"])["pulse_width"]
    # Report order follows the vocabulary, not the requested order.
    order = reduce_crossings(
        [], "rise", ["tie", "pulse_width", "period", "cycle_to_cycle"], pulse_widths=[]
    )
    assert list(order) == ["period", "cycle_to_cycle", "tie", "pulse_width"]


@pytest.mark.parametrize(
    "ask", [{"reduce": ["pulse_width"]}, {"value_from": "pulse_width.max"}]
)
def test_either_edge_is_refused_for_pulse_width_by_name(ask):
    body = {"signal": "v(x)", "level": 0.5, "edge": "either", **ask}
    with pytest.raises(sim.SimError) as excinfo:
        sim_crossings.validate_crossings_spec("m", body)
    message = str(excinfo.value)
    assert "measurement 'm'" in message and "pulse_width" in message
    assert "'rise'" in message and "'fall'" in message
    for edge in ("rise", "fall"):
        sim_crossings.validate_crossings_spec("m", {**body, "edge": edge})
    # An unknown name is still refused by name under `either`, and the period
    # reductions keep accepting it.
    with pytest.raises(sim.SimError, match="unknown crossings.reduce name"):
        sim_crossings.validate_crossings_spec("m", {**body, "reduce": ["dwell"]})
    sim_crossings.validate_crossings_spec(
        "m", {"signal": "v(x)", "level": 0.5, "edge": "either", "reduce": ["period"]}
    )


def test_pulse_width_requests_are_found_for_the_runner_feature_detector():
    base = {"signal": "v(x)", "level": 0.5}
    asks = [
        {"name": "a", "crossings": {**base, "reduce": ["tie", "pulse_width"]}},
        {"name": "b", "crossings": {**base, "value_from": "pulse_width.max"}},
    ]
    quiet = [
        {
            "name": "c",
            "crossings": {**base, "reduce": ["period"], "value_from": "period.mean"},
        },
        {
            "name": "d",
            "crossings": {**base, "reduce": "pulse_width", "value_from": None},
        },
        {"name": "e", "spice": ".meas tran e max v(x)"},
        "junk",
        None,
    ]
    assert pulse_width_measurements([*quiet, *asks, *quiet]) == asks


# --------------------------------------------------------------------------- #
# pulse_width through the stubbed corner runner
# --------------------------------------------------------------------------- #


#: The two spellings that ask a transient entry for pulse width.
_ASKS = [
    pytest.param({"reduce": ["pulse_width"]}, id="reduce"),
    pytest.param({"value_from": "pulse_width.max"}, id="selector"),
]


def _run(tmp_path, monkeypatch, crossings, points=_PULSE_TRACE, **extra):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [{"name": "dwell", "crossings": crossings, **extra}],
        },
    )
    # points=None: the signal never resolves, so no rawfile is written.
    _stub_ngspice(monkeypatch, raw=None if points is None else _rawfile(points))
    return sim.run_sim(str(request))


def test_reduce_alone_reports_pulse_width_and_still_grades_the_count(
    tmp_path, monkeypatch
):
    report = _run(
        tmp_path, monkeypatch, {**_PULSE, "reduce": ["period", "pulse_width"]}
    )
    (measurement,) = report["corners"][0]["measurements"]
    assert measurement["crossings"]["times"] == pytest.approx([4.0, 13.0])
    assert (measurement["value"], measurement["status"]) == (2, "pass")
    assert list(measurement["crossings"]["reductions"]) == ["period", "pulse_width"]
    assert measurement["crossings"]["reductions"]["pulse_width"] == _PULSE_WIDTH


def test_pulse_width_spans_the_whole_window_past_the_max_cap(tmp_path, monkeypatch):
    """``max: 1`` returns the first edge alone, so the longest pulse (4 s to
    10 s) lies beyond the returned list -- and is still the maximum."""
    report = _run(
        tmp_path, monkeypatch, {**_PULSE, "reduce": ["pulse_width"], "max": 1}
    )
    series = report["corners"][0]["measurements"][0]["crossings"]
    assert series["times"] == pytest.approx([4.0]) and series["truncated"] is True
    assert series["reductions"]["pulse_width"] == _PULSE_WIDTH


@pytest.mark.parametrize("ask", _ASKS)
def test_pulse_width_window_outside_the_span_is_a_measurement_error(
    tmp_path, monkeypatch, ask
):
    """Either spelling: an error entry, never a 0 s that would pass a limit."""
    report = _run(
        tmp_path,
        monkeypatch,
        {**_PULSE, "from": 20, "to": 30, **ask},
        limits={"max": 6},
    )
    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert (measurement["status"], measurement["value"], measurement["margin"]) == (
        "error",
        None,
        None,
    )
    assert "crossings" not in measurement
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert diagnostic["message"].startswith(
        "measurement 'dwell': crossings.from/to window [20.0, 30.0] s lies entirely "
        "outside the sampled time span [0.0, 14.0] s"
    )


@pytest.mark.parametrize("ask", _ASKS)
@pytest.mark.parametrize("edge", ["rise", "fall"])
def test_nonfinite_waveform_cannot_pass_a_pulse_width_limit(
    tmp_path, monkeypatch, ask, edge
):
    points = [(0.0, math.nan), (1.0, math.nan), (2.0, math.nan)]
    report = _run(
        tmp_path,
        monkeypatch,
        {"signal": "v(out)", "level": 0, "edge": edge, **ask},
        points,
        limits={"max": 0.5},
    )
    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert (measurement["status"], measurement["value"], measurement["margin"]) == (
        "error",
        None,
        None,
    )
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert "non-finite" in diagnostic["message"]


@pytest.mark.parametrize("ask", _ASKS)
def test_nonfinite_samples_beyond_the_window_do_not_change_its_width_or_count(
    tmp_path, monkeypatch, ask
):
    points = [(0, -math.inf), (1, 1), (2, 1), (3, math.nan)]
    crossings = {**_PULSE, "from": 1, "to": 2, **ask}
    report = _run(tmp_path, monkeypatch, crossings, points)
    (measurement,) = report["corners"][0]["measurements"]
    assert measurement["status"] == "pass"
    assert measurement["crossings"]["times"] == []
    assert measurement["crossings"]["reductions"]["pulse_width"]["max"] == 1
    assert measurement["value"] == (1 if "value_from" in ask else 0)


@pytest.mark.parametrize("ask", _ASKS)
@pytest.mark.parametrize(("edge", "first"), [("rise", 0.9), ("fall", -0.9)])
def test_exact_threshold_at_window_start_has_zero_pulse_width(
    tmp_path, monkeypatch, ask, edge, first
):
    points = [(0, first), (5e-9, 0), (1e-8, 0)]
    crossings = {**_PULSE, "edge": edge, "from": "5n", "to": "10n", **ask}
    report = _run(tmp_path, monkeypatch, crossings, points, limits={"max": 0})
    (measurement,) = report["corners"][0]["measurements"]
    width = measurement["crossings"]["reductions"]["pulse_width"]
    assert (width["n"], width["max"]) == (0, 0.0)
    assert (measurement["status"], measurement["value"]) == ("pass", 0.0)


@pytest.mark.parametrize("ask", _ASKS)
def test_pulse_width_on_a_window_entirely_above_the_level(tmp_path, monkeypatch, ask):
    """One pulse for the window's full duration although no edge lies inside
    it: the selector grades that duration, `reduce` alone the (zero) count."""
    high = [(0.0, 1.0), (1.0, 1.0), (2.0, 1.0), (3.0, 1.0)]
    crossings = {"signal": "v(out)", "level": 0, "from": 0.5, "to": 2.25, **ask}
    report = _run(tmp_path, monkeypatch, crossings, high)
    (measurement,) = report["corners"][0]["measurements"]
    assert measurement["crossings"]["times"] == []
    pulse_width = measurement["crossings"]["reductions"]["pulse_width"]
    assert (pulse_width["n"], pulse_width["max"]) == (1, pytest.approx(1.75))
    graded = 1.75 if "value_from" in ask else 0
    assert (measurement["value"], measurement["status"]) == (
        pytest.approx(graded),
        "pass",
    )


@pytest.mark.parametrize("ask", _ASKS)
def test_pulse_width_with_an_unreadable_waveform_is_a_measurement_error(
    tmp_path, monkeypatch, ask
):
    report = _run(tmp_path, monkeypatch, {**_PULSE, **ask}, points=None)
    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert (measurement["status"], measurement["value"]) == ("error", None)
    assert "crossings" not in measurement
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["message"].startswith(
        "measurement 'dwell' produced no crossings series"
    )


@pytest.mark.parametrize("ask", _ASKS)
def test_pulse_width_is_refused_on_a_dc_sweep_before_any_run(tmp_path, ask):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "dc", "args": "V1 0 4 0.5"},
            "measurements": [
                {"name": "d", "crossings": {"signal": "v(out)", "level": 0.5, **ask}}
            ],
        },
    )
    with pytest.raises(sim.SimError, match="not supported on a dc sweep"):
        sim.run_sim(str(request))
