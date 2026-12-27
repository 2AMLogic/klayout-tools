"""Per-corner clock period maps for `klt sta` (issue #5240); the helpers live
in `klayout_tools/_sta_period_maps.py`. Split from `test_post_route_sta.py`
to respect the per-file size ratchet."""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import _sta_period_maps, post_route_sta
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _setup_multi_corner_env, _stub_openroad_clock_capture

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PC = ("tt_025C_1v80", "ss_100C_1v60")

_INF = float("inf")

_NON_FINITE = [
    pytest.param(_INF, id="Infinity"),
    pytest.param(-_INF, id="-Infinity"),
    pytest.param(float("nan"), id="NaN"),
]

_PERIOD_SITES = [
    pytest.param(
        lambda period: {"clock_port": "clk", "clock_period_ns": period},
        r"request\.constraints\.clock_period_ns must be a positive number",
        id="shorthand-scalar",
    ),
    pytest.param(
        lambda period: {"clocks": [{"port": "clk", "period_ns": period}]},
        r"request\.constraints\.clocks\[0\]\.period_ns must be a positive number",
        id="clocks-scalar",
    ),
    pytest.param(
        lambda period: {
            "clock_port": "clk",
            "clock_period_ns": {_PC[0]: period, _PC[1]: 3.0},
        },
        r"request\.constraints\.clock_period_ns\['tt_025C_1v80'\] "
        r"must be a positive number",
        id="shorthand-map",
    ),
    pytest.param(
        lambda period: {
            "clocks": [{"port": "clk", "period_ns": {_PC[0]: period, _PC[1]: 3.0}}]
        },
        r"request\.constraints\.clocks\[0\]\.period_ns\['tt_025C_1v80'\] "
        r"must be a positive number",
        id="clocks-map",
    ),
]


def test_validate_clock_period_map_accepted():
    constraints = {
        "clocks": [
            {"port": "a", "period_ns": {_PC[0]: 2.0, _PC[1]: 3}},
            {"port": "b", "period_ns": 5.0},
        ]
    }
    port, period, _, _, _ = post_route_sta._validate_constraints(constraints)
    assert (port, period) == ("a", {_PC[0]: 2.0, _PC[1]: 3.0})
    _sta_period_maps.check_period_maps(
        period, post_route_sta._validate_clock_extras(constraints), port, list(_PC)
    )


@pytest.mark.parametrize(
    "period, message",
    [
        ({}, "at least one corner"),
        ({_PC[0]: 0, _PC[1]: 1}, "greater than zero"),
        ({_PC[0]: True, _PC[1]: 1}, "positive number"),
        ({_PC[0]: "2", _PC[1]: 1}, "positive number"),
    ],
)
def test_validate_clock_period_map_rejects_bad_values(period, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_constraints(
            {"clocks": [{"port": "a", "period_ns": period}]}
        )


@pytest.mark.parametrize(
    "period, message",
    [
        ({}, "clock_period_ns corner map must name at least one"),
        ({_PC[0]: -5, _PC[1]: 1}, r"clock_period_ns\['tt_025C_1v80'\] must be greater"),
        ({_PC[0]: 1, _PC[1]: "1; exec foo"}, "clock_period_ns.*positive number"),
        ({_PC[0]: True, _PC[1]: 1}, "positive number"),
    ],
)
def test_validate_shorthand_period_map_rejects_bad_values(period, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_constraints(
            {"clock_port": "clk", "clock_period_ns": period}
        )


def test_validate_shorthand_period_map_accepted():
    _, period, _, _, _ = post_route_sta._validate_constraints(
        {"clock_port": "clk", "clock_period_ns": {_PC[0]: 2, _PC[1]: 3.5}}
    )
    assert period == {_PC[0]: 2.0, _PC[1]: 3.5}


@pytest.mark.parametrize(
    "period, corners, message",
    [
        ({_PC[0]: 2.0}, list(_PC), "missing corner"),
        ({_PC[0]: 2.0, _PC[1]: 2.0, "ff": 1.0}, list(_PC), "unknown corner"),
        ({_PC[0]: 2.0, _PC[1]: 2.0}, None, "requires request.pdk.corners"),
    ],
)
def test_period_map_key_mismatch_is_a_named_error(period, corners, message):
    constraints = {"clocks": [{"port": "a", "period_ns": period}]}
    port, per, _, _, _ = post_route_sta._validate_constraints(constraints)
    with pytest.raises(PostRouteStaError, match=message):
        _sta_period_maps.check_period_maps(per, None, port, corners)


def test_secondary_period_map_key_mismatch_is_a_named_error():
    constraints = {
        "clocks": [
            {"port": "a", "period_ns": 1.0},
            {"port": "b", "period_ns": {_PC[0]: 2.0}},
        ]
    }
    port, per, _, _, _ = post_route_sta._validate_constraints(constraints)
    extras = post_route_sta._validate_clock_extras(constraints)
    with pytest.raises(PostRouteStaError, match="missing corner"):
        _sta_period_maps.check_period_maps(per, extras, port, list(_PC))


def _per_corner_request(tmp_path, monkeypatch, clocks):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints={"clocks": clocks, "input_delay_ns": 0.0},
    )
    scripts = _stub_openroad_clock_capture(monkeypatch, {None: "propagated_buffered"})
    return request_path, scripts


def test_run_sta_per_corner_period_each_session_and_entry(tmp_path, monkeypatch):
    request_path, scripts = _per_corner_request(
        tmp_path,
        monkeypatch,
        [
            {"port": "clk", "period_ns": {_PC[0]: 2.0, _PC[1]: 3.0}},
            {"port": "clk2", "period_ns": {_PC[0]: 4.0, _PC[1]: 6.0}},
        ],
    )

    report = run_sta(request_path)

    assert len(scripts) == 2
    for script, (p1, p2) in zip(scripts, [(2.0, 4.0), (3.0, 6.0)], strict=True):
        assert f"create_clock -name clk -period {p1} [get_ports clk]" in script
        assert f"create_clock -name clk2 -period {p2} [get_ports clk2]" in script
    assert [e["clock_targets"]["clocks"] for e in report["corners"]] == [
        [{"port": "clk", "period_ns": 2.0}, {"port": "clk2", "period_ns": 4.0}],
        [{"port": "clk", "period_ns": 3.0}, {"port": "clk2", "period_ns": 6.0}],
    ]
    assert report["clock_targets"]["clocks"][0]["period_ns"] == {
        _PC[0]: 2.0,
        _PC[1]: 3.0,
    }


def test_run_sta_secondary_only_period_map(tmp_path, monkeypatch):
    request_path, scripts = _per_corner_request(
        tmp_path,
        monkeypatch,
        [
            {"port": "clk", "period_ns": 2.0},
            {"port": "clk2", "period_ns": {_PC[0]: 4.0, _PC[1]: 6.0}},
        ],
    )
    run_sta(request_path)
    assert "create_clock -name clk -period 2.0 [get_ports clk]" in scripts[0]
    assert "create_clock -name clk2 -period 4.0 [get_ports clk2]" in scripts[0]
    assert "create_clock -name clk2 -period 6.0 [get_ports clk2]" in scripts[1]


def test_run_sta_scalar_periods_leave_corner_entries_unchanged(tmp_path, monkeypatch):
    request_path, _ = _per_corner_request(
        tmp_path, monkeypatch, [{"port": "clk", "period_ns": 2.0}]
    )
    report = run_sta(request_path)
    assert all("clock_targets" not in e for e in report["corners"])
    assert report["clock_targets"]["clocks"] == [{"port": "clk", "period_ns": 2.0}]


@pytest.mark.parametrize("period", _NON_FINITE)
@pytest.mark.parametrize("build, message", _PERIOD_SITES)
def test_validate_constraints_refuses_non_finite_period(period, build, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_constraints(build(period))


@pytest.mark.parametrize("build, message", _PERIOD_SITES)
def test_validate_constraints_refuses_period_too_large_for_a_float(build, message):
    with pytest.raises(PostRouteStaError, match=message):
        post_route_sta._validate_constraints(build(10**400))


@pytest.mark.parametrize("period", _NON_FINITE)
@pytest.mark.parametrize("build, message", _PERIOD_SITES)
def test_run_sta_refuses_non_finite_period_before_openroad(
    tmp_path, monkeypatch, period, build, message
):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=build(period)
    )

    def refuse_run(cmd, **kwargs):
        pytest.fail(f"OpenROAD was invoked before the period was refused: {cmd}")

    patch_openroad_run(monkeypatch, refuse_run)

    with pytest.raises(PostRouteStaError, match=message):
        run_sta(request_path)
