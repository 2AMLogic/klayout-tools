"""``klt gen spiral_inductor`` (issue #10068): the single-ended square and
octagonal spiral-inductor generator.

PDK resolution runs against fabricated installs (``pdk_isolation``), so the
sheet-resistance estimate is exercised against tech LEFs this module writes
itself, in both the open_pdks and the IHP-Open-PDK install layouts.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError, generate, list_generators
from klayout_tools.gen_spiral_inductor import (
    SHAPES,
    TURNS_STEP,
    min_facing_gap,
    spiral_inductor_layout,
)
from klayout_tools.gen_spiral_inductor_model import (
    MOHAN_REFERENCE,
    WHEELER_COEFFICIENTS,
    lef_metal_names,
    modified_wheeler_nh,
    sheet_resistance_ohm_per_sq,
)
from klayout_tools.gen_spiral_inductor_rules import check_request

#: (variant, deck, top metal, metal below it, the via between them).
_FAMILIES = (
    ("sky130A", "sky130", (72, 20), (71, 20), (71, 44)),
    ("gf180mcuD", "gf180mcu", (81, 0), (46, 0), (41, 0)),
    ("ihp-sg13g2", "sg13g2", (134, 0), (126, 0), (133, 0)),
    ("ihp-sg13cmos5l", "sg13cmos5l", (126, 0), (50, 0), (125, 0)),
)
_CASES = [(variant, shape) for variant, *_ in _FAMILIES for shape in SHAPES]

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _write_tech_lef(root, relative, layers):
    """A tech LEF declaring each ``(name, RESISTANCE RPERSQ)`` routing layer."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(
            f"LAYER {name}\n   TYPE ROUTING ;\n   THICKNESS 1.0 ;\n"
            f"   RESISTANCE RPERSQ {rpsq} ;\nEND {name}\n"
            for name, rpsq in layers
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    for variant in ("sky130A", "gf180mcuD", "ihp-sg13g2", "ihp-sg13cmos5l"):
        make_install(root, variant, assets=("libs_ref",))
    return root


def _gen(tmp_path, root, variant="sky130A", name="spiral", **params):
    out = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "spiral_inductor",
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"output": str(out)},
        }
    )
    return report, str(out)


def _layout(gds):
    layout = kdb.Layout()
    layout.read(gds)
    return layout


def _region(layout, layer):
    region = kdb.Region()
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if (info.layer, info.datatype) == layer:
            region += kdb.Region(layout.top_cell().begin_shapes_rec(index))
    return region.merged()


def _texts(layout, layer):
    texts = kdb.Texts()
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if (info.layer, info.datatype) == layer:
            texts += kdb.Texts(layout.top_cell().begin_shapes_rec(index))
    return texts


def _covers(region, x_um, y_um):
    """Whether a box a database unit around ``(x_um, y_um)`` touches ``region``."""
    x, y = round(x_um * 1000), round(y_um * 1000)
    return not region.interacting(
        kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))
    ).is_empty()


#: GF180MCU DRM ``Vn.3d``/``Vn.4c`` (native ``rule_decks/via.rb``): a lower- or
#: upper-metal side overlapping a via cut by under 0.04 um needs 0.06 um on
#: both adjacent sides. The curated deck transcribes neither, so a landing is
#: measured against them here in database units.
_GF180_NARROW_SIDE_DB = 40
_GF180_ADJACENT_SIDE_DB = 60
_ADJACENT_SIDES = (
    ("left", "bottom"),
    ("bottom", "right"),
    ("right", "top"),
    ("top", "left"),
)


def _side_overlaps(cut, metal, probe_um=2.0):
    """Overlap (DBU) of ``metal`` beyond each side of the cut box ``cut``: the
    run of metal outward from that side across its whole length, which is the
    margin the native projection-metric check reads on a landing's
    axis-aligned edges and never more. A side with no metal edge within
    ``probe_um`` reports the probe."""
    probe = round(probe_um * 1000)
    x0, y0, x1, y1 = cut.left, cut.bottom, cut.right, cut.top
    strips = {
        "left": kdb.Box(x0 - probe, y0, x0, y1),
        "bottom": kdb.Box(x0, y0 - probe, x1, y0),
        "right": kdb.Box(x1, y0, x1 + probe, y1),
        "top": kdb.Box(x0, y1, x1, y1 + probe),
    }
    overlaps = {}
    for side, strip in strips.items():
        gap = (kdb.Region(strip) - metal).bbox()
        if gap.empty():
            overlaps[side] = probe
        elif side == "left":
            overlaps[side] = x0 - gap.right
        elif side == "right":
            overlaps[side] = gap.left - x1
        elif side == "bottom":
            overlaps[side] = y0 - gap.top
        else:
            overlaps[side] = gap.bottom - y1
    return overlaps


def _assert_conditional_side_overlap(cuts, metal, where):
    """``Vn.3d``/``Vn.4c`` on ``metal``: no cut in ``cuts`` has a side
    overlapping by under 0.04 um beside a side overlapping by under 0.06 um;
    equality at either boundary is legal."""
    for polygon in cuts.each():
        overlaps = _side_overlaps(polygon.bbox(), metal)
        for a, b in _ADJACENT_SIDES:
            for side, other in ((a, b), (b, a)):
                if overlaps[side] < _GF180_NARROW_SIDE_DB:
                    assert overlaps[other] >= _GF180_ADJACENT_SIDE_DB, (
                        f"{where}: {side} overlap {overlaps[side]} nm beside "
                        f"{other} overlap {overlaps[other]} nm at {polygon.bbox()}"
                    )


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #


def test_list_generators_reports_the_request_params():
    report = list_generators()
    generator = next(g for g in report["generators"] if g["name"] == "spiral_inductor")
    assert {p["name"]: p["type"] for p in generator["params"]} == {
        "topology": "string",
        "shape": "string",
        "outer_diameter_um": "double",
        "width_um": "double",
        "spacing_um": "double",
        "turns": "double",
        "winding_metal": "int",
        "underpass_metal": "int",
        "recognition_marker": "bool",
    }
    defaults = {p["name"]: p["default"] for p in generator["params"]}
    assert defaults["topology"] == "single"
    assert defaults["shape"] == "square" and defaults["turns"] == 3.0
    assert defaults["winding_metal"] == 0 and defaults["recognition_marker"] is False
    assert not {p["name"] for p in generator["params"]} & {
        "winding_layer",
        "via_layer",
        "grid_um",
    }


def test_cli_json_contract(tmp_path, pdk_root, capsys):
    exit_code = main(
        [
            "gen",
            "spiral_inductor",
            "--params",
            '{"shape": "octagonal", "turns": 2.75}',
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(pdk_root),
            "-o",
            str(tmp_path / "cli.gds"),
            "--format",
            "json",
        ]
    )
    assert exit_code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["generator"] == "spiral_inductor" and data["device_count"] == 1
    assert [p["name"] for p in data["ports"]] == ["PLUS", "MINUS"]
    assert data["inductor"]["shape"] == "octagonal"
    assert data["inductor"]["turns"] == 2.75
    assert data["bbox_um"] == {"x0": 0.0, "y0": 0.0, "x1": 100.0, "y1": 100.0}
    assert data["drc_hints"]["min_spacing_um"] == 5.0
    assert data["drc_hints"]["snapped_to_grid"] is False


def test_output_is_deterministic(tmp_path, pdk_root):
    first, gds_a = _gen(tmp_path, pdk_root, name="a", shape="octagonal")
    second, gds_b = _gen(tmp_path, pdk_root, name="b", shape="octagonal")
    del first["gds_path"], second["gds_path"]
    assert first == second
    diff = kdb.LayoutDiff()
    assert diff.compare(_layout(gds_a).top_cell(), _layout(gds_b).top_cell())


@pytest.mark.parametrize(("variant", "shape"), _CASES)
def test_spiral_is_drc_clean_on_every_family(tmp_path, pdk_root, variant, shape):
    deck = next(d for v, d, *_ in _FAMILIES if v == variant)
    report, gds = _gen(tmp_path, pdk_root, variant, shape=shape)
    assert_transcribed_rules_pass(run_drc(gds, deck))
    assert report["device_count"] == 1
    assert report["warnings"] == []


@pytest.mark.parametrize(
    ("params"),
    [
        {"turns": 1.0},
        {"turns": 1.25},
        {"turns": 1.75},
        {"turns": 2.75},
        {"turns": 4.25},
        {"width_um": 3.04, "spacing_um": 2.0, "outer_diameter_um": 80.0},
        {"width_um": 10.0, "spacing_um": 5.0, "outer_diameter_um": 150.0},
        {"width_um": 5.0, "spacing_um": 10.0, "outer_diameter_um": 120.0, "turns": 2.5},
        {"winding_metal": 5, "underpass_metal": 4},
    ],
)
@pytest.mark.parametrize("shape", SHAPES)
def test_spiral_stays_drc_clean_across_params(tmp_path, pdk_root, params, shape):
    _, gds = _gen(tmp_path, pdk_root, shape=shape, **params)
    assert_transcribed_rules_pass(run_drc(gds, "sky130"))


@pytest.mark.parametrize(("variant", "shape"), _CASES)
def test_winding_is_one_outline_on_grid_with_45_degree_edges(
    tmp_path, pdk_root, variant, shape
):
    _, _, top, _, _ = next(f for f in _FAMILIES if f[0] == variant)
    _, gds = _gen(tmp_path, pdk_root, variant, shape=shape)
    layout = _layout(gds)
    region = _region(layout, top)
    assert region.count() == 1
    grid = 5 if variant in ("sky130A", "gf180mcuD") else 1
    for edge in region[0].each_edge():
        dx, dy = abs(edge.dx()), abs(edge.dy())
        assert edge.x1 % grid == 0 and edge.y1 % grid == 0
        assert dx == 0 or dy == 0 or dx == dy
    diagonals = [e for e in region[0].each_edge() if 0 < abs(e.dx()) == abs(e.dy())]
    assert bool(diagonals) == (shape == "octagonal")


@pytest.mark.parametrize(("variant", "shape"), _CASES)
def test_underpass_via_is_a_multi_cut_landing_inside_both_metals(
    tmp_path, pdk_root, variant, shape
):
    _, _, top, below, via = next(f for f in _FAMILIES if f[0] == variant)
    report, gds = _gen(tmp_path, pdk_root, variant, shape=shape)
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    inductor = report["inductor"]
    assert cuts.count() == inductor["via_cuts_per_side"] ** 2
    assert inductor["via_cuts_per_side"] >= 2
    for polygon in cuts.each():
        box = polygon.bbox()
        assert box.width() == box.height() == round(inductor["via_cut_um"] * 1000)
    assert (cuts - winding).is_empty() and (cuts - underpass).is_empty()
    assert underpass.count() == 1
    assert inductor["via_layer"] == {"layer": via[0], "datatype": via[1], "name": None}


#: gf180mcuD widths at the array-count boundaries the 0.04 um side overlap
#: sets (0.86: the first 2x2, 1.38: the first 3x3, 1.90: the first single-ended
#: 4x4), the reported 1.4 and 2.2, and the default.
_GF180_WIDTHS = (0.86, 1.37, 1.38, 1.4, 1.89, 1.9, 2.2, 5.0)


@pytest.mark.parametrize("turns", (1.25, 3.75))
@pytest.mark.parametrize("width", _GF180_WIDTHS)
@pytest.mark.parametrize("shape", SHAPES)
def test_gf180_via_landing_sides_meet_the_conditional_overlap_rule(
    tmp_path, pdk_root, shape, width, turns
):
    # The underpass used to stop 0.015 um beyond the array's far end beside a
    # side margin under 0.06 um (V4.3d), and a narrow trace gave the winding
    # under 0.04 um on three sides of each end cut (V5.4c).
    _, _, top, below, via = next(f for f in _FAMILIES if f[0] == "gf180mcuD")
    report, gds = _gen(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, width_um=width, turns=turns
    )
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    n = report["inductor"]["via_cuts_per_side"]
    assert n >= 2 and cuts.count() == n * n
    assert (cuts - winding).is_empty() and (cuts - underpass).is_empty()
    for metal, name in ((winding, "winding"), (underpass, "underpass")):
        _assert_conditional_side_overlap(cuts, metal, f"width_um {width} {name}")


@pytest.mark.parametrize(
    ("params"),
    [
        {"turns": 1.0},
        {"turns": 1.5},
        {"turns": 2.75},
        {"turns": 3.0},
        {"turns": 4.0},
        {"width_um": 3.04, "spacing_um": 2.0, "outer_diameter_um": 80.0},
        {"width_um": 10.0, "spacing_um": 5.0, "outer_diameter_um": 150.0},
        {"width_um": 5.0, "spacing_um": 10.0, "outer_diameter_um": 120.0},
    ],
)
@pytest.mark.parametrize("shape", SHAPES)
def test_winding_never_sits_closer_than_spacing_to_itself(params, shape):
    full = {
        "width_um": 5.0,
        "spacing_um": 5.0,
        "outer_diameter_um": 100.0,
        "turns": 3.0,
        **params,
        "shape": shape,
    }
    rules, _, _ = check_request("sky130", full)
    assert min_facing_gap(spiral_inductor_layout(full, rules)["winding"]) >= (
        full["spacing_um"] - 1e-9
    )


def test_ports_are_the_two_terminals_on_their_own_metals(tmp_path, pdk_root):
    report, gds = _gen(tmp_path, pdk_root, winding_metal=5, underpass_metal=4)
    plus, minus = report["ports"]
    assert (plus["layer"]["layer"], plus["layer"]["datatype"]) == (71, 20)
    assert (minus["layer"]["layer"], minus["layer"]["datatype"]) == (70, 20)
    assert (
        report["inductor"]["winding_metal_level"],
        report["inductor"]["underpass_metal_level"],
    ) == (5, 4)
    assert plus["y_um"] == 0.0 and minus["y_um"] == 0.0
    assert plus["width_um"] == minus["width_um"] == 5.0
    assert (plus["direction_deg"], minus["direction_deg"]) == (270, 270)
    layout = _layout(gds)
    assert _covers(_region(layout, (71, 20)), plus["x_um"], 0.0)
    assert _covers(_region(layout, (70, 20)), minus["x_um"], 0.0)
    assert _region(layout, (70, 44)).count() == (
        report["inductor"]["via_cuts_per_side"] ** 2
    )


def test_inductor_report_gives_geometry_and_the_modified_wheeler_inductance(
    tmp_path, pdk_root
):
    report, gds = _gen(tmp_path, pdk_root, shape="octagonal", turns=2.5)
    inductor = report["inductor"]
    assert inductor["inner_diameter_um"] == 100.0 - 2 * (2.5 * 5.0 + 1.5 * 5.0)
    assert inductor["corner_cut_um"] > 0.0 and inductor["innermost_trim_um"] > 0.0
    assert inductor["centreline_length_um"] > 0.0
    assert inductor["winding_area_um2"] > inductor["centreline_length_um"] * 5.0 * 0.9
    underpass = _region(_layout(gds), (71, 20)).bbox()
    assert inductor["underpass_area_um2"] == pytest.approx(underpass.area() * 1e-6)
    assert underpass.height() / 1000 > inductor["underpass_length_um"]
    k1, k2 = WHEELER_COEFFICIENTS["octagonal"]
    average = (100.0 + inductor["inner_diameter_um"]) / 2 * 1e-6
    fill = (100.0 - inductor["inner_diameter_um"]) / (
        100.0 + inductor["inner_diameter_um"]
    )
    expected = k1 * 4e-7 * math.pi * 2.5**2 * average / (1 + k2 * fill) * 1e9
    estimate = inductor["inductance"]
    assert estimate["method"] == "modified_wheeler"
    assert estimate["value_nh"] == pytest.approx(expected, rel=1e-12)
    assert (estimate["k1"], estimate["k2"]) == (k1, k2)
    assert estimate["reference"] == MOHAN_REFERENCE
    assert "Mohan" in MOHAN_REFERENCE and "34(10)" in MOHAN_REFERENCE
    assert "1999" in MOHAN_REFERENCE and estimate["assumptions"]
    assert inductor["series_resistance"]["assumptions"]
    assert modified_wheeler_nh("octagonal", 3.0, 100.0, 50.0) < modified_wheeler_nh(
        "square", 3.0, 100.0, 50.0
    )


def test_series_resistance_is_unavailable_without_a_tech_lef(tmp_path, pdk_root):
    report, _ = _gen(tmp_path, pdk_root)
    series = report["inductor"]["series_resistance"]
    assert series["winding_sheet_resistance_ohm_per_sq"] is None
    assert series["total_ohm"] is None
    assert "no tech LEF" in series["note"]
    assert report["warnings"] == []


@pytest.mark.parametrize(
    ("variant", "relative", "name", "below", "rpsq"),
    [
        (
            "sky130A",
            "libs.ref/sky130_fd_sc_hd/techlef/a__nom.tlef",
            "met5",
            "met4",
            0.0285,
        ),
        (
            "ihp-sg13g2",
            "libs.ref/sg13g2_stdcell/lef/x_tech.lef",
            "TopMetal2",
            "TopMetal1",
            0.0145,
        ),
    ],
)
def test_series_resistance_reads_the_tech_lef_on_both_install_layouts(
    tmp_path, pdk_root, variant, relative, name, below, rpsq
):
    _write_tech_lef(pdk_root, f"{variant}/{relative}", [(name, rpsq), (below, 0.047)])
    report, _ = _gen(tmp_path, pdk_root, variant)
    series = report["inductor"]["series_resistance"]
    inductor = report["inductor"]
    assert series["winding_sheet_resistance_ohm_per_sq"] == rpsq
    assert series["underpass_sheet_resistance_ohm_per_sq"] == 0.047
    assert series["total_ohm"] == pytest.approx(
        rpsq * inductor["centreline_length_um"] / 5.0
        + 0.047 * inductor["underpass_length_um"] / 5.0
    )
    assert series["sheet_resistance_agrees"] == [True, True]
    assert series["note"] is None


def test_sheet_resistance_takes_the_most_resistive_reading(tmp_path):
    _write_tech_lef(tmp_path, "a/techlef/a__nom.tlef", [("met5", 0.0285)])
    _write_tech_lef(tmp_path, "b/techlef/b__nom.tlef", [("met5", 0.031)])
    reading = sheet_resistance_ohm_per_sq(str(tmp_path), "met5")
    assert reading["value"] == 0.031 and reading["agrees"] is False
    assert {Path(p).name for p in reading["sources"]} == {"a__nom.tlef", "b__nom.tlef"}


@pytest.mark.parametrize(
    ("family", "count"),
    [("sky130", 6), ("gf180mcu", 5), ("sg13g2", 7), ("sg13cmos5l", 5)],
)
def test_lef_metal_names_follow_each_extraction_deck(family, count):
    assert (
        len(lef_metal_names(family)) == len(get_extraction_deck(family).metals) == count
    )


@pytest.mark.parametrize("shape", SHAPES)
def test_sg13g2_recognition_marker_extracts_an_inductor(tmp_path, pdk_root, shape):
    _, gds = _gen(
        tmp_path, pdk_root, "ihp-sg13g2", shape=shape, recognition_marker=True
    )
    layout = _layout(gds)
    assert _region(layout, (27, 0)).bbox().width() == 100000
    assert _region(layout, (27, 2)).count() == 2
    assert {t.string for t in _texts(layout, (27, 25)).each()} == {"LA", "LB"}
    assert {t.string for t in _texts(layout, (63, 0)).each()} == {"inductor2"}
    assert_transcribed_rules_pass(run_drc(gds, "sg13g2"))
    extracted = run_extract(gds, "sg13g2", output=str(tmp_path / "ind.spice"))
    assert extracted["device_counts"] == {"inductor": 1}
    assert not [
        w
        for w in extracted["warnings"]
        if "carries an inductor label" in w or "extracts as plain wire" in w
    ]


def test_without_the_marker_nothing_is_recognised_and_other_families_refuse_it(
    tmp_path, pdk_root
):
    _, gds = _gen(tmp_path, pdk_root, "ihp-sg13g2")
    layout = _layout(gds)
    assert _region(layout, (27, 0)).is_empty() and _texts(layout, (63, 0)).is_empty()
    report = run_extract(gds, "sg13g2", output=str(tmp_path / "plain.spice"))
    assert report["device_counts"] == {}
    with pytest.raises(GenError, match="recognition_marker is only drawn.*not sky130"):
        _gen(tmp_path, pdk_root, "sky130A", recognition_marker=True)


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"shape": "round"}, "params.shape must be one of"),
        ({"turns": 2.3}, f"multiple of {TURNS_STEP}"),
        ({"turns": 0.75}, "params.turns must be between"),
        ({"turns": 16.25}, "params.turns must be between"),
        ({"width_um": 0.0}, "params.width_um must be > 0"),
        ({"spacing_um": -1.0}, "params.spacing_um must be >= 0"),
        ({"width_um": 1.0}, "below the sky130 minimum.*met5.width.1"),
        ({"spacing_um": 1.5}, "below the sky130 minimum.*met5.space.1"),
        ({"width_um": 3.001}, "multiple of 0.01"),
        ({"spacing_um": 5.001}, "manufacturing grid"),
        ({"winding_metal": 3, "underpass_metal": 1}, "two adjacent metal levels"),
        ({"winding_metal": 7}, "two adjacent metal levels"),
        ({"turns": 4.75}, "too short for the underpass via"),
        (
            {"shape": "octagonal", "turns": 3.25, "outer_diameter_um": 65.005},
            "no room for 45-degree corners",
        ),
        ({"turns": 5.0}, "across the opening"),
    ],
)
def test_invalid_requests_are_rejected_with_actionable_errors(
    tmp_path, pdk_root, params, message
):
    with pytest.raises(GenError, match=message):
        _gen(tmp_path, pdk_root, **params)


def test_octagonal_refuses_when_its_innermost_end_cannot_keep_spacing(
    tmp_path, pdk_root
):
    with pytest.raises(GenError, match="cannot keep spacing_um 5"):
        _gen(tmp_path, pdk_root, shape="octagonal", turns=2.0, outer_diameter_um=45.0)
