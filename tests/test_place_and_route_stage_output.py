"""Stage-record characterization for ``place_and_route_stage_output``.

``_extract_stage_metrics`` maps one stage's raw OpenROAD ``-metrics`` dump
onto the response's stage entry. These records pin the exact key presence,
key order, rounding and JSON scalar types the field tables must keep (the
``place_and_route.py`` extraction, issue #8224): each expected entry below
was produced by the pre-extraction implementation.
"""

import json

import pytest

from klayout_tools.place_and_route_stage_output import _extract_stage_metrics

_COMMON_METRICS = {
    "design__die__area": 1234.56789,
    "design__core__area": 1000.00004,
    "design__instance__utilization": 0.123456,
    "timing__setup__ws": -0.123456,
    "timing__setup__tns": -1.234567,
}

_COMMON_FIELDS = {
    "die_area_um2": 1234.5679,
    "core_area_um2": 1000.0,
    "utilization_pct": 12.3456,
    "worst_slack_ns": -0.12346,
    "total_negative_slack_ns": -1.23457,
}

_ROUTE_METRICS = {
    **_COMMON_METRICS,
    "route__wirelength": 1234.56789,
    "timing__fmax": 3_300_000_123.0,
    "power__total": 0.00123456,
    "clock__skew__setup": 0.123456,
    "timing__hold__ws": 0.220114,
}

_ROUTE_ENTRY = {
    "name": "route",
    **_COMMON_FIELDS,
    "wirelength_um": 1234.5679,
    "fmax_mhz": 3300.0001,
    "estimated_power_mw": 1.2346,
    "clock_skew_ns": 0.12346,
    "setup_violation_count": 0,
    "hold_violation_count": 0,
    "nominal_hold_slack_ns": 0.22011,
    "antenna_violation_count": 0,
    "route_drc_violation_count": 0,
    "worst_setup_slack_ns": -0.5,
    "worst_hold_slack_ns": -0.25,
    "corners": [],
    "library_limit_report_path": None,
    "max_transition_violation_count": 0,
    "max_capacitance_violation_count": 0,
    "max_transition_violation_count_vs_library": 0,
    "max_capacitance_violation_count_vs_library": 0,
    "congestion": {"total_overflow": 0},
    "timing_status": "constrained",
}


def test_floorplan_omits_every_post_floorplan_field():
    entry = _extract_stage_metrics(
        "floorplan",
        _ROUTE_METRICS,
        3,
        4,
        5,
        6,
        -0.5,
        -0.25,
        [],
        7,
        8,
        9,
        10,
        "limits.rpt",
        {"total_overflow": 0},
    )

    assert entry == {
        "name": "floorplan",
        **_COMMON_FIELDS,
        "timing_status": "constrained",
    }
    assert list(entry) == [
        "name",
        "die_area_um2",
        "core_area_um2",
        "utilization_pct",
        "worst_slack_ns",
        "total_negative_slack_ns",
        "timing_status",
    ]


def test_route_stage_reports_every_present_field_in_key_order():
    entry = _extract_stage_metrics(
        "route",
        _ROUTE_METRICS,
        0,
        0,
        0,
        0,
        worst_setup_slack_ns=-0.5,
        worst_hold_slack_ns=-0.25,
        corners=[],
        max_transition_violation_count=0,
        max_capacitance_violation_count=0,
        max_transition_violation_count_vs_library=0,
        max_capacitance_violation_count_vs_library=0,
        library_limit_report_path=None,
        congestion={"total_overflow": 0},
    )

    assert entry == _ROUTE_ENTRY
    assert list(entry) == list(_ROUTE_ENTRY)


@pytest.mark.parametrize(
    ("wirelength_metrics", "expected"),
    [
        pytest.param(
            {"route__wirelength__estimated": 1234.56789},
            1234.5679,
            id="missing-measured-uses-the-estimate",
        ),
        pytest.param(
            {"route__wirelength": 0, "route__wirelength__estimated": 999.9},
            0,
            id="measured-zero-stays-zero",
        ),
    ],
)
def test_wirelength_prefers_the_measured_key(wirelength_metrics, expected):
    entry = _extract_stage_metrics("place", wirelength_metrics, 0, 0)

    assert entry["wirelength_um"] == expected


def test_null_measured_wirelength_omits_the_field():
    entry = _extract_stage_metrics(
        "place",
        {"route__wirelength": None, "route__wirelength__estimated": 999.9},
        0,
        0,
    )

    assert entry == {
        "name": "place",
        "setup_violation_count": 0,
        "hold_violation_count": 0,
        "timing_status": None,
    }


def test_absent_metrics_and_none_counts_leave_no_key():
    entry = _extract_stage_metrics("cts", {"route__wirelength": 5}, None, None)

    assert entry == {"name": "cts", "wirelength_um": 5, "timing_status": None}
    assert list(entry) == ["name", "wirelength_um", "timing_status"]


def test_empty_corner_list_keeps_the_nullable_library_report_path():
    entry = _extract_stage_metrics(
        "cts", _ROUTE_METRICS, 1, 2, corners=[], library_limit_report_path=None
    )

    assert entry["corners"] == []
    assert entry["library_limit_report_path"] is None


def test_corners_absent_leaves_no_library_report_path_key():
    entry = _extract_stage_metrics(
        "cts", _ROUTE_METRICS, 1, 2, library_limit_report_path="limits.rpt"
    )

    assert "corners" not in entry
    assert "library_limit_report_path" not in entry


def test_sentinel_hold_slack_nulls_the_reported_fmax():
    entry = _extract_stage_metrics(
        "route",
        {**_ROUTE_METRICS, "timing__hold__ws": 1e39},
        1,
        2,
        3,
        4,
        corners=[{"corner": "tt"}],
        max_transition_violation_count=5,
        max_capacitance_violation_count=6,
        max_transition_violation_count_vs_library=7,
        max_capacitance_violation_count_vs_library=8,
        library_limit_report_path="limits.rpt",
    )

    assert entry["timing_status"] == "unconstrained"
    assert entry["fmax_mhz"] is None
    assert entry["nominal_hold_slack_ns"] == 1e39
    assert entry["library_limit_report_path"] == "limits.rpt"


def test_zero_metrics_keep_their_json_scalar_types():
    entry = _extract_stage_metrics(
        "place",
        {"design__instance__utilization": 0, "power__total": 0, "timing__fmax": 0},
        0,
        0,
    )

    assert json.dumps(entry) == (
        '{"name": "place", "utilization_pct": 0, "fmax_mhz": 0.0, '
        '"estimated_power_mw": 0, "setup_violation_count": 0, '
        '"hold_violation_count": 0, "timing_status": null}'
    )


def test_orchestrator_reexports_the_stage_output_helpers():
    from klayout_tools import place_and_route
    from klayout_tools import place_and_route_stage_output as stage_output

    for name in (
        "_check_multicycle_error",
        "_engine_error_message",
        "_count_antenna_violations",
        "_placement_routability_after",
        "_extract_stage_metrics",
    ):
        assert getattr(place_and_route, name) is getattr(stage_output, name)
