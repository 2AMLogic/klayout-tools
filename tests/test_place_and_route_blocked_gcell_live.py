"""Live fully blocked GCells: the real engine on the committed fixture
(issue #10002).

``tests/fixtures/place_and_route/blocked_gcell_macro_*.lef`` are hard macros
with ``met2``-``met5`` obstructed over the whole footprint and ``met1``
everywhere but a 3.5 um notch behind each edge pin. One net joins the two
edge pins, so the connection between them exists whatever placement does.
Gated by ``_LIVE_ONLY`` (``post-route-sta-live`` CI lane, ``-m live_openroad``)
and measured on OpenROAD 26Q3-1510-g6cb3f2b704 with sky130A.
"""

from __future__ import annotations

import json
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from klayout_tools import place_and_route_antenna, place_and_route_detour
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_route_overflow import BLOCKED_GCELL_CODE
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "place_and_route"


#: One net joins the macro's two edge pins and an inverter, so the connection
#: between `L` and `R` exists whatever placement does with the inverter.
_NETLIST = """\
module top (output wire out);
  wire n1;
  blocked_gcell_macro u_blk (.L(n1), .R(n1));
  sky130_fd_sc_hd__inv_1 u_t (.A(n1), .Y(out));
endmodule
"""


def _live_request(
    tmp_path, lef: str, die: list, core: list, x: float, y: float, **extra
):
    (tmp_path / "top.v").write_text(_NETLIST, encoding="utf-8")
    (tmp_path / "blk.lef").write_bytes((_FIXTURES / lef).read_bytes())
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "explicit",
            "die_area_um": die,
            "core_area_um": core,
            "site": "unithd",
        },
        "macros": [{"instance": "u_blk", "lef": "blk.lef", "x_um": x, "y_um": y}],
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "seed": 1,
        "target_stage": "route",
        # The engine's antenna repair re-runs global routing inside
        # `repair_antennas`, which is not this test's subject; without it
        # the stage's outcome is global routing and detailed routing alone.
        "max_antenna_repair_iterations": 0,
    }
    request.update(extra)
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(tmp_path / "request.json")


@_LIVE_ONLY
def test_live_engine_routes_around_a_fully_blocked_macro_with_a_legal_path(
    tmp_path, monkeypatch
):
    """A 345 um square macro: the detour over its top edge is within reach of
    the engine's search, so global routing takes it. The route reaches both
    edge pins with no DRC violation and no segment on a zero-capacity GCell --
    equivalent evidence that every fully blocked interior GCell was avoided,
    since a wire through one would short the macro obstruction."""
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_square.lef",
        [0, 0, 500, 500],
        [10, 10, 490, 490],
        69.0,
        69.0,
    )

    report = run_place_and_route(request, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    congestion = report["congestion"]
    assert congestion["completeness"]["unrouted_net_count"] == 0
    gr = congestion["global_route"]
    assert gr["total_overflow"] == 0
    assert gr["overflow_regions"] is None
    assert gr["blocked_gcell_segments"] is None


def _assert_tall_detour(tmp_path):
    """Read back the final guides independently of klt's capacity check."""
    # The no-demand grid isolates physical capacity from assigned tracks.
    # Probe every signal layer, then feed the checker a deliberately crossing
    # segment to exercise the independent rejection even with a clean solver report.
    capacity = tmp_path / "capacity.tcl"
    capacity.write_text(
        Path(place_and_route_detour.__file__).with_suffix(".tcl").read_text()
        + """
read_db .klt/place-and-route/top_cts.odb
set_routing_layers -signal met1-met5
global_route -start_incremental
global_route -end_incremental
set tech [ord::get_db_tech]
set block [ord::get_db_block]
set grid [$block getGCellGrid]
foreach name {met1 met2 met3 met4 met5} {
  set layer [$tech findLayer $name]
  for {set x 11} {$x <= 18} {incr x} {
    for {set y 2} {$y <= 81} {incr y} {
      if {[$grid getCapacity $layer $x $y] != [$grid getUsage $layer $x $y]} {
        error "fixture has a usable $name edge at ($x,$y)"
      }
    }
  }
}
set wire {72450 293250 met1 134550 293250 met1}
set range [list [$block getMinRoutingLayer] [$block getMaxRoutingLayer]]
if {![catch {klt_check_segment $wire n1 $grid $tech $range} message]
    || ![string match "Detour for n1 crosses a blocked met1 edge*" $message]} {
  error "missed the blocked segment: $message"
}
""",
        encoding="utf-8",
    )
    script = tmp_path / "inspect.tcl"
    script.write_text(
        "read_db .klt/place-and-route/top_route.odb\n"
        'if {![grt::have_routes]} {error "missing global guides"}\n'
        "write_global_route_segments final.segments\n",
        encoding="utf-8",
    )
    for probe in (capacity, script):
        subprocess.run(
            ["openroad", "-no_init", "-exit", probe.name],
            cwd=tmp_path,
            check=True,
        )
    segments = (tmp_path / "final.segments").read_text().splitlines()
    start = segments.index("n1")
    lines = segments[start + 2 : segments.index(")", start)]
    # 6900 DBU per GCell. Both edge-pin cells are legal escape cells.
    # The OBS occupies columns 10..19 and rows 2..81. All the cells
    # strictly between the pins (columns 11..18) are fully blocked.
    left, right = (10, 42, "met1"), (19, 42, "met1")
    graph = {}
    for line in lines:
        x0, y0, layer, x1, y1, end_layer = line.split()
        x, y, end_x, end_y = (int(v) // 6900 for v in (x0, y0, x1, y1))
        assert x == end_x or y == end_y
        path = [(x, y, layer)]
        while (x, y) != (end_x, end_y):
            x += (end_x > x) - (end_x < x)
            y += (end_y > y) - (end_y < y)
            path.append((x, y, layer))
        if layer != end_layer:
            path.append((x, y, end_layer))
        for start_node, end_node in pairwise(path):
            graph.setdefault(start_node, set()).add(end_node)
            graph.setdefault(end_node, set()).add(start_node)
    assert not any(11 <= x <= 18 and 2 <= y <= 81 for x, y, _layer in graph)
    reached = set()
    todo = [left]
    while todo:
        cell = todo.pop()
        if cell not in reached:
            reached.add(cell)
            todo.extend(graph[cell] - reached)
    assert right in reached


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("allow_congestion", "antenna_passes"), [(False, 0), (True, 0), (False, 1)]
)
def test_live_detour_reaches_both_sides_of_tall_macro(
    tmp_path, monkeypatch, allow_congestion, antenna_passes
):
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_tall.lef",
        [0, 0, 500, 710],
        [10, 10, 490, 700],
        69.0,
        13.8,
        route_allow_congestion=allow_congestion,
        max_antenna_repair_iterations=antenna_passes,
    )

    report = run_place_and_route(request, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    global_route = report["congestion"]["global_route"]
    assert global_route["total_overflow"] == 0
    assert 0 < global_route["usage_pct"] <= global_route["max_layer_usage_pct"]
    assert global_route["routed_net_count"] == 2
    log = _retry_log(tmp_path)
    assert log.count("CUGR congestion report:") == 1 + antenna_passes
    _assert_tall_detour(tmp_path)


def _retry_log(tmp_path):
    logs = (tmp_path / ".klt/place-and-route/openroad-logs").glob("*/stdout.log")
    return next(
        text
        for path in logs
        if "CUGR congestion report:" in (text := path.read_text(encoding="utf-8"))
    )


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        (
            {"route_layer_adjustments": {"met1-met5": 0.85}},
            "CUGR did not report zero fractional overflow",
        ),
        (
            {
                "library": {"route_layers": {"low": "met1", "high": "met3"}},
                "route_clock_layers": "met2-met4",
                "route_layer_adjustments": {"met2": 0.7},
            },
            "Detour for n1 uses met4 outside its routing layer range",
        ),
    ],
    ids=["fractional-overflow", "clock-only-layer"],
)
def test_live_invalid_detour_preserves_fast_route_evidence(
    tmp_path, monkeypatch, settings, reason
):
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_tall.lef",
        [0, 0, 500, 710],
        [10, 10, 490, 700],
        69.0,
        13.8,
        **settings,
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    _assert_blocked_net(info.value)
    log = _retry_log(tmp_path)
    assert reason in log
    assert "KLT_VERIFIED_GCELL_DETOUR" not in log
    report = tmp_path / ".klt/place-and-route/top_route_congestion.rpt"
    assert report.stat().st_size > 0


@_LIVE_ONLY
def test_live_fractional_overflow_after_antenna_repair_is_rejected(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK", "sky130A")
    reroute = place_and_route_antenna.reroute_detour_lines()
    # Induce the same small overflow only on the independent post-repair
    # route. The first CUGR route must be accepted before the test can reach it.
    reroute.insert(1, "  set_global_routing_layer_adjustment met1-met5 0.85")
    monkeypatch.setattr(
        place_and_route_antenna, "reroute_detour_lines", lambda: reroute
    )
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_tall.lef",
        [0, 0, 500, 710],
        [10, 10, 490, 700],
        69.0,
        13.8,
        max_antenna_repair_iterations=1,
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    _assert_blocked_net(info.value)
    log = _retry_log(tmp_path)
    assert log.count("CUGR congestion report:") == 2
    assert log.index("KLT_CHECKED_GCELL_DETOUR") < log.index(
        "KLT_REJECTED_GCELL_DETOUR"
    )
    assert "CUGR did not report zero fractional overflow" in log
    assert "KLT_VERIFIED_GCELL_DETOUR" not in log


@_LIVE_ONLY
@pytest.mark.parametrize("allow_congestion", [False, True])
def test_live_die_spanning_wall_names_disconnected_net(
    tmp_path, monkeypatch, allow_congestion
):
    # The OBS runs from die boundary to die boundary. 544 um fits exactly
    # 200 unithd rows, so floorplan snapping leaves no channel at either end.
    monkeypatch.setenv("PDK", "sky130A")
    request = _live_request(
        tmp_path,
        "blocked_gcell_macro_wall.lef",
        [0, 0, 500, 544],
        [10, 0, 490, 544],
        69.0,
        0,
        route_allow_congestion=allow_congestion,
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, pdk_variant="sky130A")

    _assert_blocked_net(info.value)


def _assert_blocked_net(error):
    assert error.code == BLOCKED_GCELL_CODE
    block = error.details["congestion"]["global_route"]["blocked_gcell_segments"]
    assert block["edge_count"] > 0
    assert [entry["net"] for entry in block["nets"]] == ["n1"]
    assert block["nets"][0]["macros"]["inside_footprint"] == ["u_blk"]
