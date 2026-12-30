"""Boundary ports read back from routed GDS on both CMOS row stacks."""

import json
from collections import Counter

import klayout.db as kdb
import pytest

from cmos_row_geometry_support import build, single
from cmos_row_plan_support import FIXTURES, PAIR_ROLES
from klayout_tools.cmos_row import RowError, normalize_spice_row
from klayout_tools.cmos_row_grid import build_row_grid
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_router import route_row, write_row_routing
from klayout_tools.drc import run_drc
from test_cmos_row_router import (
    CUTS,
    METALS,
    STACKS,
    VARIANTS,
    assert_routing_rules,
    reach,
    shorted,
)

# Extraction label purposes, in the same order as METALS.
LABELS = {"sky130": ((68, 5), (69, 5)), "gf180mcu": ((34, 10), (36, 10))}


def boundary_labels(loaded, pdk, bounds):
    """Read every boundary text on both label purposes, retaining duplicates."""
    left, bottom, right, top = bounds
    labels = Counter()
    for metal, pair in zip(METALS[pdk], LABELS[pdk], strict=True):
        for shape in loaded.top_cell().shapes(loaded.layer(*pair)).each():
            if shape.is_text():
                t = shape.text
                if t.x in (left, right) or t.y in (bottom, top):
                    labels[t.string, metal, t.x, t.y] += 1
    return labels


def check_connections(loaded, doc, ports):
    pdk, top = doc["pdk"], loaded.top_cell()
    table, metals, cut = STACKS[pdk], METALS[pdk], CUTS[pdk]
    reached = {}
    for port in ports:
        name, metal = port["name"], port["layer"]
        x, y = port["x_dbu"], port["y_dbu"]
        region = kdb.Region(top.shapes(loaded.layer(*table[metal]))).merged()
        assert any(poly.inside(kdb.Point(x, y)) for poly in region.each()), port
        reached[name] = reach(
            loaded, top, table, cut, metal, [x - 1, y - 1, x + 1, y + 1]
        )
    for a in doc["access"]:
        net, metal, box = a["net"], a["layer"], a["box_dbu"]
        if net not in reached:  # Include internal nets in the isolation check.
            reached[net] = reach(loaded, top, table, cut, metal, box)
        assert (single(box) - reached[net][metal]).is_empty(), a
    assert shorted(reached, metals) == []


def check_jog(doc, routing, name, x):
    """A horizontal leg joins the requested X to an original track on M2."""
    pdk = doc["pdk"]
    grid = build_row_grid(
        pdk=pdk,
        variant=VARIANTS[pdk],
        dbu_um=doc["dbu_um"],
        bounds_dbu=doc["bounds_dbu"],
        access=doc["access"],
        obstacles=doc["obstacles"],
        net=name,
    )
    assert x not in grid["xs"]
    for wire in routing["wires"]:
        if wire["net"] == name and wire["layer"] == METALS[pdk][1]:
            (xa, ya), (xb, yb) = wire["start_dbu"], wire["end_dbu"]
            if ya == yb and x in (xa, xb) and {xa, xb}.intersection(grid["xs"]):
                return
    pytest.fail(f"No jog from {name} at {x} to a track on {pdk}")


@pytest.mark.parametrize("pdk,right", [("sky130", 2180), ("gf180mcu", 3085)])
@pytest.mark.parametrize("constrained", [False, True])
def test_boundary_ports_from_spice_to_gds(pdk, right, constrained, tmp_path):
    requests = (
        {
            "Z": {"edge": "left", "x_dbu": 0},
            "bIAS": {"edge": "right", "x_dbu": right},
            "Pb": {"edge": "top", "x_dbu": 850},
            "Nb": {"x_dbu": 850},
            "Vn": {"edge": "bottom"},
        }
        if constrained
        else {}
    )
    row = normalize_spice_row(
        FIXTURES / f"{pdk}.spice",
        top="pair",
        pdk=pdk,
        dbu_um=0.001,
        port_constraints=requests,
        **PAIR_ROLES,
    )
    doc = build(row, plan_row(row))
    options = dict(
        ports=row["ports"],
        port_constraints=row["port_constraints"],
        variant=VARIANTS[pdk],
    )
    routing = route_row(doc, **options)
    assert json.dumps(routing) == json.dumps(route_row(doc, **options))
    assert routing["schema_version"] == "klt.cmos_row.routing/1"
    ports = routing["ports"]
    assert [p["name"] for p in ports] == ["Z", "Bias", "Vp", "Vn", "Pb", "Nb"]
    left, bottom, right, top = doc["bounds_dbu"]
    for p in ports:
        x, y = p["x_dbu"], p["y_dbu"]
        assert type(x) is int and type(y) is int
        assert left <= x <= right and bottom <= y <= top
        assert {
            "left": x == left,
            "right": x == right,
            "bottom": y == bottom,
            "top": y == top,
        }[p["edge"]]
        request = row["port_constraints"].get(p["name"], {})
        assert all(p[k] == value for k, value in request.items())
    if constrained:
        assert {p["edge"] for p in ports} == {"left", "right", "bottom", "top"}
        assert (
            len({tuple(a["box_dbu"]) for a in doc["access"] if a["net"] == "Pb"}) == 1
        )
        check_jog(doc, routing, "Pb", 850)

    check_gds(doc, routing, tmp_path)


def check_gds(doc, routing, tmp_path):
    pdk, ports = doc["pdk"], routing["ports"]
    path = write_row_routing(doc, routing, tmp_path / "row.gds")
    loaded = kdb.Layout()
    loaded.read(path)
    assert boundary_labels(loaded, pdk, doc["bounds_dbu"]) == Counter(
        (p["name"], p["layer"], p["x_dbu"], p["y_dbu"]) for p in ports
    )
    check_connections(loaded, doc, ports)
    assert_routing_rules(loaded, routing, pdk)
    bounds = kdb.Box(*doc["bounds_dbu"])
    for pair in STACKS[pdk].values():
        assert bounds.contains(loaded.top_cell().bbox(loaded.layer(*pair)).p1)
        assert bounds.contains(loaded.top_cell().bbox(loaded.layer(*pair)).p2)
    drc = run_drc(path, pdk)
    assert (drc["status"], drc["violations"]) == ("clean", [])


def test_bottom_port_keeps_gf180mcu_rail_stubs_and_vias_on_grid(tmp_path):
    pdk = "gf180mcu"
    row = normalize_spice_row(
        FIXTURES / f"{pdk}.spice", top="pair", pdk=pdk, dbu_um=0.001, **PAIR_ROLES
    )
    doc = build(row, plan_row(row))
    routing = route_row(
        doc,
        ports=row["ports"],
        port_constraints={"Pb": {"edge": "bottom", "x_dbu": 850}},
        variant=VARIANTS[pdk],
    )
    pb = next(p for p in routing["ports"] if p["name"] == "Pb")
    assert (pb["edge"], pb["x_dbu"], pb["y_dbu"]) == ("bottom", 850, 0)
    check_gds(doc, routing, tmp_path)


@pytest.mark.parametrize("pdk", ["sky130", "gf180mcu"])
@pytest.mark.parametrize("corner", ["left", "right"])
def test_existing_supply_can_be_labeled_near_a_corner(pdk, corner, tmp_path):
    row = normalize_spice_row(
        FIXTURES / f"{pdk}.spice", top="pair", pdk=pdk, dbu_um=0.001, **PAIR_ROLES
    )
    doc = build(row, plan_row(row))
    _, _, right, top = doc["bounds_dbu"]
    x = 50 if corner == "left" else right - 50
    routing = route_row(
        doc,
        ports=row["ports"],
        port_constraints={"Vp": {"edge": "top", "x_dbu": x}},
        variant=VARIANTS[pdk],
    )
    vp = next(p for p in routing["ports"] if p["name"] == "Vp")
    assert (vp["layer"], vp["edge"], vp["x_dbu"], vp["y_dbu"]) == (
        METALS[pdk][0],
        "top",
        x,
        top,
    )
    check_gds(doc, routing, tmp_path)


def simple_row():
    return {
        "schema_version": "klt.cmos_row.geometry/1",
        "pdk": "sky130",
        "dbu_um": 0.001,
        "bounds_dbu": [0, 0, 6000, 4000],
        "access": [
            {"net": "A", "layer": "met1.drawing", "box_dbu": [2800, 3000, 3200, 3400]},
            {"net": "B", "layer": "met1.drawing", "box_dbu": [1300, 1600, 1700, 2000]},
        ],
        "obstacles": [],
    }


def test_reserve_the_later_constrained_port_first():
    doc = simple_row()
    preferred = route_row(doc, ports=["A"])["ports"][0]
    assert (preferred["edge"], preferred["x_dbu"]) == ("top", 3000)
    a, b = route_row(
        doc, ports=["A", "B"], port_constraints={"B": {"edge": "top", "x_dbu": 3000}}
    )["ports"]
    assert (a["name"], b["name"]) == ("A", "B")
    assert (b["x_dbu"], b["y_dbu"]) == (3000, 4000)
    assert (a["x_dbu"], a["y_dbu"]) != (b["x_dbu"], b["y_dbu"])


@pytest.mark.parametrize("request_x", [3000, 3005])
def test_conflicting_slots_name_both_ports(request_x):
    constraints = {
        n: {"edge": "top", "x_dbu": x} for n, x in (("A", 3000), ("B", request_x))
    }
    with pytest.raises(RowError) as exc:
        route_row(simple_row(), ports=["A", "B"], port_constraints=constraints)
    assert exc.value.code == "infeasible_port"
    assert "'A'" in str(exc.value) and "'B'" in str(exc.value)


@pytest.mark.parametrize(
    "constraint,code",
    [
        ({"x_dbu": -5}, "infeasible_port"),
        ({"x_dbu": 6005}, "infeasible_port"),
        ({"edge": "left", "x_dbu": 5}, "infeasible_port"),
        ({"edge": "right", "x_dbu": 5995}, "infeasible_port"),
        ({"edge": "top", "x_dbu": 3001}, "infeasible_port"),
        ({"x_dbu": 0.5}, "invalid_port_constraint"),
    ],
)
def test_unachievable_and_malformed_requests(constraint, code, tmp_path):
    doc = simple_row()
    path = tmp_path / "failed.gds"
    before = json.dumps(doc)
    with pytest.raises(RowError) as exc:
        write_row_routing(
            doc, route_row(doc, ports=["A"], port_constraints={"A": constraint}), path
        )
    assert exc.value.code == code and "A" in str(exc.value)
    assert json.dumps(doc) == before and not path.exists()


def test_blocked_access_and_search_limit():
    doc = simple_row()
    options = dict(ports=["B"], port_constraints={"B": {"edge": "top", "x_dbu": 4500}})
    with pytest.raises(RowError) as exc:
        route_row(doc, max_nodes=0, **options)
    assert exc.value.code == "search_limit"
    # A wall in front of the pad isolates an otherwise legal slot.
    for wall in ([0, 2900, 6000, 3100], [4200, 3300, 4800, 4000]):
        doc["obstacles"] = [
            {"layer": metal, "box_dbu": wall, "net": None} for metal in METALS["sky130"]
        ]
        with pytest.raises(RowError) as exc:
            route_row(doc, **options)
        assert exc.value.code == "infeasible_port" and "'B'" in str(exc.value)


def test_isolated_layer_retries_the_same_exact_slot_on_the_other_metal():
    doc = simple_row()
    doc["obstacles"] = [
        {"net": None, "layer": "met1.drawing", "box_dbu": [0, 2900, 6000, 3100]},
        {"net": None, "layer": "via.drawing", "box_dbu": [0, 3100, 6000, 4000]},
    ]
    routing = route_row(
        doc, ports=["B"], port_constraints={"B": {"edge": "top", "x_dbu": 4500}}
    )
    assert routing["ports"] == [
        {
            "name": "B",
            "layer": "met2.drawing",
            "edge": "top",
            "x_dbu": 4500,
            "y_dbu": 4000,
        }
    ]


def blocked_corridor():
    m1 = METALS["sky130"][0]
    doc = simple_row()
    doc["access"] = [
        {"net": "A", "layer": m1, "box_dbu": [750, 1650, 1150, 2050]},
        {"net": "A", "layer": m1, "box_dbu": [5150, 1650, 5550, 2050]},
        {"net": "B", "layer": m1, "box_dbu": [4000, 3000, 4350, 3350]},
    ]
    doc["obstacles"] = [
        {"net": None, "layer": m1, "box_dbu": [2750, 0, 3500, 3200]},
        {"net": None, "layer": CUTS["sky130"], "box_dbu": [0, 0, 3510, 4000]},
    ]
    return doc


@pytest.mark.parametrize("alternate", [True, False])
def test_port_blocking_an_internal_net_retries_the_same_exact_point(
    alternate, tmp_path
):
    doc = blocked_corridor()
    m2 = METALS["sky130"][1]
    if not alternate:
        doc["obstacles"].append(
            {"net": None, "layer": m2, "box_dbu": [2800, 3650, 3200, 4000]}
        )
    assert any(w["net"] == "A" for w in route_row(doc)["wires"])
    options = dict(ports=["B"], port_constraints={"B": {"edge": "top", "x_dbu": 3000}})
    if not alternate:
        with pytest.raises(RowError, match=r"Port 'B'.*net 'A'") as exc:
            route_row(doc, **options)
        assert exc.value.code == "infeasible_port"
        return

    routing = route_row(doc, **options)
    assert {w["net"] for w in routing["wires"]} == {"A", "B"}
    assert routing["ports"] == [
        {"name": "B", "layer": m2, "edge": "top", "x_dbu": 3000, "y_dbu": 4000}
    ]
    # Materialize the access and the M1 wall. The via obstacle is a keepout.
    doc.update(
        cell="corridor",
        layers=STACKS["sky130"],
        labels=[],
        shapes=[*doc["access"], doc["obstacles"][0]],
    )
    path = write_row_routing(doc, routing, tmp_path / "corridor.gds")
    loaded = kdb.Layout()
    loaded.read(path)
    check_connections(loaded, doc, routing["ports"])


def test_a_pad_is_not_blamed_for_an_already_unroutable_net():
    doc = blocked_corridor()
    doc["obstacles"][0]["box_dbu"][3] = 4000  # Close A's corridor in the base row.
    with pytest.raises(RowError, match="Net 'A'") as exc:
        route_row(
            doc, ports=["B"], port_constraints={"B": {"edge": "top", "x_dbu": 4500}}
        )
    assert exc.value.code == "unroutable"


def test_existing_corner_metal_reserves_space_across_layers():
    m1, m2 = METALS["sky130"]
    doc = simple_row()
    doc["access"] = [
        {"net": "A", "layer": m1, "box_dbu": [0, 3500, 400, 4000]},
        {"net": "B", "layer": m2, "box_dbu": [0, 3500, 400, 4000]},
    ]
    requests = {"A": {"edge": "top", "x_dbu": 50}, "B": {"edge": "top", "x_dbu": 200}}
    with pytest.raises(RowError, match="Port 'B' conflicts.*'A'") as exc:
        route_row(doc, ports=["A", "B"], port_constraints=requests)
    assert exc.value.code == "infeasible_port"


def test_ports_must_declare_distinct_nets_with_access():
    for ports in ("A", [""], ["A", "a"]):
        with pytest.raises(RowError) as exc:
            route_row(simple_row(), ports=ports)
        assert exc.value.code == "invalid_port_constraint"
    with pytest.raises(RowError) as exc:
        route_row(simple_row(), ports=["Missing"])
    assert exc.value.code == "infeasible_port" and "Missing" in str(exc.value)


# Same-net metal that a new M1 pad or its connecting wire only clips: the
# union pinches to a narrow neck, closes an undersized hole, or both.
CORNER_METAL = [
    ("sky130", [3065, 3000, 3800, 3405]),
    ("gf180mcu", [3110, 3000, 3800, 3375]),
    ("sky130", [2900, 3000, 3800, 3420]),  # the hole alone
]


def corner_row(pdk, metal):
    m1 = METALS[pdk][0]
    access = [{"net": "A", "layer": m1, "box_dbu": [3400, 3350, 3850, 3990]}]
    obstacles = [{"net": "A", "layer": m1, "box_dbu": metal}]
    doc = simple_row()
    doc.update(
        pdk=pdk,
        access=access,
        obstacles=obstacles,
        cell="corner",
        layers=STACKS[pdk],
        labels=[],
        shapes=[*access, *obstacles],
    )
    return doc


@pytest.mark.parametrize("pdk,metal", CORNER_METAL)
def test_pad_that_merges_into_illegal_metal_retries_another_candidate(
    pdk, metal, tmp_path
):
    doc = corner_row(pdk, metal)
    routing = route_row(
        doc, ports=["A"], port_constraints={"A": {"edge": "top", "x_dbu": 3000}}
    )
    assert routing["ports"] == [
        {
            "name": "A",
            "layer": METALS[pdk][1],
            "edge": "top",
            "x_dbu": 3000,
            "y_dbu": 4000,
        }
    ]
    check_gds(doc, routing, tmp_path)


@pytest.mark.parametrize(
    "metal,defect", [(CORNER_METAL[0][1], "neck"), (CORNER_METAL[2][1], "hole of")]
)
def test_pad_that_only_merges_into_illegal_metal_is_infeasible(metal, defect):
    doc = corner_row("sky130", metal)
    m1, m2 = METALS["sky130"]
    # Keep out all of M2 and the M1 detour below, leaving only the short join.
    doc["obstacles"] += [
        {"net": None, "layer": m2, "box_dbu": [0, 0, 6000, 4000]},
        {"net": None, "layer": m1, "box_dbu": [0, 2400, 6000, 2600]},
    ]
    with pytest.raises(RowError, match=f"Port 'A'.*{defect}") as exc:
        route_row(
            doc, ports=["A"], port_constraints={"A": {"edge": "top", "x_dbu": 3000}}
        )
    assert exc.value.code == "infeasible_port"
