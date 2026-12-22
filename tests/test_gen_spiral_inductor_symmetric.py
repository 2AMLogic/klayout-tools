"""``klt gen spiral_inductor`` with ``topology: "symmetric_ct"`` (issue
#10069): the symmetric centre-tapped winding on sky130A, gf180mcuD,
ihp-sg13g2 and ihp-sg13cmos5l.

Two mirror-image half-windings on the winding metal are joined at the centre
through an underpass bridge; the outer ends leave on the underpass metal as
``PLUS``/``MINUS`` and the centre tap on the winding metal as ``CT``. These
tests hold the drawn GDS to the report: equal terminal-to-tap paths on the
snapped grid, one electrically continuous winding through the tap, no
inter-turn or crossover shortcut, and -- on sg13g2 -- an ``inductor3`` that
``klt extract`` recognises from the deck's own ``LA``/``LB``/``LC`` rule.
"""

from __future__ import annotations

import math

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.gen import _pcell_library, list_generators
from klayout_tools.gen_spiral_inductor import (
    SHAPES,
    _closest_approach,
    min_facing_gap,
    spiral_inductor_layout,
    via_array_extent,
)
from klayout_tools.gen_spiral_inductor_mom import _legs
from klayout_tools.gen_spiral_inductor_rules import check_request
from klayout_tools.gen_spiral_inductor_spec import spiral_inductor_layer_params
from test_gen_spiral_inductor import (
    _FAMILIES,
    _assert_conditional_side_overlap,
    _covers,
    _gen,
    _layout,
    _region,
)
from test_gen_spiral_inductor import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: Both request spellings; ``symmetric_ct`` is what the report echoes.
_TOPOLOGIES = ("symmetric_ct", "differential")

_CASES = [(variant, shape) for variant, *_ in _FAMILIES for shape in SHAPES]


def _family(variant):
    return next(f for f in _FAMILIES if f[0] == variant)


def _symmetric(tmp_path, root, variant="sky130A", name="symmetric", **params):
    """A symmetric winding; two quarter-turn-counted half-windings unless given."""
    return _gen(
        tmp_path,
        root,
        variant,
        name=name,
        topology="symmetric_ct",
        **{"turns": 1.5, **params},
    )


def _mirror(region, centre_x_um, dbu):
    """``region`` mirrored about the vertical line ``x = centre_x_um``."""
    return region.transformed(
        kdb.Trans(kdb.Trans.M90, kdb.Vector(round(2 * centre_x_um / dbu), 0))
    )


def _components(layout, metals, via):
    """Group the polygons on ``metals`` into the components the via cuts on
    ``via`` join: two polygons share one when a cut overlaps them both."""
    shapes = [polygon for metal in metals for polygon in _region(layout, metal).each()]
    cuts = _region(layout, via)
    touched = [cuts.interacting(kdb.Region(polygon)) for polygon in shapes]
    parent = list(range(len(shapes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(shapes)):
        for j in range(i + 1, len(shapes)):
            if not (touched[i] & touched[j]).is_empty():
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for index in range(len(shapes)):
        groups.setdefault(find(index), []).append(index)
    return list(groups.values())


def _spacing(outline, other):
    """Distance (um) between two outlines drawn in micrometres."""
    edges_a = list(zip(outline, outline[1:] + outline[:1], strict=True))
    edges_b = list(zip(other, other[1:] + other[:1], strict=True))
    return min(math.dist(*_closest_approach(*a, *b)) for a in edges_a for b in edges_b)


# --------------------------------------------------------------------------- #
# Topology request and ports
# --------------------------------------------------------------------------- #


def test_list_generators_reports_the_topology_param():
    generator = next(
        g for g in list_generators()["generators"] if g["name"] == "spiral_inductor"
    )
    topology = next(p for p in generator["params"] if p["name"] == "topology")
    assert topology["type"] == "string" and topology["default"] == "single"


@pytest.mark.parametrize("topology", _TOPOLOGIES)
def test_both_spellings_draw_the_same_symmetric_winding(tmp_path, pdk_root, topology):
    first, gds_a = _gen(tmp_path, pdk_root, name="a", topology=topology, turns=1.5)
    second, gds_b = _symmetric(tmp_path, pdk_root, name="b")
    assert first["inductor"]["topology"] == "symmetric_ct"
    del first["gds_path"], second["gds_path"]
    assert first == second
    assert kdb.LayoutDiff().compare(
        _layout(gds_a).top_cell(), _layout(gds_b).top_cell()
    )


@pytest.mark.parametrize("topology", _TOPOLOGIES)
def test_registered_pcell_draws_both_topology_spellings(topology):
    params = {
        "topology": "symmetric_ct",
        "shape": "square",
        "outer_diameter_um": 100.0,
        "width_um": 5.0,
        "spacing_um": 5.0,
        "turns": 1.5,
        "recognition_marker": False,
    }
    hidden = spiral_inductor_layer_params({"variant": "sky130A"}, params)
    lib = _pcell_library()
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(
        "spiral_inductor", lib.name(), {**params, **hidden, "topology": topology}
    )
    for layer in ("winding_layer", "underpass_layer"):
        assert cell.shapes(layout.layer(hidden[layer])).size() == 3
    assert cell.shapes(layout.layer(hidden["via_layer"])).size() > 0


def test_single_ended_stays_the_default_topology(tmp_path, pdk_root):
    report, _ = _gen(tmp_path, pdk_root)
    assert report["inductor"]["topology"] == "single"
    assert [p["name"] for p in report["ports"]] == ["PLUS", "MINUS"]


@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_ports_are_three_terminals_on_their_own_metals(
    tmp_path, pdk_root, shape
):
    report, gds = _symmetric(
        tmp_path, pdk_root, shape=shape, winding_metal=5, underpass_metal=4
    )
    plus, minus, ct = report["ports"]
    assert [p["name"] for p in report["ports"]] == ["PLUS", "MINUS", "CT"]
    assert (plus["layer"]["layer"], plus["layer"]["datatype"]) == (70, 20)
    assert (minus["layer"]["layer"], minus["layer"]["datatype"]) == (70, 20)
    assert (ct["layer"]["layer"], ct["layer"]["datatype"]) == (71, 20)
    assert plus["y_um"] == minus["y_um"] == ct["y_um"] == 0.0
    assert plus["x_um"] == 2.5 and minus["x_um"] == 97.5 and ct["x_um"] == 50.0
    assert plus["x_um"] + minus["x_um"] == report["bbox_um"]["x1"]
    assert {p["width_um"] for p in report["ports"]} == {5.0}
    assert {p["direction_deg"] for p in report["ports"]} == {270}
    layout = _layout(gds)
    for port in report["ports"]:
        layer = (port["layer"]["layer"], port["layer"]["datatype"])
        assert _covers(_region(layout, layer), port["x_um"], 0.0)
    assert report["bbox_um"] == {"x0": 0.0, "y0": 0.0, "x1": 100.0, "y1": 100.0}


# --------------------------------------------------------------------------- #
# Geometry: DRC, grid, symmetry, connectivity
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("variant", "shape"), _CASES)
def test_symmetric_winding_is_drc_clean_on_every_family(
    tmp_path, pdk_root, variant, shape
):
    report, gds = _symmetric(tmp_path, pdk_root, variant, shape=shape)
    assert_transcribed_rules_pass(run_drc(gds, _family(variant)[1]))
    assert report["device_count"] == 1
    assert [w for w in report["warnings"] if "klt mom" not in w] == []


@pytest.mark.parametrize(
    ("params"),
    [
        {"turns": 1.0},
        {"turns": 1.25},
        {"turns": 1.5},
        {"turns": 1.75},
        {"outer_diameter_um": 120.0, "turns": 2.0},
        {"outer_diameter_um": 120.0, "turns": 2.25},
        {"outer_diameter_um": 140.0, "turns": 2.75},
        {"outer_diameter_um": 150.0, "turns": 3.0},
        {"width_um": 3.04, "spacing_um": 2.0, "outer_diameter_um": 80.0},
        {"width_um": 10.0, "spacing_um": 5.0, "outer_diameter_um": 200.0, "turns": 2.5},
        {"winding_metal": 5, "underpass_metal": 4},
        {
            "winding_metal": 2,
            "underpass_metal": 1,
            "width_um": 0.62,
            "spacing_um": 0.46,
            "outer_diameter_um": 20.0,
        },
        {
            "winding_metal": 3,
            "underpass_metal": 2,
            "width_um": 0.92,
            "spacing_um": 0.3,
            "outer_diameter_um": 30.0,
            "turns": 2.0,
        },
    ],
)
@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_stays_drc_clean_across_params(tmp_path, pdk_root, params, shape):
    report, gds = _symmetric(tmp_path, pdk_root, shape=shape, **params)
    assert_transcribed_rules_pass(run_drc(gds, "sky130"))
    assert [w for w in report["warnings"] if "klt mom" not in w] == []


@pytest.mark.parametrize(("variant", "shape"), _CASES)
def test_symmetric_metals_are_mirror_image_polygons_on_grid(
    tmp_path, pdk_root, variant, shape
):
    _, _, top, below, via = _family(variant)
    _, gds = _symmetric(tmp_path, pdk_root, variant, shape=shape)
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    # Two half-windings and the tap lead; two outer leads and the bridge.
    assert winding.count() == 3 and underpass.count() == 3
    grid = 5 if variant in ("sky130A", "gf180mcuD") else 1
    for polygon in winding.each():
        for edge in polygon.each_edge():
            dx, dy = abs(edge.dx()), abs(edge.dy())
            assert edge.x1 % grid == 0 and edge.y1 % grid == 0
            assert dx == 0 or dy == 0 or dx == dy
    diagonals = [
        e
        for p in winding.each()
        for e in p.each_edge()
        if 0 < abs(e.dx()) == abs(e.dy())
    ]
    assert bool(diagonals) == (shape == "octagonal")
    for region in (winding, underpass, cuts):
        assert (region ^ _mirror(region, 50.0, layout.dbu)).is_empty()


@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_halves_are_one_continuous_winding_through_the_tap(
    tmp_path, pdk_root, shape
):
    _, gds = _symmetric(tmp_path, pdk_root, shape=shape)
    layout = _layout(gds)
    # Without the vias nothing on either metal touches: no inter-turn, inter-half
    # or crossover shortcut. Through them every polygon is one winding.
    assert len(_components(layout, ((72, 20),), (71, 44))) == 3
    assert len(_components(layout, ((71, 20),), (71, 44))) == 3
    components = _components(layout, ((72, 20), (71, 20)), (71, 44))
    assert len(components) == 1 and len(components[0]) == 6


@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_terminal_to_tap_paths_are_equal_on_the_snapped_grid(
    tmp_path, pdk_root, shape
):
    report, gds = _symmetric(tmp_path, pdk_root, shape=shape, turns=1.5)
    inductor = report["inductor"]
    segments, landings = inductor["segments"], inductor["landings"]
    assert segments["outer_lead_um"] == 10.0
    assert segments["bridge_um"] == 50.0 - landings["inner_plus"][0]
    assert segments["tap_lead_um"] == landings["ct"][1]
    half = sum(
        segments[key] for key in ("outer_lead_um", "half_winding_um", "bridge_um")
    )
    assert inductor["half_length_um"] == pytest.approx(half)
    assert inductor["centreline_length_um"] == pytest.approx(2 * half)
    assert inductor["paths"]["half"]["length_um"] == pytest.approx(half)
    assert inductor["paths"]["series"]["length_um"] == pytest.approx(2 * half)
    assert landings["inner_minus"][0] == 100.0 - landings["inner_plus"][0]
    assert landings["minus"][0] == 100.0 - landings["plus"][0]
    assert landings["ct"] == [50.0, landings["inner_plus"][1]]
    # Measured from the drawn GDS: each half decomposes into bar legs whose
    # lengths sum to the cap-to-cap centreline, a width more than the
    # landing-to-landing path; the two halves agree leg for leg, and the
    # reported areas are the polygons actually written.
    layout = _layout(gds)
    winding = _region(layout, (72, 20))

    def legs(polygon):
        points = [
            (p.x * layout.dbu, p.y * layout.dbu) for p in polygon.each_point_hull()
        ]
        return [leg[0] for leg in _legs(points)]

    # Left to right on the winding metal: the PLUS half, the tap lead, the MINUS half.
    halves = sorted(winding.each(), key=lambda p: p.bbox().left)
    plus, minus = halves[0], halves[-1]
    assert sorted(legs(plus)) == sorted(legs(minus))
    assert sum(legs(plus)) == pytest.approx(segments["half_winding_um"] + 5.0, abs=1e-6)
    mom_segments = {s["name"]: s for s in inductor["mom"]["segments"]}
    for name, length in (
        ("plus_half", sum(legs(plus))),
        ("minus_half", sum(legs(minus))),
        ("ct_lead", halves[1].bbox().height() * layout.dbu),
    ):
        assert "end cap to end cap" in mom_segments[name]["describes"]
        assert mom_segments[name]["length_um"] == pytest.approx(length, abs=1e-6)
    assert sum(p.area() * 1e-6 for p in winding.each()) == pytest.approx(
        inductor["winding_area_um2"], abs=1e-6
    )
    assert sum(
        p.area() * 1e-6 for p in _region(layout, (71, 20)).each()
    ) == pytest.approx(inductor["underpass_area_um2"], abs=1e-6)


@pytest.mark.parametrize(
    ("variant", "shape", "width"),
    [(variant, shape, 5.0) for variant, shape in _CASES]
    + [("gf180mcuD", shape, 1.9) for shape in SHAPES],
)
def test_symmetric_via_landings_are_multi_cut_and_enclosed_by_both_metals(
    tmp_path, pdk_root, variant, shape, width
):
    _, _, top, below, via = _family(variant)
    report, gds = _symmetric(tmp_path, pdk_root, variant, shape=shape, width_um=width)
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    rules, _, _ = check_request(
        variant,
        {
            "topology": "symmetric_ct",
            "width_um": width,
            "spacing_um": 5.0,
            "outer_diameter_um": 100.0,
            "winding_metal": 0,
            "underpass_metal": 0,
        },
    )
    n = report["inductor"]["via_cuts_per_side"]
    assert n >= 2 and cuts.count() == 5 * n * n
    assert (cuts - winding).is_empty() and (cuts - underpass).is_empty()
    grown = cuts.sized(round(rules.via_enclosure_um / layout.dbu))
    assert (grown - winding).is_empty() and (grown - underpass).is_empty()
    for polygon in cuts.each():
        box = polygon.bbox()
        assert box.width() == box.height() == round(rules.via_cut_um * 1000)
    if variant == "gf180mcuD":
        # The curated deck only checks V4.2a. Check the GDS against V4.2b too.
        expected_count, min_gap = (8, 0.36) if width == 5.0 else (3, 0.26)
        assert n == expected_count
        assert cuts.space_check(round(min_gap / layout.dbu)).is_empty()


#: gf180mcuD widths at the array-count boundaries the 0.04 um side overlap
#: sets (0.86: the first 2x2, 1.38: the first 3x3, 2.20: the first 4x4, spaced
#: by the large-array rule), the reported 1.4, 1.9 and 2.2, and the default,
#: each with the cuts a side it draws.
_GF180_LANDINGS = ((0.86, 2), (1.38, 3), (1.4, 3), (1.9, 3), (2.2, 4), (5.0, 8))


@pytest.mark.parametrize("turns", (1.25, 1.5))
@pytest.mark.parametrize(("width", "n"), _GF180_LANDINGS)
@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_gf180_landings_meet_the_conditional_overlap_rule(
    tmp_path, pdk_root, shape, width, n, turns
):
    # The leads stopped 0.015 um beyond their arrays' far ends beside a side
    # margin under 0.06 um, and a narrow trace gave the half-windings, the
    # bridge and the tap lead under 0.04 um on three sides of their end cuts.
    _, _, top, below, via = _family("gf180mcuD")
    report, gds = _symmetric(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, width_um=width, turns=turns
    )
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    assert report["inductor"]["via_cuts_per_side"] == n
    rules, _, _ = check_request(
        "gf180mcuD",
        {
            "topology": "symmetric_ct",
            "width_um": width,
            "spacing_um": 5.0,
            "outer_diameter_um": 100.0,
            "winding_metal": 0,
            "underpass_metal": 0,
        },
    )
    half = round(via_array_extent(n, rules) / layout.dbu) + 1
    landings = report["inductor"]["landings"]
    assert sorted(landings) == ["ct", "inner_minus", "inner_plus", "minus", "plus"]
    for name, (x, y) in landings.items():
        cx, cy = round(x / layout.dbu), round(y / layout.dbu)
        landing = cuts.interacting(
            kdb.Region(kdb.Box(cx - half, cy - half, cx + half, cy + half))
        )
        assert landing.count() == n * n, name
        assert (landing - winding).is_empty()
        assert (landing - underpass).is_empty()
        for metal, label in ((winding, "winding"), (underpass, "underpass")):
            _assert_conditional_side_overlap(landing, metal, f"{name} {label}")


@pytest.mark.parametrize(
    ("params"),
    [
        {"turns": 1.0},
        {"turns": 1.5},
        {"outer_diameter_um": 120.0, "turns": 2.25},
        {"width_um": 3.04, "spacing_um": 2.0, "outer_diameter_um": 80.0},
        {"width_um": 10.0, "spacing_um": 5.0, "outer_diameter_um": 200.0, "turns": 2.5},
    ],
)
@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_halves_never_sit_closer_than_spacing_to_themselves(params, shape):
    full = {
        "width_um": 5.0,
        "spacing_um": 5.0,
        "outer_diameter_um": 100.0,
        "turns": 1.5,
        **params,
        "shape": shape,
        "topology": "symmetric_ct",
    }
    rules, _, _ = check_request("sky130", full)
    layout = spiral_inductor_layout(full, rules)
    plus, minus, tap = layout["winding_shapes"]
    for half in (plus, minus):
        assert min_facing_gap(half) >= full["spacing_um"] - 1e-9
    # The tap lead keeps spacing_um from both halves across the channel, and
    # the bridge from both outer leads on the underpass metal.
    for other in (plus, minus):
        assert _spacing(tap, other) >= full["spacing_um"] - 1e-9
    for lead in layout["underpass_shapes"][:2]:
        assert (
            _spacing(lead, layout["underpass_shapes"][2]) >= full["spacing_um"] - 1e-9
        )
