"""Offline tests for the route-stage ``congestion`` block (issue #2994).

``_GRT_SPARSE`` / ``_GRT_DENSE`` stdout excerpts follow the verbatim format of
OpenROAD 26Q3-1510-g6cb3f2b704's ``global_route -verbose`` (captured live from
the ``gcd`` fixture at 38% utilization); the dense variant is the same table
with synthetic overflow values -- gcd does not overflow on this PDK, so a real
overflowing table was not captured. No live overflowing run is claimed.

The ``KLT_WIRELESS_*`` pin-shape records (issue #10154) are controlled
fixtures: no router runs here, so nothing can close the gap of an open net.
"""

import json
import os
import re
import shutil
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_reports as reports
from test_place_and_route import (
    _script_lines,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_GRT_SPARSE = """\
[INFO GRT-0096] Final congestion report:
Layer     Resource    Demand    Usage (%)    Max H / Max V / Total Congestion
---------------------------------------------------------------------------------------
li1                  0             0            0.00%             0 /  0 /  0
met1              2811           695           24.72%             0 /  0 /  0
met2              2730           841           30.81%             0 /  0 /  0
met3              1846             8            0.43%             0 /  0 /  0
met4              1365             0            0.00%             0 /  0 /  0
met5               364             0            0.00%             0 /  0 /  0
---------------------------------------------------------------------------------------
Total             9116          1544           16.94%             0 /  0 /  0

[INFO GRT-0018] Total wirelength: 17298 um
[INFO GRT-0014] Routed nets: 492
"""

_GRT_DENSE = """\
[INFO GRT-0096] Final congestion report:
Layer     Resource    Demand    Usage (%)    Max H / Max V / Total Congestion
---------------------------------------------------------------------------------------
li1                  0             0            0.00%             0 /  0 /  0
met1              2811          3100          110.28%             7 /  0 /  41
met2              2730          2900          106.23%             0 /  5 /  33
met3              1846           400           21.67%             0 /  0 /  0
Total             7387          6400           86.64%             7 /  5 /  74

[INFO GRT-0014] Routed nets: 492
"""

_GPL_PLACE = """\
[INFO GPL-0040] Routability iteration: 1
[INFO GPL-0041] Total routing overflow: 0.0000
[INFO GPL-0042] Number of overflowed tiles: 0 (0.00%)
[INFO GPL-0040] Routability iteration: 2
[INFO GPL-0041] Total routing overflow: 12.5000
[INFO GPL-0042] Number of overflowed tiles: 9 (1.20%)
[INFO GPL-1005] Routability final weighted congestion: 0.6277
"""

_ITER_METRICS = {
    "route_pass:0__route__drc_errors__iter:0": 296,
    "route_pass:0__route__drc_errors__iter:1": 108,
    "route_pass:0__route__drc_errors__iter:2": 134,
    "route_pass:0__route__drc_errors__iter:3": 0,
    "route__drc_errors__iter:0": 0,
}


def test_global_route_table_is_parsed_per_layer():
    parsed = reports.parse_global_route_congestion(_GRT_SPARSE)
    assert parsed["total_overflow"] == 0
    assert parsed["usage_pct"] == 16.94
    assert parsed["max_layer_usage_pct"] == 30.81
    assert parsed["routed_net_count"] == 492
    assert parsed["overflow_per_layer"]["met2"] == {
        "resource": 2730,
        "demand": 841,
        "usage_pct": 30.81,
        "max_horizontal_overflow": 0,
        "max_vertical_overflow": 0,
        "total_overflow": 0,
    }
    assert "Total" not in parsed["overflow_per_layer"]


def test_dense_table_reports_more_overflow_than_sparse():
    sparse = reports.parse_global_route_congestion(_GRT_SPARSE)
    dense = reports.parse_global_route_congestion(_GRT_DENSE)
    assert dense["total_overflow"] == 74 > sparse["total_overflow"]
    assert dense["max_horizontal_overflow"] == 7
    assert dense["max_vertical_overflow"] == 5
    assert dense["overflow_per_layer"]["met1"]["total_overflow"] == 41
    assert dense["max_layer_usage_pct"] > sparse["max_layer_usage_pct"]


def test_missing_global_route_table_is_none_not_zero():
    assert reports.parse_global_route_congestion("no table here\n") is None


def test_detour_usage_reads_the_last_cugr_table_with_optional_overflow_columns():
    stdout = """\
[INFO GRT-0130] CUGR congestion report:
met1 H 100.00 1.00 0.00 1.00 1.00
Total 200.00 1.00 0.00 1.00 0.50
[INFO GRT-0130] CUGR congestion report:
met1 H 100.00 2.00 0.50 2.50 2.50 0.00 0.00 0.00
met2 V 100.00 1.00 0.50 1.50 1.50 0.00 0.00 0.00
Total 200.00 3.00 1.00 4.00 2.00 0.00 0.00 0.00
[INFO GRT-0014] Routed nets: 2
KLT_VERIFIED_GCELL_DETOUR
"""
    parsed = reports.parse_global_route_congestion(stdout)
    assert parsed["total_overflow"] == 0
    assert parsed["usage_pct"] == 2.0
    assert parsed["max_layer_usage_pct"] == 2.5
    assert parsed["routed_net_count"] == 2


def test_placement_routability_uses_last_iteration_and_final_congestion():
    assert reports.parse_placement_routability(_GPL_PLACE) == {
        "total_routing_overflow": 12.5,
        "overflowed_tile_count": 9,
        "final_weighted_congestion": 0.6277,
    }
    assert reports.parse_placement_routability("") == {
        "total_routing_overflow": None,
        "overflowed_tile_count": None,
        "final_weighted_congestion": None,
    }


def test_detailed_route_convergence_reads_first_pass_series():
    result = reports.detailed_route_convergence(_ITER_METRICS)
    assert result == {
        "first_iteration_drc_violation_count": 296,
        "iteration_count": 4,
        "drc_violations_per_iteration": [296, 108, 134, 0],
        "converged": True,
    }


def test_detailed_route_convergence_unqualified_when_single_pass():
    metrics = {
        "route__drc_errors__iter:0": 12,
        "route__drc_errors__iter:1": 3,
    }
    result = reports.detailed_route_convergence(metrics)
    assert result["first_iteration_drc_violation_count"] == 12
    assert result["converged"] is False


def test_detailed_route_convergence_without_series_is_null():
    result = reports.detailed_route_convergence({"route__wirelength": 1})
    assert set(result.values()) == {None}


def test_routing_completeness_roundtrip():
    stdout = "\n".join(
        [
            reports.ROUTING_COMPLETENESS_BEGIN,
            "KLT_ROUTING_COMPLETENESS signal_nets=486 unrouted=3",
            reports.ROUTING_COMPLETENESS_END,
        ]
    )
    # No placed pin shapes named: the abutment measurement is unavailable
    # and every wireless net stays unrouted.
    assert reports.parse_routing_completeness(stdout) == {
        "signal_net_count": 486,
        "unrouted_net_count": 3,
        "abutted_net_count": None,
        "abutted_nets": None,
        "abutment_reason": reports._NO_PIN_SHAPES,
    }
    assert reports.parse_routing_completeness("") is None
    empty = reports.ROUTING_COMPLETENESS_BEGIN + reports.ROUTING_COMPLETENESS_END
    assert reports.parse_routing_completeness(empty) is None


def _completeness(nets, *, unavailable=None):
    """Marker block naming each wireless net -- ``(name, terminals)`` with
    terminals ``[(id, [(layer, x1, y1, x2, y2), ...]), ...]`` -- the way
    :func:`reports.routing_completeness_lines` prints it. Every net counts as
    a multi-terminal signal net without a routed wire."""
    lines = [reports.ROUTING_COMPLETENESS_BEGIN]
    for net_id, (name, terminals) in enumerate(nets, 1):
        lines.append(f"KLT_WIRELESS_NET {net_id} {name}")
        for term, shapes in terminals:
            record = " ".join(f"{s[0]} {s[1]} {s[2]} {s[3]} {s[4]}" for s in shapes)
            lines.append(f"KLT_WIRELESS_TERMINAL {net_id} {term} {record}")
    if unavailable is not None:
        lines.append(f"KLT_PIN_SHAPES_UNAVAILABLE {unavailable}")
    lines.append(
        f"KLT_ROUTING_COMPLETENESS signal_nets={len(nets)} unrouted={len(nets)}"
    )
    lines.append(reports.ROUTING_COMPLETENESS_END)
    return "\n".join(lines)


# Placed pin shapes of two terminals that meet by a shared edge, in dbu.
_EDGE_A = ("met1", 0, 100, 200, 200)
_EDGE_B = ("met1", 200, 100, 400, 200)
_FAR = ("met1", 5000, 100, 5200, 200)

# ``(terminals, abutted)`` -- whether the wireless net's terminals form one
# group through same-layer pin contact. Controlled shapes: no router runs,
# so nothing can close a gap during the test.
_PIN_CONTACT_CASES = {
    "shared_edge": ([("I1", [_EDGE_A]), ("I2", [_EDGE_B])], True),
    "overlap": ([("I1", [_EDGE_A]), ("I2", [("met1", 100, 100, 300, 200)])], True),
    "instance_and_port": ([("I1", [_EDGE_A]), ("B1", [_EDGE_B])], True),
    "second_shape_makes_contact": (
        [
            ("I1", [_EDGE_A, ("met2", 50, 100, 150, 200)]),
            ("I2", [("met2", 150, 100, 250, 200)]),
        ],
        True,
    ),
    "chained_third_terminal": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [("met1", 400, 100, 600, 200)])],
        True,
    ),
    "gap": ([("I1", [_EDGE_A]), ("I2", [("met1", 201, 100, 400, 200)])], False),
    "projection_across_layers": (
        [("I1", [_EDGE_A]), ("I2", [("met2", 200, 100, 400, 200)])],
        False,
    ),
    "isolated_third_terminal": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [_FAR])],
        False,
    ),
    "terminal_without_shapes": (
        [("I1", [_EDGE_A]), ("I2", [_EDGE_B]), ("I3", [])],
        False,
    ),
    "corner_only": ([("I1", [_EDGE_A]), ("I2", [("met1", 200, 200, 400, 400)])], False),
}


@pytest.mark.parametrize(
    "terminals,abutted",
    list(_PIN_CONTACT_CASES.values()),
    ids=_PIN_CONTACT_CASES.keys(),
)
def test_wireless_net_is_abutted_only_through_same_layer_pin_contact(
    terminals, abutted
):
    result = reports.parse_routing_completeness(_completeness([("n1", terminals)]))
    assert result["signal_net_count"] == 1
    assert result["abutted_net_count"] == int(abutted)
    assert result["abutted_nets"] == (["n1"] if abutted else [])
    assert result["unrouted_net_count"] == int(not abutted)


def test_abutted_nets_are_named_in_engine_order_up_to_the_cap():
    nets = [(f"n{i}", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])]) for i in range(25)]
    result = reports.parse_routing_completeness(_completeness(nets))
    assert result["abutted_net_count"] == 25
    assert result["abutted_nets"] == [
        f"n{i}" for i in range(reports.ABUTTED_NETS_TOP_N)
    ]
    assert result["unrouted_net_count"] == 0


def test_mixed_block_splits_abutted_from_unrouted_nets():
    nets = [
        ("good", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])]),
        ("gap", [("I1", [_EDGE_A]), ("I2", [("met1", 201, 100, 400, 200)])]),
    ]
    result = reports.parse_routing_completeness(_completeness(nets))
    assert result == {
        "signal_net_count": 2,
        "unrouted_net_count": 1,
        "abutted_net_count": 1,
        "abutted_nets": ["good"],
        "abutment_reason": None,
    }


def test_unreadable_pin_shapes_leave_the_measurement_unavailable():
    result = reports.parse_routing_completeness(
        _completeness(
            [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])],
            unavailable='invalid command name "getMPins"',
        )
    )
    assert result == {
        "signal_net_count": 1,
        "unrouted_net_count": 1,
        "abutted_net_count": None,
        "abutted_nets": None,
        "abutment_reason": (
            'OpenROAD could not read placed pin shapes: invalid command name "getMPins"'
        ),
    }
    malformed = _completeness([("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]).replace(
        "met1 200 100 400 200", "met1 200 100 400"
    )
    result = reports.parse_routing_completeness(malformed)
    assert result["unrouted_net_count"] == 1
    assert result["abutted_net_count"] is None
    assert "malformed" in result["abutment_reason"]
    for corrupt in ("met1 200 100 400", "met1 200 100 400 near"):
        malformed = _completeness(
            [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]
        ).replace("met1 200 100 400 200", corrupt)
        result = reports.parse_routing_completeness(malformed)
        assert result["abutted_net_count"] is None
        assert "malformed" in result["abutment_reason"]


def test_no_wireless_nets_needs_no_abutment_measurement():
    stdout = "\n".join(
        [
            reports.ROUTING_COMPLETENESS_BEGIN,
            "KLT_ROUTING_COMPLETENESS signal_nets=486 unrouted=0",
            reports.ROUTING_COMPLETENESS_END,
        ]
    )
    result = reports.parse_routing_completeness(stdout)
    assert result["abutted_net_count"] == 0
    assert result["abutted_nets"] == []
    assert result["unrouted_net_count"] == 0


def test_build_congestion_names_unavailable_abutment_with_its_reason():
    block = reports.build_congestion(
        global_route=None,
        completeness=reports.parse_routing_completeness(
            _completeness([("n1", [("I1", [_EDGE_A])])], unavailable="boom")
        ),
        placement=reports.parse_placement_routability(""),
        detailed=reports.detailed_route_convergence({}),
    )
    comp = block["completeness"]
    assert comp["abutted_net_count"] is None and comp["abutted_nets"] is None
    reason = "OpenROAD could not read placed pin shapes: boom"
    assert block["null_reasons"]["completeness.abutted_net_count"] == reason
    assert block["null_reasons"]["completeness.abutted_nets"] == reason


def test_build_congestion_reports_a_measured_abutment_count():
    block = reports.build_congestion(
        global_route=None,
        completeness=reports.parse_routing_completeness(
            _completeness([("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])])
        ),
        placement=reports.parse_placement_routability(""),
        detailed=reports.detailed_route_convergence({}),
    )
    assert block["completeness"] == {
        "signal_net_count": 1,
        "unrouted_net_count": 0,
        "abutted_net_count": 1,
        "abutted_nets": ["n1"],
        "partially_routed_net_count": None,
    }
    assert "completeness.abutted_net_count" not in block["null_reasons"]
    assert "completeness.abutted_nets" not in block["null_reasons"]


def test_build_congestion_names_every_null_field():
    block = reports.build_congestion(
        global_route=None,
        completeness=None,
        placement=reports.parse_placement_routability(""),
        detailed=reports.detailed_route_convergence({}),
    )
    nulls = {
        f"{section}.{key}"
        for section, fields in block.items()
        if section != "null_reasons"
        for key, value in fields.items()
        if value is None
    }
    assert nulls == set(block["null_reasons"])


def _wrap_route_stdout(
    monkeypatch,
    extra_stdout: str,
    extra_metrics: dict,
    congestion_report: str | None = None,
) -> None:
    base_run = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        completed = base_run(cmd, **kwargs)
        if len(cmd) > 5 and cmd[-1].endswith("_route.tcl"):
            with open(cmd[-2], encoding="utf-8") as handle:
                metrics = json.load(handle)
            metrics.update(extra_metrics)
            with open(cmd[-2], "w", encoding="utf-8") as handle:
                json.dump(metrics, handle)
            if congestion_report is not None:
                # Where the route stage's own script makes `global_route
                # -congestion_report_file` land (same naming convention as
                # `congestion_report_path`, hdl_toplevel `gcd`).
                report = os.path.join(
                    os.path.dirname(cmd[-1]), "gcd_route_congestion.rpt"
                )
                with open(report, "w", encoding="utf-8") as handle:
                    handle.write(congestion_report)
            return fake_completed(
                returncode=0, stdout=completed.stdout + "\n" + extra_stdout
            )
        if len(cmd) > 5 and cmd[-1].endswith("_place.tcl"):
            return fake_completed(
                returncode=0, stdout=completed.stdout + "\n" + _GPL_PLACE
            )
        return completed

    patch_openroad_run(monkeypatch, run)


def _route_with(
    tmp_path,
    monkeypatch,
    table: str,
    unrouted: int,
    congestion_report: str | None = None,
    wireless: list | None = None,
) -> dict:
    """Route with ``unrouted`` wireless nets; ``wireless`` instead names each
    one with its terminals' shapes (issue #10154)."""
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    completeness = (
        _completeness(wireless)
        if wireless is not None
        else "\n".join(
            [
                reports.ROUTING_COMPLETENESS_BEGIN,
                f"KLT_ROUTING_COMPLETENESS signal_nets=486 unrouted={unrouted}",
                reports.ROUTING_COMPLETENESS_END,
            ]
        )
    )
    _wrap_route_stdout(
        monkeypatch, table + completeness, _ITER_METRICS, congestion_report
    )
    return place_and_route.run_place_and_route(request)


def test_clean_route_reports_zero_unrouted_nets_and_restates_at_top_level(
    tmp_path, monkeypatch
):
    result = _route_with(tmp_path, monkeypatch, _GRT_SPARSE, unrouted=0)
    congestion = result["stages"][-1]["congestion"]
    assert congestion["completeness"]["unrouted_net_count"] == 0
    assert congestion["placement"]["final_weighted_congestion"] == 0.6277
    assert congestion["detailed_route"]["first_iteration_drc_violation_count"] == 296
    assert result["congestion"] == congestion
    assert all("congestion" not in s for s in result["stages"][:-1])


def test_dense_run_reports_higher_overflow_than_sparse(tmp_path, monkeypatch):
    (tmp_path / "sparse").mkdir()
    (tmp_path / "dense").mkdir()
    sparse = _route_with(tmp_path / "sparse", monkeypatch, _GRT_SPARSE, unrouted=0)
    dense = _route_with(tmp_path / "dense", monkeypatch, _GRT_DENSE, unrouted=2)
    sparse_gr = sparse["congestion"]["global_route"]
    dense_gr = dense["congestion"]["global_route"]
    assert dense_gr["total_overflow"] > sparse_gr["total_overflow"]
    assert dense["congestion"]["completeness"]["unrouted_net_count"] == 2


_ABUTTING = [("n1", [("I1", [_EDGE_A]), ("I2", [_EDGE_B])])]


def test_route_with_one_abutting_wireless_net_is_ok_at_both_levels(
    tmp_path, monkeypatch
):
    """Issue #10154: the only candidate has no wire but its pins share an
    edge, so the route passes and the net still counts as a signal net."""
    result = _route_with(
        tmp_path, monkeypatch, _GRT_SPARSE, unrouted=1, wireless=_ABUTTING
    )
    congestion = result["congestion"]
    assert congestion == result["stages"][-1]["congestion"]
    comp = congestion["completeness"]
    assert comp["signal_net_count"] == 1
    assert comp["unrouted_net_count"] == 0
    assert comp["abutted_net_count"] == 1
    assert comp["abutted_nets"] == ["n1"]
    assert "completeness.abutted_net_count" not in congestion["null_reasons"]
    assert result["status"] == "ok"


@pytest.mark.parametrize(
    "case",
    ["gap", "projection_across_layers", "isolated_third_terminal"],
)
def test_route_with_an_open_wireless_net_fails_at_both_levels(
    tmp_path, monkeypatch, case
):
    """Without a shared edge the wireless net is a genuine open: the route
    fails, with no abutted net counted."""
    terminals, _ = _PIN_CONTACT_CASES[case]
    result = _route_with(
        tmp_path, monkeypatch, _GRT_SPARSE, unrouted=1, wireless=[("n1", terminals)]
    )
    congestion = result["congestion"]
    assert congestion == result["stages"][-1]["congestion"]
    assert congestion["completeness"]["signal_net_count"] == 1
    assert congestion["completeness"]["unrouted_net_count"] == 1
    assert congestion["completeness"]["abutted_net_count"] == 0
    assert result["status"] == "failed"


# Two records of a `global_route -congestion_report_file` report in the
# verbatim format of the checked-in capture: a capacity-1 tile and a
# capacity-4 one, no macros in this run so both attribute to `elsewhere`.
# Neither sits at capacity 0: a successful route refuses zero-capacity
# segments (issue #10002), which test_place_and_route_blocked_gcell.py
# covers on the failure path.
_ROUTE_CONGESTION_REPORT = (
    "violation type: Horizontal congestion\n"
    "    srcs: net:_a_ net:_b_\n"
    "    comment: capacity:1 usage:4 congestion:3\n"
    "    bbox = (10.0000, 10.0000) - (20.0000, 20.0000) on Layer -\n"
    "violation type: Vertical congestion\n"
    "    srcs: net:_a_ net:_c_\n"
    "    comment: capacity:4 usage:9 congestion:5\n"
    "    bbox = (195.0000, 195.0000) - (205.0000, 205.0000) on Layer -\n"
)


def test_route_response_carries_overflow_by_region_alongside_regions(
    tmp_path, monkeypatch
):
    """Issue #6949: the route-stage congestion block and its top-level copy
    both carry the per-region aggregates, computed over the full report the
    worst-20 list samples."""
    result = _route_with(
        tmp_path,
        monkeypatch,
        _GRT_DENSE,
        unrouted=0,
        congestion_report=_ROUTE_CONGESTION_REPORT,
    )
    congestion = result["congestion"]
    assert congestion == result["stages"][-1]["congestion"]
    gr = congestion["global_route"]
    assert [r["overflow"] for r in gr["overflow_regions"]] == [5, 3]
    assert gr["overflow_by_region"] == {
        "horizontal": {
            "inside_footprint": {
                "overflow_sum": 0,
                "violation_tile_count": 0,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
            "keepout_band": {
                "overflow_sum": 0,
                "violation_tile_count": 0,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
            "elsewhere": {
                "overflow_sum": 3,
                "violation_tile_count": 1,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
        },
        "vertical": {
            "inside_footprint": {
                "overflow_sum": 0,
                "violation_tile_count": 0,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
            "keepout_band": {
                "overflow_sum": 0,
                "violation_tile_count": 0,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
            "elsewhere": {
                "overflow_sum": 5,
                "violation_tile_count": 1,
                "zero_capacity_tile_count": 0,
                "zero_capacity_overflow_sum": 0,
            },
        },
    }
    assert "global_route.overflow_regions" not in congestion["null_reasons"]
    assert "global_route.overflow_by_region" not in congestion["null_reasons"]
    # Issue #10002: ordinary overflow only, so the digest has no blocked
    # segment; each region names the nets the engine put on it.
    assert gr["blocked_gcell_segments"] == {
        "edge_count": 0,
        "overflow_sum": 0,
        "net_count": 0,
        "nets": [],
    }
    assert "global_route.blocked_gcell_segments" not in congestion["null_reasons"]
    assert gr["overflow_regions"][1]["nets"] == ["_a_", "_b_"]


@pytest.mark.parametrize("report", [None, ""], ids=["missing", "empty"])
def test_route_without_congestion_report_nulls_both_overflow_fields(
    tmp_path, monkeypatch, report
):
    result = _route_with(
        tmp_path, monkeypatch, _GRT_SPARSE, unrouted=0, congestion_report=report
    )
    congestion = result["congestion"]
    gr = congestion["global_route"]
    assert gr["overflow_regions"] is None
    assert gr["overflow_by_region"] is None
    assert gr["blocked_gcell_segments"] is None
    assert "global_route.overflow_regions" in congestion["null_reasons"]
    assert "global_route.overflow_by_region" in congestion["null_reasons"]
    assert "global_route.blocked_gcell_segments" in congestion["null_reasons"]


def test_route_script_runs_verbose_global_route_and_completeness_check(
    tmp_path, monkeypatch
):
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    place_and_route.run_place_and_route(request)
    lines = _script_lines(_stage_script(request, "route"))
    assert "global_route -verbose" in lines
    raw = open(_stage_script(request, "route"), encoding="utf-8").read()
    assert "global_route -verbose -congestion_report_file " in raw
    begin = lines.index(f'puts "{reports.ROUTING_COMPLETENESS_BEGIN}"')
    last_detailed = max(
        i for i, x in enumerate(lines) if x.startswith("detailed_route")
    )
    assert begin > last_detailed
    # Issue #10154: the block reads each wireless net's placed pin shapes.
    end = lines.index(f'puts "{reports.ROUTING_COMPLETENESS_END}"')
    block = "\n".join(lines[begin:end])
    assert "proc klt_wireless_shapes {net} {" in block
    assert "KLT_PIN_SHAPES_UNAVAILABLE $klt_msg" in block
    assert "[catch {klt_wireless_shapes $klt_net} klt_msg]" in block


# --- Live OpenROAD coverage of the completeness block (issue #10154) ---------
# The tests above feed the parser controlled shape records. These run the
# production `routing_completeness_lines()` through `openroad` so a break in
# the OpenDB pin-shape reads or the instance transform fails here. They skip
# where the binary is absent (CI has no OpenROAD job).

needs_openroad = pytest.mark.skipif(
    shutil.which("openroad") is None, reason="OpenROAD is unavailable"
)

# `a.out` is a met1 bar reaching the macro's east edge; `b.in` starts on the
# west edge and also stacks a via and a met2 bar, so a pin's cut-layer shape
# must be ignored and a pin has more than one routing-layer shape.
_ABUT_LEF = """VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
SITE unit CLASS CORE ; SIZE 0.46 BY 2.72 ; END unit
LAYER met1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.34 ; WIDTH 0.14 ;
  OFFSET 0.17 ; END met1
LAYER via TYPE CUT ; END via
LAYER met2 TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 0.46 ; WIDTH 0.14 ;
  OFFSET 0.23 ; END met2
MACRO a
  CLASS BLOCK ; FOREIGN a 0 0 ; ORIGIN 0 0 ; SIZE 4 BY 4 ;
  PIN out
    DIRECTION OUTPUT ; USE SIGNAL ;
    PORT LAYER met1 ; RECT 0.5 1.0 4.0 1.5 ; END
  END out
END a
MACRO b
  CLASS BLOCK ; FOREIGN b 0 0 ; ORIGIN 0 0 ; SIZE 4 BY 4 ;
  PIN in
    DIRECTION INPUT ; USE SIGNAL ;
    PORT LAYER met1 ; RECT 0.0 1.0 3.5 1.5 ; END
    PORT LAYER via ; RECT 1.0 1.1 1.2 1.3 ; END
    PORT LAYER met2 ; RECT 1.0 1.0 3.0 1.5 ; END
  END in
END b
END LIBRARY
"""

# n1: `a.out` meets `b.in` on met1. n2: a mirrored `b` (`FN`) meets the
# top-level pin `port_in`. n3: a 1.5 um gap. n4: a third terminal far away.
_ABUT_DEF = r"""VERSION 5.8 ;
DIVIDERCHAR "/" ; BUSBITCHARS "[]" ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 40000 20000 ) ;
COMPONENTS 8 ;
- a0 a + PLACED ( 0 0 ) N ;
- b0 b + PLACED ( 4000 0 ) N ;
- b1 b + PLACED ( 12000 0 ) FN ;
- a1 a + PLACED ( 24500 0 ) N ;
- b2 b + PLACED ( 20000 0 ) N ;
- a3 a + PLACED ( 0 12000 ) N ;
- b3 b + PLACED ( 4000 12000 ) N ;
- b4 b + PLACED ( 20000 12000 ) N ;
END COMPONENTS
PINS 1 ;
- port_in + NET n2 + DIRECTION INPUT + USE SIGNAL
  + LAYER met1 ( 0 0 ) ( 2000 500 ) + PLACED ( 16000 1000 ) N ;
END PINS
NETS 4 ;
- n1 ( a0 out ) ( b0 in ) ;
- n2 ( b1 in ) ( PIN port_in ) ;
- n3 ( a1 out ) ( b2 in ) ;
- n4 ( a3 out ) ( b3 in ) ( b4 in ) ;
END NETS
END DESIGN
"""


def _run_completeness(tmp_path, lines) -> str:
    """The engine's stdout after ``lines`` on the fixture above."""
    (tmp_path / "abut.lef").write_text(_ABUT_LEF)
    (tmp_path / "abut.def").write_text(_ABUT_DEF)
    (tmp_path / "completeness.tcl").write_text(
        "\n".join(["read_lef abut.lef", "read_def abut.def", *lines]) + "\n"
    )
    run = subprocess.run(
        ["openroad", "-no_init", "-exit", "completeness.tcl"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stdout
    return run.stdout


def _block(stdout: str) -> str:
    begin, end = (
        stdout.index(reports.ROUTING_COMPLETENESS_BEGIN),
        stdout.index(reports.ROUTING_COMPLETENESS_END),
    )
    return stdout[begin:end]


@needs_openroad
def test_openroad_reports_placed_pin_shapes_for_wireless_nets(tmp_path):
    stdout = _run_completeness(tmp_path, reports.routing_completeness_lines())
    block = _block(stdout)
    assert "KLT_PIN_SHAPES_UNAVAILABLE" not in block, block
    # The mirrored instance's pin is placed through its own transform; the
    # cut-layer shape never appears; the top-level pin is read as placed.
    mirrored = r"KLT_WIRELESS_TERMINAL \d+ I\d+ met1 12500 1000 16000 1500"
    assert re.search(mirrored + r" met2 13000 1000 15000 1500$", block, re.M), block
    assert re.search(
        r"KLT_WIRELESS_TERMINAL \d+ B\d+ met1 16000 1000 18000 1500$", block, re.M
    ), block
    assert " via " not in block
    assert reports.parse_routing_completeness(stdout) == {
        "signal_net_count": 4,
        "unrouted_net_count": 2,
        "abutted_net_count": 2,
        "abutted_nets": ["n2", "n1"],
        "abutment_reason": None,
    }


@needs_openroad
def test_openroad_unreadable_pin_shapes_report_the_measurement_unavailable(tmp_path):
    """An engine whose OpenDB API differs must still finish the stage: the
    block says the shapes could not be read and every wireless net stays
    unrouted."""
    lines = [
        line.replace("getMPins", "getPins")  # not a method of dbMTerm
        for line in reports.routing_completeness_lines()
    ]
    assert lines != reports.routing_completeness_lines()
    stdout = _run_completeness(tmp_path, lines)
    result = reports.parse_routing_completeness(stdout)
    assert result["signal_net_count"] == 4
    assert result["unrouted_net_count"] == 4
    assert result["abutted_net_count"] is None
    assert result["abutted_nets"] is None
    assert result["abutment_reason"].startswith(
        "OpenROAD could not read placed pin shapes: Invalid method"
    )
    assert "\n" not in result["abutment_reason"]
