"""Shared fixtures for the CMOS row grid and rule tests.

The literals are transcribed from the rule sources the grid cites (sky130
``sky130A_mr.drc`` / ``sky130.lydrc``, gf180mcu DRM tables and
``rule_decks``), never from the curated DRC engine.
"""

from klayout_tools.cmos_row_grid import build_row_grid

#: Literal values in micrometres at each PDK's 1 nm scale.
SKY130 = dict(
    variant="sky130A",
    layers=("met1.drawing", "met2.drawing", "via.drawing"),
    width=(0.14, 0.14),  # m1.1, m2.1
    space=(0.14, 0.14),  # m1.2, m2.2
    wide=(0.28, 0.28),  # m1.3ab, m2.3ab
    threshold=3.0,  # huge_m1 = m1.sized(-1.5).sized(1.5)
    enclosure=(0.085, 0.085),  # max(via.4a 0.055, via.5a), max(m2.4 0.055, m2.5)
    via=0.15,  # via.1a, a fixed size
    via_space=0.17,  # via.2
    pitch=460,
    area=(0.083, 0.0676),  # m1.6, m2.6 (square micrometres)
    area_ids=("m1.6", "m2.6"),
    literal_rules={"m1.3ab", "m2.3ab"},
    enclosure_refs=("via.4a", "via.5a", "m2.4", "m2.5"),
    ids=dict(
        width="m1.1", space="m1.2", wide="m1.3ab", via="via.1a", via_space="via.2"
    ),
    other="li1.drawing",
)
GF180MCU = dict(
    variant="gf180mcuD",
    layers=("Metal1", "Metal2", "Via1"),
    width=(0.23, 0.28),  # M1.1, M2.1
    space=(0.23, 0.28),  # M1.2a, M2.2a
    wide=(0.30, 0.30),  # M1.2b, M2.2b
    threshold=10.0,  # length and width over 10 um
    enclosure=(
        0.06,
        0.06,
    ),  # max(V1.3a 0.0, V1.3c, V1.3d), max(V1.4a 0.01, V1.4b, V1.4c)
    via=0.26,  # V1.1, a fixed size
    via_space=0.26,  # V1.2a
    pitch=660,
    area=(0.1444, 0.1444),  # M1.3, M2.3 (square micrometres), metal.rb
    area_ids=("M1.3", "M2.3"),
    literal_rules={"M1.2b", "M2.2b", "V1.3c", "V1.4b", "M1.3", "M2.3"},
    enclosure_refs=("V1.3a", "V1.3c", "V1.3d", "V1.4a", "V1.4b", "V1.4c"),
    ids=dict(width="M1.1", space="M1.2a", wide="M1.2b", via="V1.1", via_space="V1.2a"),
    other="Poly2",
)
FAMILIES = {"sky130": SKY130, "gf180mcu": GF180MCU}
BOUNDS = [0, 0, 5000, 3300]
CENTRE = (2500, 1650)  # the uniform grid is centred on the bounds
DECK_LAYERS = {
    "met1": (68, 20),
    "met2": (69, 20),
    "via": (68, 44),
    "metal1": (34, 0),
    "metal2": (36, 0),
    "via1": (35, 0),
}


def dbu(um):
    return round(um * 1000)


def build(pdk, **overrides):
    options = dict(variant=FAMILIES[pdk]["variant"], dbu_um=0.001, bounds_dbu=BOUNDS)
    return build_row_grid(pdk=pdk, **(options | overrides))


def points(grid):
    return {(n["layer"], n["x_dbu"], n["y_dbu"]): n["id"] for n in grid["nodes"]}


def via_points(grid):
    by_id = {n["id"]: n for n in grid["nodes"]}
    return {
        (by_id[e["lower"]]["x_dbu"], by_id[e["lower"]]["y_dbu"])
        for e in grid["via_edges"]
    }


def edge_set(grid):
    return {frozenset((e["a"], e["b"])) for e in grid["wire_edges"]}


def ref(grid, rule_id):
    return next(r for r in grid["rules"] if r["id"] == rule_id)


def strip_access(grid):
    return {k: v for k, v in grid.items() if k != "access"}
