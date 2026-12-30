"""The CMOS row router: routes join every net, stay apart, and fail by name.

Expected values are literals from the cited rule sources (see
``_cmos_row_grid_support``), never from the curated DRC engine, which the
last tests run as a cross-check.
"""

import json
import os
import subprocess
import sys
from itertools import combinations

import klayout.db as kdb
import pytest

from _cmos_row_grid_support import FAMILIES, dbu
from cmos_row_geometry_support import (
    build,
    cases,
    gf180mcu,
    gf180mcu_cases,
    single,
    sized,
    tied,
)
from cmos_row_plan_support import cell
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_negotiate import MAX_ROUNDS
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_router import (
    SCHEMA_VERSION,
    route_row,
    routed_layout,
    routing_shapes,
    wire_box,
    write_row_routing,
)
from klayout_tools.drc import run_drc

#: The transmission gate ``Y = A ? S`` with its select inverter, bodies on
#: the rails: ``N1 (Y, S, A)``, ``P1 (Y, SB, A)``, ``N2 (SB, S, VSS)``,
#: ``P2 (SB, S, VDD)``.
TG_MUX = cell(
    {"N1": ("Y", "S", "A"), "N2": ("SB", "S", "VSS")},
    {"P1": ("Y", "SB", "A"), "P2": ("SB", "S", "VDD")},
)
STACKS = {
    "sky130": {
        "met1.drawing": (68, 20),
        "met2.drawing": (69, 20),
        "via.drawing": (68, 44),
    },
    "gf180mcu": {"Metal1": (34, 0), "Metal2": (36, 0), "Via1": (35, 0)},
}
METALS = {"sky130": ("met1.drawing", "met2.drawing"), "gf180mcu": ("Metal1", "Metal2")}
CUTS = {"sky130": "via.drawing", "gf180mcu": "Via1"}
AREAS = {"sky130": (83_000, 67_600), "gf180mcu": (144_400, 144_400)}
VARIANTS = {"sky130": "sky130A", "gf180mcu": "gf180mcuD"}


def tg_mux(pdk):
    row = sized(tied(TG_MUX)) if pdk == "sky130" else gf180mcu(tied(TG_MUX), "mos")
    return row, plan_row(row)


def routable():
    """Every in-tree row plus the transmission gate mux of both families."""
    yield from ((("sky130", name), row, plan) for name, row, plan in cases())
    yield from ((("gf180mcu", name), row, plan) for name, row, plan in gf180mcu_cases())
    yield ("sky130", "tgmux"), *tg_mux("sky130")
    yield ("gf180mcu", "tgmux"), *tg_mux("gf180mcu")


ROUTABLE = [key for key, _, _ in routable()]


def routed(key):
    _, row, plan = next(c for c in routable() if c[0] == key)
    doc = build(row, plan)
    return doc, route_row(doc, variant=VARIANTS[key[0]])


def reach(loaded, top, table, cut, seed_layer, seed_box):
    """Every metal shape reachable from a seed through overlaps and the cut."""
    shapes = {
        n: kdb.Region(top.shapes(loaded.layer(*pair))).merged()
        for n, pair in table.items()
    }
    found = {n: kdb.Region() for n in table if n != cut}
    found[seed_layer] += single(seed_box)
    while True:
        before = sum(r.count() for r in found.values())
        for n in found:
            found[n] = shapes[n].interacting(found[n])
        hot = shapes[cut].interacting(sum(found.values(), kdb.Region()))
        for n in found:
            found[n] |= shapes[n].interacting(hot)
        if sum(r.count() for r in found.values()) == before:
            return found


def shorted(reached, metals):
    """Every pair of nets, of all pairs, whose conductors share metal."""
    return [
        (a, b)
        for a, b in combinations(sorted(reached), 2)
        if not all((reached[a][m] & reached[b][m]).is_empty() for m in metals)
    ]


def test_a_short_between_the_first_and_last_net_is_reported():
    """The two nets need not be neighbours in name order."""
    reached = {net: {"m1": kdb.Region(), "m2": kdb.Region()} for net in "ABY"}
    reached["A"]["m2"] += single([0, 0, 10, 10])
    reached["Y"]["m2"] += single([5, 5, 15, 15])
    assert shorted(reached, ("m1", "m2")) == [("A", "Y")]


@pytest.mark.parametrize("key", ROUTABLE)
def test_every_net_is_one_conductor_and_nets_stay_apart(key, tmp_path):
    """Each net with two or more distinct terminals is one connected metal
    shape, read from the written layout rather than the router's output, and
    distinct nets share nothing. Repeated runs give the identical route."""
    doc, routing = routed(key)
    pdk = key[0]
    assert routing["schema_version"] == SCHEMA_VERSION == "klt.cmos_row.routing/1"
    assert routing["ports"] == []
    assert json.dumps(routing) == json.dumps(route_row(doc, variant=VARIANTS[pdk]))
    path = write_row_routing(doc, routing, tmp_path / "row.gds")
    loaded = kdb.Layout()
    loaded.read(path)
    top = loaded.top_cell()
    table = STACKS[pdk]
    metals, cut = METALS[pdk], CUTS[pdk]
    m1 = metals[0]
    nets = {}
    for entry in doc["access"]:
        nets.setdefault(entry["net"], set()).add(tuple(entry["box_dbu"]))
    reached = {
        net: reach(loaded, top, table, cut, m1, min(boxes))
        for net, boxes in nets.items()
    }
    for net, boxes in nets.items():
        if len(boxes) < 2:
            continue
        for box in boxes:
            assert (reached[net][m1] & single(box)).count(), (net, box)
    assert shorted(reached, metals) == []
    for wire in routing["wires"]:
        i = metals.index(wire["layer"])
        assert wire["width_dbu"] == dbu(FAMILIES[pdk]["width"][i])
        x0, y0, x1, y1 = wire["start_dbu"] + wire["end_dbu"]
        assert x0 == x1 or y0 == y1
        assert all(v % 5 == 0 for v in wire_box(wire))
    assert {v["net"] for v in routing["vias"]} <= set(nets)


@pytest.mark.parametrize(
    "key",
    [
        ("sky130", "nand"),
        ("gf180mcu", "chain"),
        ("sky130", "tgmux"),
        ("gf180mcu", "tgmux"),
    ],
)
def test_spacing_vias_and_area_independent_of_the_deck(key):
    """On the merged, per-net metal: every shape is at least the minimum
    area, no shape is wide, different nets keep the plain space, each via's
    cut is the fixed square under both pads by the enclosure rule, and
    cuts keep their spacing."""
    doc, routing = routed(key)
    assert_routing_rules(routed_layout(doc, routing), routing, key[0])


def assert_routing_rules(loaded, routing, pdk):
    fam = FAMILIES[pdk]
    metals, cut, table = METALS[pdk], CUTS[pdk], STACKS[pdk]
    top = loaded.top_cell()
    assert {s["role"] for s in routing_shapes(routing, pdk)} == {"route", "via", "pad"}
    for i, metal in enumerate(metals):
        everything = kdb.Region(top.shapes(loaded.layer(*table[metal]))).merged()
        assert all(p.area() >= AREAS[pdk][i] for p in everything.each())
        assert everything.sized(-dbu(fam["threshold"])).is_empty()  # nothing wide
        assert everything.space_check(dbu(fam["space"][i])).count() == 0
        assert everything.width_check(dbu(fam["width"][i])).count() == 0
    cuts = kdb.Region(top.shapes(loaded.layer(*table[cut]))).merged()
    assert cuts.count() == len(routing["vias"])
    assert cuts.width_check(dbu(fam["via"])).count() == 0
    assert cuts.space_check(dbu(fam["via_space"])).count() == 0
    for via in routing["vias"]:
        assert via["lower_layer"] == metals[0] and via["upper_layer"] == metals[1]
        assert via["cut_layer"] == cut
        x0, y0, x1, y1 = via["cut_box_dbu"]
        assert (x1 - x0, y1 - y0) == (dbu(fam["via"]), dbu(fam["via"]))
        for key_pad, metal in (("lower_box_dbu", 0), ("upper_box_dbu", 1)):
            pad = via[key_pad]
            enclose = dbu(fam["enclosure"][metal])
            assert pad[2] - pad[0] == pad[3] - pad[1] >= dbu(fam["via"]) + 2 * enclose
            assert pad[0] + enclose <= x0 and x1 + enclose <= pad[2]
            assert pad[1] + enclose <= y0 and y1 + enclose <= pad[3]
            region = kdb.Region(
                top.shapes(loaded.layer(*table[metals[metal]]))
            ).merged()
            assert (region & single(pad)).area() == single(pad).area()


@pytest.mark.parametrize(
    "key", [("sky130", "nand"), ("gf180mcu", "chain"), ("gf180mcu", "tgmux")]
)
def test_routed_rows_are_clean_on_the_curated_deck(key, tmp_path):
    doc, routing = routed(key)
    path = write_row_routing(doc, routing, tmp_path / "row.gds")
    report = run_drc(path, key[0])
    assert (report["status"], report["violations"]) == ("clean", [])


def test_a_wide_foreign_conductor_gets_the_wide_metal_space():
    """sky130 ``m1.3ab``: a wire keeps 0.28 um from metal over 3 um wide."""
    fam = FAMILIES["sky130"]
    m1, m2, via = fam["layers"]
    wide = {"layer": m1, "box_dbu": [0, 0, 4000, 4000], "net": "BIG"}
    routing = route_row(
        {
            "schema_version": "klt.cmos_row.geometry/1",
            "pdk": "sky130",
            "dbu_um": 0.001,
            "bounds_dbu": [0, 0, 12000, 4000],
            "access": [
                {"net": "A", "layer": m1, "box_dbu": [b, b2, b + 1000, b2 + 1000]}
                for b, b2 in ((4600, 1500), (11000, 1500))
            ],
            "obstacles": [wide],
        }
    )
    assert routing["vias"] == []
    left = min(wire_box(w)[0] for w in routing["wires"])
    assert left - 4000 >= dbu(fam["wide"][0])


def test_unroutable_names_the_net_and_returns_nothing():
    fam = FAMILIES["sky130"]
    m1, m2, via = fam["layers"]
    doc = {
        "schema_version": "klt.cmos_row.geometry/1",
        "pdk": "sky130",
        "cell": "walled",
        "dbu_um": 0.001,
        "bounds_dbu": [0, 0, 4000, 4000],
        "layers": {m1: [68, 20]},
        "shapes": [],
        "labels": [],
        "access": [
            {
                "net": "A",
                "layer": m1,
                "box_dbu": [200, 200, 600, 600],
                "device_id": "MN",
                "terminal": "D",
            },
            {
                "net": "A",
                "layer": m1,
                "box_dbu": [3400, 3400, 3800, 3800],
                "device_id": "MP",
                "terminal": "D",
            },
        ],
        "obstacles": [
            {"layer": m1, "box_dbu": [1800, 0, 2200, 4000], "net": None},
            {"layer": m2, "box_dbu": [1800, 0, 2200, 4000], "net": None},
        ],
    }
    with pytest.raises(RowError) as exc:
        route_row(doc)
    assert exc.value.code == "unroutable"
    assert "'A'" in str(exc.value) and "MP.D" in str(exc.value)
    walled = dict(
        doc, obstacles=[{"layer": m1, "box_dbu": [0, 0, 4000, 4000], "net": None}]
    )
    with pytest.raises(RowError) as exc:
        route_row(walled)
    assert (exc.value.code, "MN.D" in str(exc.value)) == ("unroutable", True)


def test_limits_and_handoff_validation():
    doc, _ = routed(("sky130", "pair"))
    with pytest.raises(RowError) as exc:
        route_row(doc, max_nodes=0)
    assert exc.value.code == "search_limit"
    for bad in (-1, 1.5, True):
        with pytest.raises(RowError) as exc:
            route_row(doc, max_nodes=bad)
        assert exc.value.code == "invalid_limit"
    with pytest.raises(RowError) as exc:
        route_row(doc, variant="gf180mcuD")
    assert exc.value.code == "unsupported_variant"
    for broken in (
        None,
        {},
        dict(doc, schema_version="klt.cmos_row.schedule/1"),
        dict(doc, access=None),
    ):
        with pytest.raises(RowError) as exc:
            route_row(broken)
        assert exc.value.code == "invalid_geometry"


def test_single_terminal_nets_draw_nothing():
    doc, routing = routed(("sky130", "pair"))
    nets = {a["net"] for a in doc["access"]}
    assert "MID" in nets
    assert not [w for w in routing["wires"] if w["net"] == "MID"]
    assert not [v for v in routing["vias"] if v["net"] == "MID"]


def test_gf180mcu_tg_mux_routes():
    """``SB``, ``A`` and ``Y`` compete for the gate band: the joint route
    needs one of them to take a way that is longer than its own shortest."""
    row, plan = tg_mux("gf180mcu")
    route_row(build(row, plan), variant="gf180mcuD")


def test_a_dead_end_tree_is_grown_from_another_terminal():
    """A random row whose net ``x`` has a tree from another terminal than its
    first: growing only from the first one ends with no path."""
    row = sized(
        tied(
            cell(
                {"N1": ("Z", "A", "Z"), "N2": ("B", "x", "y")},
                {"P1": ("x", "x", "x"), "P2": ("y", "y", "Z")},
            )
        )
    )
    routing = route_row(build(row, plan_row(row)))
    assert "x" in {wire["net"] for wire in routing["wires"]}


def test_two_cuts_of_one_net_keep_the_cut_spacing():
    """A random row on which the cheapest trees put two vias of one net 0.03 um
    apart: metal spacing alone does not catch that."""
    row = sized(
        tied(
            cell(
                {
                    "N1": ("Z", "A", "Z"),
                    "N2": ("y", "B", "VSS"),
                    "N3": ("x", "B", "A"),
                },
                {
                    "P1": ("x", "x", "y"),
                    "P2": ("x", "A", "VDD"),
                    "P3": ("B", "A", "x"),
                },
            )
        )
    )
    doc = build(row, plan_row(row))
    routing = route_row(doc)
    loaded = routed_layout(doc, routing)
    cuts = kdb.Region(loaded.top_cell().shapes(loaded.layer(68, 44))).merged()
    assert cuts.count() == len(routing["vias"])
    assert cuts.space_check(dbu(FAMILIES["sky130"]["via_space"])).count() == 0


def one_gap(*nets):
    """A sky130 cell cut in two by a wall: M2 is shut from top to bottom, and
    M1 has one gap that holds a single track. Each net of ``nets`` has a
    terminal on either side."""
    m1, m2, via = FAMILIES["sky130"]["layers"]
    rows = {"A": 600, "B": 3000}
    return {
        "schema_version": "klt.cmos_row.geometry/1",
        "pdk": "sky130",
        "dbu_um": 0.001,
        "bounds_dbu": [0, 0, 4000, 4000],
        "access": [
            {
                "net": net,
                "layer": m1,
                "box_dbu": [x, rows[net], x + 400, rows[net] + 400],
            }
            for net in nets
            for x in (200, 3400)
        ],
        "obstacles": [
            {"layer": m1, "box_dbu": [1800, 0, 2200, 1700], "net": None},
            {"layer": m1, "box_dbu": [1800, 2300, 2200, 4000], "net": None},
            {"layer": m2, "box_dbu": [1800, 0, 2200, 4000], "net": None},
        ],
    }


def test_an_unresolvable_conflict_ends_at_the_round_bound():
    """Each net has a path alone and there is room for only one: the router
    gives up after its rounds, not when ``max_nodes`` runs out."""
    for net in "AB":
        assert route_row(one_gap(net))["wires"]
    with pytest.raises(RowError) as exc:
        route_row(one_gap("A", "B"), max_nodes=10**12)
    assert exc.value.code == "unroutable"
    message = str(exc.value)
    assert "Net 'A'" in message and "net 'B'" in message
    assert MAX_ROUNDS == 50 and "after 50 rounds" in message


def test_max_nodes_bounds_the_expansions_of_every_round():
    """A budget that covers each net alone runs out while they negotiate."""
    alone = sum(least_max_nodes(one_gap(net)) for net in "AB")
    with pytest.raises(RowError) as exc:
        route_row(one_gap("A", "B"), max_nodes=2 * alone)
    assert exc.value.code == "search_limit"
    assert "raise max_nodes" in str(exc.value)


def least_max_nodes(doc):
    """The smallest ``max_nodes`` under which ``doc`` routes."""
    low, high = 0, 100_000
    while low < high:
        middle = (low + high) // 2
        try:
            route_row(doc, max_nodes=middle)
        except RowError as error:
            assert error.code == "search_limit"
            low = middle + 1
        else:
            high = middle
    return low


def test_the_route_does_not_depend_on_hash_order():
    """The row that negotiates longest routes the same under two hash seeds."""
    row, plan = tg_mux("gf180mcu")
    script = (
        "import json, sys\n"
        "from klayout_tools.cmos_row_router import route_row\n"
        "doc = json.load(sys.stdin)\n"
        "print(json.dumps(route_row(doc, variant='gf180mcuD')))\n"
    )
    routes = {
        subprocess.run(
            [sys.executable, "-c", script],
            input=json.dumps(build(row, plan)),
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2")
    }
    assert len(routes) == 1
