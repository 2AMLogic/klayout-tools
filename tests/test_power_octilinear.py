"""The octilinear (45-degree) resistor model of ``klt power`` (issue #11992).

The reference for a constant-width mitred conductor is its **centreline
estimate**, ``sheet_resistance * centreline length / width``; one test also
holds the model against a field solution built here (a finite-element mesh of
right triangles, which conforms exactly to 45-degree boundaries).
"""

from __future__ import annotations

import json
import math

import klayout.db as kdb
import pytest

from klayout_tools.ir_solver import solve_ir_drop
from klayout_tools.power import run_power

_SHEET = 0.1
_AMP = 1e-3

# The bounds documented in docs/cli/power.md, "45-degree segments".
_CENTRELINE_REL = 0.01
_FIELD_UNDER, _FIELD_OVER = 0.03, 0.06

_MITRED = [(0, 0), (50, 0), (80, 30), (130, 30)]
_MANHATTAN = [(0, 0), (50, 0), (50, 30), (130, 30)]


def _um(value: float) -> int:
    return int(round(value * 1000))


def _path(points, width) -> kdb.Polygon:
    return kdb.Path(
        [kdb.Point(_um(x), _um(y)) for x, y in points], _um(width)
    ).polygon()


def _polygon(*points) -> kdb.Polygon:
    return kdb.Polygon([kdb.Point(_um(x), _um(y)) for x, y in points])


def _centreline_ohm(points, width) -> float:
    length = sum(math.dist(a, b) for a, b in zip(points, points[1:], strict=False))
    return _SHEET * length / width


def _run(tmp_path, shapes, pad, load, *, amp=_AMP, limit=None, **spec_extra):
    """``klt power`` on ``shapes`` drawn on one metal, labelled at ``pad``,
    fed there and loaded with ``amp`` at ``load``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal, label = layout.layer(1, 0), layout.layer(1, 5)
    for shape in shapes:
        top.shapes(metal).insert(shape)
    top.shapes(label).insert(kdb.Text("VPWR", kdb.Trans(_um(pad[0]), _um(pad[1]))))
    gds = tmp_path / "bus.gds"
    layout.write(str(gds))
    role = {
        "name": "met1",
        "layer": "1/0",
        "label_layer": "1/5",
        "sheet_resistance_ohm_per_sq": _SHEET,
    }
    if limit is not None:
        role["current_limit_a_per_um"] = limit
    spec = {
        "power_nets": ["VPWR"],
        "stackup": [role],
        "pads": [
            {"name": "P", "net": "VPWR", "x_um": pad[0], "y_um": pad[1], "voltage_v": 1}
        ],
        "current_model": {
            "supply_net": "VPWR",
            "instances": [{"x_um": load[0], "y_um": load[1], "current_a": amp}],
        },
        **spec_extra,
    }
    path = tmp_path / "bus.json"
    path.write_text(json.dumps(spec))
    return run_power(str(gds), str(path))


def _island(report):
    (island,) = report["networks"][0]["islands"]
    return island


def _solved_ohm(report) -> float:
    island = _island(report)
    assert island["unsolved_reason"] is None
    solved = report["ir_drop_map"]["nets"][0]["islands"][0]
    assert solved["unsolved_node_count"] == 0
    return report["worst_case_droop_mv"] / 1e3 / _AMP


def _component_count(island) -> int:
    parent = {node["id"]: node["id"] for node in island["nodes"]}

    def find(node):
        while parent[node] != node:
            node = parent[node]
        return node

    for edge in island["edges"]:
        parent[find(edge["from"])] = find(edge["to"])
    return len({find(node) for node in parent})


# --- the issue's reproduction -------------------------------------------------


def test_mitred_bus_is_solved_and_announced(tmp_path):
    report = _run(tmp_path, [_path(_MITRED, 10)], _MITRED[0], _MITRED[-1])
    island = _island(report)
    assert island["nodes"] and island["edges"]
    assert _component_count(island) == 1
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm(_MITRED, 10), rel=_CENTRELINE_REL
    )
    assert _centreline_ohm(_MITRED, 10) == pytest.approx(1.424, abs=1e-3)
    (warning,) = [w for w in report["warnings"] if "octilinear" in w]
    assert "'VPWR'" in warning and "'VPWR#0'" in warning
    assert "3 straight run(s)" in warning


def test_manhattan_control_keeps_the_rectangle_mesh(tmp_path):
    report = _run(tmp_path, [_path(_MANHATTAN, 10)], _MANHATTAN[0], _MANHATTAN[-1])
    island = _island(report)
    assert (island["node_count"], island["edge_count"]) == (13, 12)
    assert report["worst_case_droop_mv"] == pytest.approx(1.6)
    assert not [w for w in report["warnings"] if "octilinear" in w]


# --- orientations, width/length ratios, a bare diagonal -----------------------


@pytest.mark.parametrize("mirror", [1, -1])
@pytest.mark.parametrize("angle", range(0, 360, 45))
@pytest.mark.parametrize(
    ("points", "width"),
    [
        (_MITRED, 10),
        (_MITRED, 2),
        ([(0, 0), (12, 0), (20, 8), (32, 8)], 10),
        ([(0, 0), (40, 40)], 10),
    ],
    ids=["long", "narrow", "short", "diagonal-only"],
)
def test_every_octilinear_orientation_meets_the_bound(
    tmp_path, points, width, angle, mirror
):
    cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    turned = [
        (x * cos - mirror * y * sin, x * sin + mirror * y * cos) for x, y in points
    ]
    report = _run(tmp_path, [_path(turned, width)], turned[0], turned[-1])
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm(points, width), rel=_CENTRELINE_REL
    )


def test_a_one_dbu_skewed_45_degree_edge_is_not_refused(tmp_path):
    # The mitred bus, with one diagonal running 30.001 um across for 30 um up.
    bus = _polygon(
        *[(0, -5), (52.072, -5), (82.073, 25), (130, 25)],
        *[(130, 35), (77.928, 35), (47.928, 5), (0, 5)],
    )
    assert any(
        e.dx() and e.dy() and abs(e.dx()) != abs(e.dy()) for e in bus.each_edge()
    )
    report = _run(tmp_path, [bus], (0, 0), (130, 30))
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm(_MITRED, 10), rel=_CENTRELINE_REL
    )


# --- against a field solution -------------------------------------------------


def _field_ohm(points, step: float) -> float:
    """Resistance between a polygon's left and right end caps, from linear
    finite elements on squares of side ``step`` um cut along both diagonals.
    Every octilinear edge through grid points is a mesh edge, and each right
    isosceles triangle is two conductances of ``1 / (2 * sheet)`` on its legs."""
    xs = [x for x, _ in points]
    ys = [y for _, y in points]

    def inside(x, y):
        hit = False
        for (ax, ay), (bx, by) in zip(points, points[1:] + points[:1], strict=True):
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                hit = not hit
        return hit

    ids: dict[tuple[int, int], int] = {}
    conductance: dict[tuple[int, int], float] = {}
    corners = [(0, 0), (1, 0), (1, 1), (0, 1)]
    for i in range(round((max(xs) - min(xs)) / step)):
        for j in range(round((max(ys) - min(ys)) / step)):
            x0, y0 = min(xs) + i * step, min(ys) + j * step
            for a, b in zip(corners, corners[1:] + corners[:1], strict=True):
                if not inside(
                    x0 + (a[0] + b[0] + 0.5) * step / 3,
                    y0 + (a[1] + b[1] + 0.5) * step / 3,
                ):
                    continue
                # Node keys are in half steps, so square centres are integral.
                centre = ids.setdefault((2 * i + 1, 2 * j + 1), len(ids))
                for dx, dy in (a, b):
                    corner = ids.setdefault((2 * (i + dx), 2 * (j + dy)), len(ids))
                    pair = (centre, corner)
                    conductance[pair] = conductance.get(pair, 0.0) + 0.5 / _SHEET
    last = round(2 * (max(xs) - min(xs)) / step)
    pads = {n: 1.0 for (i, _), n in ids.items() if i == 0}
    pads.update({n: 0.0 for (i, _), n in ids.items() if i == last})
    edges = [
        {"id": f"e{k}", "from": a, "to": b, "resistance_ohm": 1 / g}
        for k, ((a, b), g) in enumerate(conductance.items())
    ]
    solution = solve_ir_drop(list(ids.values()), edges, pads=pads, injections={})
    current = sum(
        solution["edge_currents"][e["id"]]
        * ((pads.get(e["from"]) == 1.0) - (pads.get(e["to"]) == 1.0))
        for e in edges
    )
    return 1.0 / abs(current)


@pytest.mark.parametrize(
    "outline",
    [
        # Straight runs 50 / 42 / 50 um on a 10 um conductor.
        [(0, 5), (48, 5), (78, 35), (130, 35), (130, 25), (82, 25), (52, -5), (0, -5)],
        # Straight runs about as long as the conductor is wide.
        [(0, 5), (8, 5), (18, 15), (30, 15), (30, 5), (22, 5), (12, -5), (0, -5)],
    ],
    ids=["long-runs", "runs-as-long-as-wide"],
)
def test_mitred_bus_agrees_with_a_field_solution(tmp_path, outline):
    end = (outline[3][0], outline[3][1] - 5)
    report = _run(tmp_path, [_polygon(*outline)], (0, 0), end)
    field = _field_ohm(outline, 1.0)
    assert -_FIELD_UNDER <= _solved_ohm(report) / field - 1 <= _FIELD_OVER


# --- edge geometry and electromigration ---------------------------------------


def _turned_45(points):
    half = math.sqrt(0.5)
    return [((x - y) * half, (x + y) * half) for x, y in points]


def test_narrow_diagonal_neck_is_over_limit_at_its_perpendicular_width(tmp_path):
    neck = _turned_45(
        [(0, -5), (30, -5), (30, -1), (50, -1), (50, -5), (80, -5)]
        + [(80, 5), (50, 5), (50, 1), (30, 1), (30, 5), (0, 5)]
    )
    pad, load = _turned_45([(0, 0), (80, 0)])
    report = _run(
        tmp_path, [_polygon(*neck)], pad, load, amp=2 * _AMP, limit=0.5 * _AMP
    )
    edges = {edge["id"]: edge for edge in _island(report)["edges"]}
    for edge in edges.values():
        # The width is across the diagonal (10 or 2), not along an axis (14.1).
        assert min(abs(edge["cross_um"] - w) for w in (2, 10)) < 0.01
        assert edge["resistance_ohm"] == pytest.approx(
            _SHEET * edge["length_um"] / edge["cross_um"], rel=1e-6
        )
        assert edge["current_limit_a"] == pytest.approx(
            0.5 * _AMP * edge["cross_um"], rel=1e-6
        )
    narrow = {i for i, e in edges.items() if e["cross_um"] < 3}
    assert narrow and len(narrow) < len(edges)
    (net,) = report["em_verdict"]["nets"]
    assert {f["edge_id"] for f in net["failing_edges"]} == narrow
    for solved in report["ir_drop_map"]["nets"][0]["islands"][0]["edges"]:
        assert solved["current_density_a_per_um"] == pytest.approx(
            2 * _AMP / edges[solved["id"]]["cross_um"], rel=1e-6
        )


# --- junctions ----------------------------------------------------------------


def test_diagonal_tap_off_a_rail(tmp_path):
    rail = kdb.Box(_um(0), _um(-5), _um(100), _um(5))
    tap = [(50, 0), (90, 40)]
    report = _run(tmp_path, [rail, _path(tap, 10)], (0, 0), tap[-1])
    assert _component_count(_island(report)) == 1
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm([(0, 0), *tap], 10), rel=_CENTRELINE_REL
    )


def test_diagonal_cross_keeps_both_conductors(tmp_path):
    arms = [_path([(0, 0), (60, 60)], 4), _path([(0, 60), (60, 0)], 4)]
    report = _run(tmp_path, arms, (0, 0), (60, 60))
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm([(0, 0), (60, 60)], 4), rel=_CENTRELINE_REL
    )


def test_chamfered_ring_with_a_strap_solves_as_the_loop_it_is(tmp_path):
    outer = [(10, 0), (90, 0), (100, 10), (100, 90), (90, 100), (10, 100)]
    inner = [(14.142, 10), (85.858, 10), (90, 14.142), (90, 85.858)]
    inner += [(85.858, 90), (14.142, 90), (10, 85.858), (10, 14.142)]
    ring = kdb.Region(_polygon(*outer, (0, 90), (0, 10))) - kdb.Region(_polygon(*inner))
    ring.insert(kdb.Box(_um(48), _um(5), _um(52), _um(95)))
    (shape,) = ring.merged().each()
    report = _run(tmp_path, [shape], (50, 5), (50, 95))
    assert _component_count(_island(report)) == 1
    side = _SHEET * (2 * 37.929 + 2 * 10 + 75.858) / 10
    strap = _SHEET * 90 / 4
    expected = 1 / (2 / side + 1 / strap)
    assert _solved_ohm(report) == pytest.approx(expected, rel=_CENTRELINE_REL)


def test_short_last_run_after_a_right_angle_keeps_its_own_direction(tmp_path):
    points = [
        (23.151, -39.154),
        (2.62, -59.686),
        (-68.302, -59.686),
        (-68.302, -73.317),
    ]
    report = _run(tmp_path, [_path(points, 10)], points[0], points[-1])
    assert _solved_ohm(report) == pytest.approx(
        _centreline_ohm(points, 10), rel=_CENTRELINE_REL
    )


def test_a_clipped_corner_beside_a_branch_is_not_taken_for_a_neck(tmp_path):
    bus = [(19.329, 11.476), (21.929, 8.876), (27.367, 8.876), (30.674, 12.183)]
    root, end = (29.0205, 10.5295), (29.021, 20.899)
    shapes = [_path(bus, 1), _path([root, end], 2)]
    (merged,) = kdb.Region(shapes).merged().each()
    report = _run(tmp_path, [merged], bus[0], end)
    assert _component_count(_island(report)) == 1
    assert _solved_ohm(report) > 0


@pytest.mark.parametrize(
    "end",
    [
        [(100, 0), (100, 7), (97, 10)],  # one corner chamfered
        [(100, 0), (100, 0.5), (90.5, 10)],  # slanted cap
    ],
    ids=["chamfer", "slanted"],
)
def test_slanted_end_cap_carries_the_segment_on(tmp_path, end):
    report = _run(tmp_path, [_polygon((0, 0), *end, (0, 10))], (0, 5), (100, 5))
    (xmax,) = {max(node["x_um"] for node in _island(report)["nodes"])}
    assert 94 < xmax < 100
    assert _solved_ohm(report) == pytest.approx(_SHEET * xmax / 10, rel=1e-6)


def test_taper_errs_high_within_its_documented_figure(tmp_path):
    taper = [(0, -5), (30, -5), (34, -1), (44, -1), (48, -5), (78, -5)]
    taper += [(78, 5), (48, 5), (44, 1), (34, 1), (30, 5), (0, 5)]
    report = _run(tmp_path, [_polygon(*taper)], (0, 0), (78, 0))
    # Field solution of this outline: 1.2992 ohm.
    assert 1.2992 < _solved_ohm(report) < 1.2992 * 1.04


# --- what stays unsolved ------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "reason"),
    [
        (_path([(0, 0), (50, 0), (93.3, 25)], 10), "only multiples of 45 degrees"),
        (
            _polygon((0, 0), (100, 0), (100, 100)),
            "no straight constant-width segment",
        ),
        (
            _polygon(
                (0, 0), (46, 0), (50, 4), (54, 0), (100, 0),
                (100, 10), (54, 10), (50, 6), (46, 10), (0, 10),
            ),
            "it necks",
        ),
        (_polygon((0, 0), (80, 0), (80, 64), (20, 4), (0, 4)), "too large"),
    ],
    ids=["30-degrees", "triangle", "v-notch", "wedge"],
)  # fmt: skip
def test_geometry_the_model_cannot_cover_stays_unsolved(tmp_path, shape, reason):
    report = _run(tmp_path, [shape], (1, 1), (2, 1))
    island = _island(report)
    assert (island["nodes"], island["edges"]) == ([], [])
    assert "axis-aligned" in island["unsolved_reason"]
    assert reason in island["unsolved_reason"]
    assert any("unsolved" in warning for warning in report["warnings"])


def test_the_mesh_cell_cap_bounds_the_octilinear_model_too(tmp_path):
    report = _run(
        tmp_path,
        [_path(_MITRED, 10)],
        _MITRED[0],
        _MITRED[-1],
        max_decomposition_cells=4,
    )
    assert "mesh-cell cap" in _island(report)["unsolved_reason"]
