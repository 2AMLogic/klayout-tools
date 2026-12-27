"""Check the rules-derived M1/M2 row grid against literal PDK rule values.

Expected values come from the cited rule sources (see
``_cmos_row_grid_support``), never from the curated DRC engine.
"""

import json

import pytest

from _cmos_row_grid_support import (
    BOUNDS,
    CENTRE,
    FAMILIES,
    build,
    dbu,
    edge_set,
    points,
    strip_access,
    via_points,
)
from klayout_tools.cmos_row import RowError
from klayout_tools.cmos_row_grid import SCHEMA_VERSION


@pytest.mark.parametrize("pdk", FAMILIES)
def test_tracks_follow_the_rules_and_repeat(pdk):
    fam = FAMILIES[pdk]
    m1, m2, via = fam["layers"]
    grid = build(pdk)
    assert grid["schema_version"] == SCHEMA_VERSION == "klt.cmos_row.grid/1"
    assert (grid["pdk"], grid["variant"], grid["dbu_um"], grid["net"]) == (
        pdk,
        fam["variant"],
        0.001,
        None,
    )
    assert grid["layers"] == dict(zip(("m1", "m2", "via"), fam["layers"], strict=True))
    assert grid["bounds_dbu"] == BOUNDS
    widths = dict(zip(fam["layers"][:2], map(dbu, fam["width"]), strict=True))
    pads = dict(
        zip(
            fam["layers"][:2],
            (dbu(fam["via"] + 2 * e) for e in fam["enclosure"]),
            strict=True,
        )
    )
    assert grid["wire_width_dbu"] == widths
    assert grid["pad_dbu"] == pads
    pitch = max(p + dbu(s) for p, s in zip(pads.values(), fam["space"], strict=True))
    assert grid["pitch_dbu"] == pitch == fam["pitch"]
    xs, ys = grid["xs"], grid["ys"]
    assert xs[len(xs) // 2] == CENTRE[0] and ys[len(ys) // 2] == CENTRE[1]
    for axis in (xs, ys):
        assert all(b - a == pitch for a, b in zip(axis, axis[1:], strict=False))
    halves = [(dbu(w) // 2, dbu(w) - dbu(w) // 2) for w in fam["width"]]
    assert xs[0] >= max(lo for lo, _ in halves)
    assert xs[-1] <= BOUNDS[2] - max(hi for _, hi in halves)
    assert ys[0] >= max(lo for lo, _ in halves)
    assert ys[-1] <= BOUNDS[3] - max(hi for _, hi in halves)
    # every crossing of a track and a column is a node on both metals
    ids = points(grid)
    assert len(grid["nodes"]) == 2 * len(xs) * len(ys)
    assert set(ids) == {(layer, x, y) for layer in (m1, m2) for x in xs for y in ys}
    # wire edges join adjacent nodes on one layer, along one axis
    expected = set()
    for layer in (m1, m2):
        for y in ys:
            expected |= {
                frozenset((ids[(layer, a, y)], ids[(layer, b, y)]))
                for a, b in zip(xs, xs[1:], strict=False)
            }
        for x in xs:
            expected |= {
                frozenset((ids[(layer, x, a)], ids[(layer, x, b)]))
                for a, b in zip(ys, ys[1:], strict=False)
            }
    assert edge_set(grid) == expected
    assert len(grid["wire_edges"]) == len(expected)
    # a via edge links the two metals at every crossing
    by_id = {n["id"]: n for n in grid["nodes"]}
    assert via_points(grid) == {(x, y) for x in xs for y in ys}
    for edge in grid["via_edges"]:
        lower, upper = by_id[edge["lower"]], by_id[edge["upper"]]
        assert (lower["layer"], upper["layer"]) == (m1, m2)
        assert (lower["x_dbu"], lower["y_dbu"]) == (upper["x_dbu"], upper["y_dbu"])
    assert grid["access"] == []
    assert json.dumps(grid) == json.dumps(build(pdk))
    # obstacle order is irrelevant; access order only orders the access list
    obstacles = [
        {"layer": m1, "box_dbu": [0, 0, 400, 400], "net": "A"},
        {"layer": via, "box_dbu": [4000, 2000, 4150, 2150], "net": None},
    ]
    access = [
        {"net": "A", "layer": m1, "box_dbu": [1000, 1000, 1400, 1300]},
        {"net": "B", "layer": m2, "box_dbu": [3000, 500, 3300, 800]},
    ]
    once = build(pdk, obstacles=obstacles, access=access, net="A")
    twice = build(pdk, obstacles=obstacles[::-1], access=access[::-1], net="A")
    assert strip_access(once) == strip_access(twice)
    assert once["access"] == twice["access"][::-1]
    assert [a["net"] for a in once["access"]] == ["A", "B"]


@pytest.mark.parametrize("pdk", FAMILIES)
def test_adjacent_tracks_clear_wires_pads_and_vias(pdk):
    fam = FAMILIES[pdk]
    grid = build(pdk)
    pitch = grid["pitch_dbu"]
    for i, layer in enumerate(fam["layers"][:2]):
        assert pitch - dbu(fam["width"][i]) >= dbu(fam["space"][i])  # wire to wire
        assert pitch - grid["pad_dbu"][layer] >= dbu(fam["space"][i])  # pad to pad
    assert pitch - dbu(fam["via"]) >= dbu(fam["via_space"])
    assert pitch == grid["pad_dbu"][fam["layers"][1]] + dbu(fam["space"][1])
    # a foreign wire one track over: the pad decides the via, the wire the node
    m1 = fam["layers"][0]
    width, space, pad = dbu(fam["width"][0]), dbu(fam["space"][0]), grid["pad_dbu"][m1]
    cx, cy = CENTRE

    def foreign(distance):
        low = cy + distance - width // 2
        return {
            "layer": m1,
            "box_dbu": [cx - 100, low, cx + 100, low + width],
            "net": "B",
        }

    wire_limit = width + space
    pad_limit = pad // 2 + space + width // 2
    assert wire_limit < pad_limit < pitch
    assert (m1, cx, cy) in points(build(pdk, obstacles=[foreign(wire_limit)]))
    assert (m1, cx, cy) not in points(build(pdk, obstacles=[foreign(wire_limit - 1)]))
    assert (cx, cy) in via_points(build(pdk, obstacles=[foreign(pad_limit)]))
    partial = build(pdk, obstacles=[foreign(pad_limit - 1)])
    assert (m1, cx, cy) in points(partial)
    assert (cx, cy) not in via_points(partial)
    assert (cx, cy) in via_points(build(pdk, obstacles=[foreign(pitch)]))


@pytest.mark.parametrize(
    "pdk,metal,cases",
    [
        ("sky130", 0, [(2999, 140), (3000, 140), (3001, 280)]),  # m1.2, then m1.3ab
        ("gf180mcu", 0, [(9999, 230), (10000, 230), (10001, 300)]),  # M1.2a, M1.2b
        ("gf180mcu", 1, [(9999, 280), (10000, 280), (10001, 300)]),  # M2.2a, M2.2b
    ],
)
def test_obstacle_clearance_follows_the_wide_metal_threshold(pdk, metal, cases):
    fam = FAMILIES[pdk]
    layer = fam["layers"][metal]
    cx, cy = 20000, 10000
    bounds = [0, 0, 40000, 20000]
    pad = build(pdk)["pad_dbu"][layer]

    def obstacle(low, extent):
        return {"layer": layer, "net": "B", "box_dbu": [low, 0, low + extent, 20000]}

    for extent, gap in cases:
        right = cx - dbu(fam["width"][metal]) // 2 + dbu(fam["width"][metal])
        far = build(pdk, bounds_dbu=bounds, obstacles=[obstacle(right + gap, extent)])
        near = build(
            pdk, bounds_dbu=bounds, obstacles=[obstacle(right + gap - 1, extent)]
        )
        assert (layer, cx, cy) in points(far), (extent, gap)
        assert (layer, cx, cy) not in points(near), (extent, gap)
        # the landing pad stands off by the same rule
        pad_right = cx - pad // 2 + pad
        pad_far = build(
            pdk, bounds_dbu=bounds, obstacles=[obstacle(pad_right + gap, extent)]
        )
        pad_near = build(
            pdk, bounds_dbu=bounds, obstacles=[obstacle(pad_right + gap - 1, extent)]
        )
        assert (cx, cy) in via_points(pad_far), (extent, gap)
        assert (cx, cy) not in via_points(pad_near), (extent, gap)
        assert (layer, cx, cy) in points(pad_near), (extent, gap)  # the wire still fits


@pytest.mark.parametrize(
    "pdk,widths",
    [
        ("sky130", [(3000, 140), (3010, 280)]),  # a met1 wire over 3 um is huge_m1
        ("gf180mcu", [(10000, 230), (10010, 300)]),  # Metal1 over 10 um is wide
    ],
)
def test_a_wide_grid_wire_keeps_the_wide_metal_space(pdk, widths):
    fam = FAMILIES[pdk]
    m1 = fam["layers"][0]
    cx, cy = 10000, 10000
    for width, gap in widths:
        right = cx - width // 2 + width  # the node square's far edge
        small = [right + gap, cy - 50, right + gap + 100, cy + 50]
        near = [right + gap - 1, cy - 50, right + gap - 1 + 100, cy + 50]
        options = dict(
            bounds_dbu=[0, 0, 20000, 20000], wire_width_dbu={m1: width}, net="B"
        )

        def grid_at(box, options=options):
            return build(
                pdk, obstacles=[{"layer": m1, "box_dbu": box, "net": "A"}], **options
            )

        assert (m1, cx, cy) in points(grid_at(small)), (width, gap)
        assert (m1, cx, cy) not in points(grid_at(near)), (width, gap)


@pytest.mark.parametrize("pdk", FAMILIES)
def test_layers_cross_without_connecting(pdk):
    fam = FAMILIES[pdk]
    m1, m2, _ = fam["layers"]
    grid = build(pdk)
    by_id = {n["id"]: n for n in grid["nodes"]}
    assert all(
        by_id[e["a"]]["layer"] == by_id[e["b"]]["layer"] for e in grid["wire_edges"]
    )
    cx, cy = CENTRE
    over = [cx - 300, cy - 300, cx + 300, cy + 300]
    # an M2 conductor over the crossing removes the M2 node and the via, not the M1 wire
    crossed = build(pdk, obstacles=[{"layer": m2, "box_dbu": over, "net": "B"}])
    ids = points(crossed)
    assert (m2, cx, cy) not in ids
    assert (m1, cx, cy) in ids
    assert (cx, cy) not in via_points(crossed)
    left, right = (
        [x for x in grid["xs"] if x < cx][-1],
        [x for x in grid["xs"] if x > cx][0],
    )
    assert {
        frozenset((ids[(m1, x, cy)], ids[(m1, cx, cy)])) for x in (left, right)
    } <= edge_set(crossed)
    # the mirror case: the M1 wire goes, the M2 vertical wire and node stay
    mirrored = build(pdk, obstacles=[{"layer": m1, "box_dbu": over, "net": "B"}])
    ids = points(mirrored)
    assert (m1, cx, cy) not in ids
    assert (m2, cx, cy) in ids
    assert (cx, cy) not in via_points(mirrored)
    below, above = (
        [y for y in grid["ys"] if y < cy][-1],
        [y for y in grid["ys"] if y > cy][0],
    )
    assert {
        frozenset((ids[(m2, cx, y)], ids[(m2, cx, cy)])) for y in (below, above)
    } <= edge_set(mirrored)


def test_an_obstacle_between_two_nodes_blocks_only_the_edge():
    # sky130's pad-driven pitch is the one that leaves room for a conductor
    # between two node squares; gf180mcu's leaves none on either metal.
    assert FAMILIES["gf180mcu"]["pitch"] - 230 - 2 * 230 < 0
    assert FAMILIES["gf180mcu"]["pitch"] - 280 - 2 * 280 < 0
    pdk = "sky130"
    fam = FAMILIES[pdk]
    m1 = fam["layers"][0]
    cx, cy = CENTRE
    pitch, space = fam["pitch"], dbu(fam["space"][0])
    thin = (
        pitch - dbu(fam["width"][0]) - 2 * space
    )  # clears both squares by exactly the space
    assert thin == 40
    right = cx + pitch
    between = [
        cx + pitch // 2 - thin // 2,
        cy - 50,
        cx + pitch // 2 - thin // 2 + thin,
        cy + 50,
    ]
    grid = build(pdk, obstacles=[{"layer": m1, "box_dbu": between, "net": "B"}])
    ids = points(grid)
    assert (m1, cx, cy) in ids and (m1, right, cy) in ids
    assert frozenset((ids[(m1, cx, cy)], ids[(m1, right, cy)])) not in edge_set(grid)
    up = cy + pitch
    between = [
        cx - 50,
        cy + pitch // 2 - thin // 2,
        cx + 50,
        cy + pitch // 2 - thin // 2 + thin,
    ]
    grid = build(pdk, obstacles=[{"layer": m1, "box_dbu": between, "net": "B"}])
    ids = points(grid)
    assert (m1, cx, cy) in ids and (m1, cx, up) in ids
    assert frozenset((ids[(m1, cx, cy)], ids[(m1, cx, up)])) not in edge_set(grid)


@pytest.mark.parametrize("pdk", FAMILIES)
def test_blocked_via_sites(pdk):
    fam = FAMILIES[pdk]
    m1, m2, via = fam["layers"]
    cx, cy = CENTRE
    cut, space = dbu(fam["via"]), dbu(fam["via_space"])

    def other_via(offset):
        low = cx + cut // 2 + space + offset
        return {
            "layer": via,
            "net": "B",
            "box_dbu": [low, cy - 300, low + cut, cy + 300],
        }

    assert (cx, cy) in via_points(build(pdk, obstacles=[other_via(0)]))
    blocked = build(pdk, obstacles=[other_via(-1)])
    assert (cx, cy) not in via_points(blocked)
    ids = points(blocked)
    assert (m1, cx, cy) in ids and (m2, cx, cy) in ids  # the cut blocks the via only
    # a landing pad that cannot clear an unowned M2 conductor blocks the via too
    pad = build(pdk)["pad_dbu"][m2]
    space = dbu(fam["space"][1])
    pad_right = cx - pad // 2 + pad
    under = {
        "layer": m2,
        "net": None,
        "box_dbu": [pad_right + space - 1, cy - 100, pad_right + space + 99, cy + 100],
    }
    partial = build(pdk, obstacles=[under])
    assert (cx, cy) not in via_points(partial)
    ids = points(partial)
    assert (m1, cx, cy) in ids and (m2, cx, cy) in ids
    under["box_dbu"] = [pad_right + space, cy - 100, pad_right + space + 100, cy + 100]
    assert (cx, cy) in via_points(build(pdk, obstacles=[under]))


@pytest.mark.parametrize("pdk", FAMILIES)
def test_obstacle_ownership(pdk):
    fam = FAMILIES[pdk]
    m1 = fam["layers"][0]
    cx, cy = CENTRE
    on_node = [cx - 200, cy - 200, cx + 200, cy + 200]

    def reached(net, obstacles):
        return (m1, cx, cy) in points(build(pdk, net=net, obstacles=obstacles))

    assert not reached(None, [{"layer": m1, "box_dbu": on_node, "net": "A"}])
    assert not reached("B", [{"layer": m1, "box_dbu": on_node, "net": "A"}])
    assert not reached("A", [{"layer": m1, "box_dbu": on_node, "net": None}])
    assert not reached(None, [{"layer": m1, "box_dbu": on_node, "net": None}])
    assert reached("A", [{"layer": m1, "box_dbu": on_node, "net": "A"}])
    # same-net geometry relaxes nothing else
    assert not reached(
        "A",
        [
            {"layer": m1, "box_dbu": on_node, "net": "A"},
            {"layer": m1, "box_dbu": on_node, "net": None},
        ],
    )
    same = build(
        pdk, net="A", obstacles=[{"layer": m1, "box_dbu": on_node, "net": "A"}]
    )
    assert same["net"] == "A"
    assert points(same) == points(build(pdk))


@pytest.mark.parametrize("pdk", FAMILIES)
def test_access_terminals(pdk):
    fam = FAMILIES[pdk]
    m1, m2, _ = fam["layers"]
    cx, cy = CENTRE
    pitch = fam["pitch"]
    access = [
        {
            "net": "A",
            "layer": m1,
            "box_dbu": [cx - 500, cy - 300, cx + 500, cy + 300],
            "device_id": "MN",
            "terminal": "D",
        },
        {
            "net": "B",
            "layer": m2,
            "box_dbu": [cx - 200, cy - 200, cx + 200, cy + 200],
            "role": "vdd",
        },
    ]
    grid = build(pdk, access=access, net="A")
    ids = points(grid)
    inside_x = [
        cx + k * pitch for k in range(-2, 3) if cx - 500 < cx + k * pitch < cx + 500
    ]
    inside_y = [
        cy + k * pitch for k in range(-2, 3) if cy - 300 < cy + k * pitch < cy + 300
    ]
    assert inside_x and inside_y == [cy]
    assert grid["access"][0] == {
        "net": "A",
        "layer": m1,
        "nodes": sorted(ids[(m1, x, y)] for x in inside_x for y in inside_y),
    }
    assert grid["access"][1] == {"net": "B", "layer": m2, "nodes": []}
    grid = build(pdk, access=access, net="B")
    assert grid["access"][0]["nodes"] == []
    assert grid["access"][1]["nodes"] == [points(grid)[(m2, cx, cy)]]
    # a narrow off-grid box gets tracks at its centre, still a pitch apart
    narrow = {"net": "C", "layer": m1, "box_dbu": [3300, 700, 3470, 870]}
    grid = build(pdk, access=[narrow], net="C")
    assert 3385 in grid["xs"] and 785 in grid["ys"]
    assert grid["access"][0]["nodes"] == [points(grid)[(m1, 3385, 785)]]
    for axis in (grid["xs"], grid["ys"]):
        assert all(b - a >= pitch for a, b in zip(axis, axis[1:], strict=False))
    # a foreign conductor over the box leaves the terminal unreachable
    over = {"layer": m1, "box_dbu": [3200, 600, 3600, 1000], "net": "D"}
    blocked = build(pdk, access=[narrow], obstacles=[over], net="C")
    assert blocked["access"][0]["nodes"] == []
    same = build(pdk, access=[narrow], obstacles=[dict(over, net="C")], net="C")
    assert same["access"][0]["nodes"] == [points(same)[(m1, 3385, 785)]]


@pytest.mark.parametrize("pdk", FAMILIES)
def test_another_nets_terminal_blocks_like_an_obstacle(pdk):
    fam = FAMILIES[pdk]
    m1, m2, _ = fam["layers"]
    cx, cy = CENTRE
    box = [cx - 200, cy - 200, cx + 200, cy + 200]
    terminal = {"net": "A", "layer": m1, "box_dbu": box}
    for net in ("Z", None):
        grid = build(pdk, net=net, access=[terminal])
        as_obstacle = build(pdk, net=net, obstacles=[terminal])
        for key in ("nodes", "wire_edges", "via_edges"):
            assert grid[key] == as_obstacle[key], (net, key)
        assert (m1, cx, cy) not in points(grid)
        assert (m2, cx, cy) in points(grid)  # only the terminal's own layer
        assert (cx, cy) not in via_points(grid)
        assert grid["access"][0]["nodes"] == []
    own = build(pdk, net="A", access=[terminal])
    assert points(own) == points(build(pdk))
    assert points(own)[(m1, cx, cy)] in own["access"][0]["nodes"]


def _geometry_rejections(pdk):
    fam = FAMILIES[pdk]
    m1, _, via = fam["layers"]
    access = {"net": "A", "layer": m1, "box_dbu": [0, 0, 100, 100]}
    obstacle = {"layer": m1, "box_dbu": [0, 0, 100, 100], "net": None}
    return [
        (dict(bounds_dbu=[0, 0, 3300]), "invalid_geometry"),
        (dict(bounds_dbu=[0, 0, 0, 3300]), "invalid_geometry"),
        (dict(bounds_dbu=[0, 0, 5000.0, 3300]), "invalid_geometry"),
        (dict(bounds_dbu=[0, 0, True, 3300]), "invalid_geometry"),
        (dict(bounds_dbu=[0, 0, 100, 100]), "no_room"),
        (dict(access=[dict(access, net="")]), "invalid_net"),
        (dict(access=[dict(access, layer=fam["other"])]), "unsupported_layer"),
        (dict(access=[dict(access, layer=via)]), "unsupported_layer"),
        (dict(access=[dict(access, box_dbu=[0, 0, 100])]), "invalid_geometry"),
        (dict(access=[dict(access, box_dbu=[0, 0, 100, 0])]), "invalid_geometry"),
        (dict(access=[dict(access, box_dbu=[4000, 0, 6000, 100])]), "invalid_geometry"),
        (dict(access=["x"]), "invalid_geometry"),
        (dict(obstacles=[dict(obstacle, layer=fam["other"])]), "unsupported_layer"),
        (
            dict(obstacles=[dict(obstacle, box_dbu=[0, 100, 100, 0])]),
            "invalid_geometry",
        ),
        (
            dict(obstacles=[dict(obstacle, box_dbu=[0, 0, 100, 3400])]),
            "invalid_geometry",
        ),
        (dict(obstacles=[dict(obstacle, net="")]), "invalid_net"),
        (dict(obstacles=["x"]), "invalid_geometry"),
    ]


@pytest.mark.parametrize("pdk", FAMILIES)
def test_geometry_input_raises_a_named_error(pdk):
    for overrides, code in _geometry_rejections(pdk):
        with pytest.raises(RowError) as exc:
            build(pdk, **overrides)
        assert exc.value.code == code, overrides


@pytest.mark.parametrize("pdk", FAMILIES)
def test_access_centres_snap_inside_the_terminal_or_remain_unreachable(pdk):
    metal = FAMILIES[pdk]["layers"][0]
    access = [
        {"net": "Z", "layer": metal, "box_dbu": box}
        for box in (
            [1000, 1000, 1105, 1205],
            [1100, 1100, 1220, 1320],
            [1701, 1101, 1704, 1104],
        )
    ]
    grid = build(pdk, net="Z", access=access)
    # Midpoints at 1052.5 and 1102.5 DBU tie between two legal centres.
    assert grid["access"][0]["nodes"] == [points(grid)[(metal, 1050, 1100)]]
    assert grid["access"][1]["nodes"] == []  # closer than one pitch
    assert grid["access"][2]["nodes"] == []  # no interior on-grid centre
