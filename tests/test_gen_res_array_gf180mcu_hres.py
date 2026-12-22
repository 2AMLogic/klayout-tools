"""The gf180mcu high-sheet `res_array` flavours enter the native HRES selector
and clear its rules (issue #10214).

`klt gen res_array` with `flavor: 1k`/`2k`/`3k` drew no Pplus (31/0). The PDK
runset's `rule_decks/hres.rb` selects a high-sheet body as
`poly2_drawn.interacting(pplus).interacting(sab).interacting(res_mk)`, then
`.interacting(resistor)`, so nothing was selected, no `HRES.*` rule evaluated
the block and `klt drc --engine klayout` called it clean. A unit now carries
the foundry's own `draw_ppolyf_u_high_Rs_res` stack: Pplus over both contacted
heads, RESISTOR enclosing the whole poly bar by 0.4 um (HRES.4), SAB 0.22 um
from each contact (HRES.8), 0.28 um past the body's long edges (HRES.9) and
overlapping the head Pplus by exactly 0.1 um (HRES.10), with RES_MK equal to
the Pplus-defined body (HRES.12a).

The geometry assertions read the drawn layers and need no runset. The native
tier runs the PDK's own deck wherever a gf180mcuD install shipping
`tech/drc/gf180mcu.drc` and a standalone `klayout` >= 0.30.9 are present, and
is skipped elsewhere like the repo's other real-binary tiers (CI downloads
no PDK).
"""

from __future__ import annotations

import re
import shutil
import subprocess

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools import pdk
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.pdk_native_drc import native_drc_main_script

POLY2, PPLUS, CONTACT, SAB, RESISTOR, RES_MK = (
    (30, 0),
    (31, 0),
    (33, 0),
    (49, 0),
    (62, 0),
    (110, 5),
)
HIGH_SHEET = ("1k", "2k", "3k")
#: The issue's reproduction: a 16-unit fold of 1 x 80 um bodies.
FOLDED = {
    "width_um": 1,
    "length_um": 80,
    "num": 16,
    "rows": 2,
    "spacing_um": 0.5,
    "dummy": 0,
}
#: One plain row with a dummy at each end, where every mask is one box a unit.
ROW = {"width_um": 1, "length_um": 20, "num": 4, "rows": 1, "dummy": 1}
_HRES_CATEGORIES = {
    "HRES.1",
    "HRES.2",
    "HRES.3",
    "HRES.4",
    "HRES.5",
    "HRES.6",
    "HRES.7",
    "HRES.8",
    "HRES.9",
    "HRES.10",
    "HRES.12a",
    "HRES.12b",
}
#: What a bare cell always reports: the die-level density rules.
_DIE_DENSITY = {"DCF.1b", "MT.3", *(f"M{level}.4" for level in range(1, 6))}


@pytest.fixture()
def gf180mcu_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "gf180mcuD", assets=())
    return root


def _generate(tmp_path, root, flavor, **params):
    output = tmp_path / f"res_{flavor}_{len(list(tmp_path.iterdir()))}.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {"flavor": flavor, **params},
            "options": {"output": str(output)},
        }
    )
    return output


def _same(region, other):
    """Geometric equality of two merged Regions (KLayout's ``==`` also
    compares the polygon sequence, which is an artefact of the draw order)."""
    return (region - other).is_empty() and (other - region).is_empty()


def _open(gds_path):
    """The layout with its top cell flattened, so every drawn shape sits on
    the top cell (the PCell variant's shapes are read unmerged, per unit)."""
    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.top_cell()
    top.flatten(True)
    return layout, top


def _regions(gds_path):
    """Every drawn layer as one merged Region, keyed by ``(layer, datatype)``."""
    layout, top = _open(gds_path)
    layers = {
        (layout.get_info(index).layer, layout.get_info(index).datatype)
        for index in layout.layer_indexes()
    }
    return {
        layer: kdb.Region(top.begin_shapes_rec(layout.layer(*layer))).merged()
        for layer in layers
    }


def _selector_count(regions):
    """`hres.rb`'s own selector on the drawn layers: how many Poly2 bodies the
    native HRES rules evaluate."""
    return (
        regions[POLY2]
        .interacting(regions.get(PPLUS, kdb.Region()))
        .interacting(regions.get(SAB, kdb.Region()))
        .interacting(regions.get(RES_MK, kdb.Region()))
        .interacting(regions.get(RESISTOR, kdb.Region()))
        .count()
    )


def _unit_boxes(gds_path, layer):
    """The unmerged boxes drawn on ``layer`` as ``(x0, y0, x1, y1)`` in um."""
    layout, top = _open(gds_path)
    dbu = layout.dbu
    return sorted(
        (box.left * dbu, box.bottom * dbu, box.right * dbu, box.top * dbu)
        for box in (shape.box for shape in top.shapes(layout.layer(*layer)).each())
    )


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_every_unit_enters_the_hres_selector(tmp_path, gf180mcu_root, flavor):
    """The census the issue asks for: all 16 bodies of the folded reproduction
    are selected, dummies included when the array carries them."""
    assert (
        _selector_count(_regions(_generate(tmp_path, gf180mcu_root, flavor, **FOLDED)))
        == 16
    )
    assert (
        _selector_count(_regions(_generate(tmp_path, gf180mcu_root, flavor, **ROW)))
        == 6
    )


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_pplus_covers_both_contacted_heads_and_ends_at_the_body(
    tmp_path, gf180mcu_root, flavor
):
    """HRES.7: Pplus encloses every contact by 0.2 um. HRES.10/HRES.12a: it
    stops at the RES_MK edge, so the Pplus-defined body under SAB is exactly
    the RES_MK body -- no implant reaches the resistive poly."""
    regions = _regions(_generate(tmp_path, gf180mcu_root, flavor, **ROW))
    pplus, poly = regions[PPLUS], regions[POLY2]

    assert (regions[CONTACT].sized(200) - pplus).is_empty()
    assert (pplus & regions[RES_MK]).is_empty()
    assert _same((poly - pplus) & regions[SAB], regions[RES_MK])
    assert (poly & pplus).count() == 2 * (ROW["num"] + 2 * ROW["dummy"])


@pytest.mark.parametrize(("spacing", "end_enclosure"), [(0.35, 0.18), (0.5, 0.25)])
def test_head_pplus_enclosure_on_a_single_unit(
    tmp_path, gf180mcu_root, spacing, end_enclosure
):
    gds = _generate(tmp_path, gf180mcu_root, "1k", num=1, dummy=0, spacing_um=spacing)
    [(x0, y0, x1, y1)] = _unit_boxes(gds, POLY2)
    left, right = _unit_boxes(gds, PPLUS)

    assert x0 - left[0] == pytest.approx(end_enclosure)
    assert right[2] - x1 == pytest.approx(end_enclosure)
    for _, bottom, _, top in (left, right):
        assert y0 - bottom == pytest.approx(0.2)
        assert top - y1 == pytest.approx(0.2)


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_resistor_encloses_the_whole_unit_by_0p4um(tmp_path, gf180mcu_root, flavor):
    """HRES.4: RESISTOR overlaps the contacted poly bar, heads included, by at
    least 0.4 um on every side."""
    regions = _regions(_generate(tmp_path, gf180mcu_root, flavor, **ROW))

    assert (regions[POLY2].sized(400) - regions[RESISTOR]).is_empty()


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_sab_matches_the_hres_enclosures(tmp_path, gf180mcu_root, flavor):
    """HRES.8: SAB 0.22 um from every contact. HRES.9: 0.28 um past the body's
    long edges. HRES.10: it runs 0.1 um into each head's Pplus, no more."""
    gds = _generate(tmp_path, gf180mcu_root, flavor, **ROW)
    regions = _regions(gds)
    sab, poly = regions[SAB], regions[POLY2]

    assert sab.separation_check(regions[CONTACT], 220).is_empty()
    assert (sab & regions[CONTACT]).is_empty()
    # HRES.8's clearance is what lengthens each head: 0.22um from the
    # contact, plus the 0.1um the SAB runs into it (0.22 + 2 x 0.32).
    assert {round(x1 - x0, 6) for x0, _, x1, _ in _unit_boxes(gds, POLY2)} == {
        ROW["length_um"] + 2 * 0.86
    }
    dbu = _open(gds)[0].dbu
    for x0, _, x1, _ in _unit_boxes(gds, SAB):
        span = kdb.Box(round(x0 / dbu), -(10**9), round(x1 / dbu), 10**9)
        required_sab = (poly & kdb.Region(span)).sized(0, round(0.28 / dbu), 2)
        assert (required_sab - sab).is_empty()
    for strip in (regions[PPLUS] & sab).each():
        assert strip.bbox().width() * dbu == pytest.approx(0.1)


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_body_length_and_extraction_class_are_preserved(
    tmp_path, gf180mcu_root, flavor
):
    """The longer heads enclose the body; they do not shorten it: RES_MK keeps
    `length_um` and the array extracts as the `poly_res` class, never the base
    `ppolyf_u` (the Pplus heads are outside the body the deck keys on)."""
    gds = _generate(tmp_path, gf180mcu_root, flavor, **FOLDED)

    assert {round(x1 - x0, 6) for x0, _, x1, _ in _unit_boxes(gds, RES_MK)} == {80.0}
    report = run_extract(str(gds), "gf180mcu", deck_options={"poly_res": flavor})

    assert report["device_counts"].get(f"ppolyf_u_{flavor}", 0) == 16
    assert report["device_counts"].get("ppolyf_u", 0) == 0


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_curated_deck_stays_clean(tmp_path, gf180mcu_root, flavor):
    """The head Pplus, the wider SAB and the RESISTOR ring add no finding to
    the curated deck, at the 1 um reproduction width and at the default one."""
    for params in (FOLDED, {"width_um": 0.42, "length_um": 2.0}):
        report = run_drc(
            str(_generate(tmp_path, gf180mcu_root, flavor, **params)), "gf180mcu"
        )

        assert report["status"] == "clean", report["rule_counts"]


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_narrow_body_is_warned_about_hres2(tmp_path, gf180mcu_root, flavor):
    """`HRES.2` wants a 1 um Poly2 resistor width; below it every unit is
    reported by the native deck, so the request is warned, while the body
    width itself stays the requested one."""
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "params": {"flavor": flavor, "length_um": 20},
            "options": {"output": str(tmp_path / "narrow.gds")},
        }
    )
    wide = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "params": {"flavor": flavor, "length_um": 20, "width_um": 1},
            "options": {"output": str(tmp_path / "wide.gds")},
        }
    )

    assert any("HRES.2" in warning for warning in report["warnings"])
    assert not any("HRES.2" in warning for warning in wide["warnings"])


def _hres3(tmp_path, root, flavor, spacing, /, **params):
    """A request's `HRES.3` warnings at `spacing_um: spacing`, the Poly2 spaces
    under HRES.3's 0.4 um it drew (um, one per marker of the rule's own check)
    and the GDS."""
    output = tmp_path / f"hres3_{len(list(tmp_path.iterdir()))}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "gf180mcuD", "root": str(root)},
            "params": {"flavor": flavor, **params, "spacing_um": spacing},
            "options": {"output": str(output)},
        }
    )
    warnings = [warning for warning in report["warnings"] if "HRES.3" in warning]
    close = _regions(output)[POLY2].space_check(400).each()
    return warnings, [round(pair.distance() * 0.001, 6) for pair in close], output


@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_close_bars_are_warned_about_hres3(tmp_path, gf180mcu_root, flavor):
    """`HRES.3` wants 0.4 um between Poly2 resistors (issue #10273). The fold
    at 0.395 um is warned and still draws its 14 row gaps as requested; at
    0.4 um there is nothing to report."""
    [warning], drawn, _ = _hres3(tmp_path, gf180mcu_root, flavor, 0.395, **FOLDED)

    assert drawn == [0.395] * 14
    assert "spacing_um=0.395um" in warning and "(14 drawn)" in warning
    assert _hres3(tmp_path, gf180mcu_root, flavor, 0.4, **FOLDED)[:2] == ([], [])


@pytest.mark.parametrize(
    ("flavor", "spacing", "params", "gaps", "warned"),
    [
        ("1k", 0.395, {"num": 1, "dummy": 0}, 0, False),  # a lone unit
        ("1k", 0.395, {"num": 1, "dummy": 1}, 2, True),  # dummies are neighbours
        ("1k", 0.395, {"num": 2, "dummy": 0}, 1, True),
        ("1k", 0.395, {"num": 2, "rows": 2, "dummy": 0}, 0, False),  # one column
        ("1k", 0.395, {"num": 2, "rows": 2, "dummy": 1}, 2, True),  # a dummy a row
        ("1k", 0, {"num": 4, "dummy": 1}, 0, False),  # abutting bars merge
        ("generic", 0.395, {"num": 4, "dummy": 1}, 5, False),  # never selected
    ],
)
def test_hres3_warning_follows_the_drawn_neighbours(
    tmp_path, gf180mcu_root, flavor, spacing, params, gaps, warned
):
    """Only a bar with a same-row neighbour drawn under 0.4 um counts, dummies
    included: folded rows keep 0.4 um whatever `spacing_um` is."""
    unit = {"width_um": 1, "length_um": 20, **params}
    warnings, drawn, _ = _hres3(tmp_path, gf180mcu_root, flavor, spacing, **unit)

    assert len(drawn) == gaps
    named = [f"({gaps} drawn)" in warning for warning in warnings]
    assert named == ([True] if warned else [])


def test_generic_flavour_keeps_its_pres_masks(tmp_path, gf180mcu_root):
    """`generic` (`ppolyf_u`) keeps whole-unit Pplus and body-only SAB.
    With no RESISTOR, the HRES selector excludes it (issue #10168)."""
    gds = _generate(tmp_path, gf180mcu_root, "generic", **ROW)
    regions = _regions(gds)

    layout, _ = _open(gds)
    assert (regions[POLY2].sized(round(0.3 / layout.dbu)) - regions[PPLUS]).is_empty()
    assert RESISTOR not in regions
    assert _selector_count(regions) == 0
    for x0, _, x1, _ in _unit_boxes(gds, SAB):
        assert x1 - x0 == pytest.approx(ROW["length_um"])


# --------------------------------------------------------------------------- #
# Native tier: the runset's own selector and rules (real klayout binary)
# --------------------------------------------------------------------------- #

_CENSUS_DECK = """\
# Test-only census of the gf180mcu native HRES selector (rule_decks/hres.rb).
source($input)
report_file = report("HRES selector census", $report)
poly2_drawn = input(30, 0)
pplus = input(31, 0)
sab = input(49, 0)
res_mk = input(110, 5)
resistor = input(62, 0)
hres1_poly = poly2_drawn.interacting(pplus).interacting(sab).interacting(res_mk)
hres_poly = hres1_poly.interacting(resistor)
hres_poly.output("HRES_CENSUS", "one marker per selected Poly2 body")
"""


def _klayout_version(exe):
    try:
        out = subprocess.run(
            [exe, "-v"], capture_output=True, text=True, timeout=30
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out or "")
    return tuple(int(part or 0) for part in match.groups()) if match else None


def _native_main_script():
    try:
        return native_drc_main_script(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        return None


_KLAYOUT_EXE = shutil.which("klayout")
_KLAYOUT_VERSION = _klayout_version(_KLAYOUT_EXE) if _KLAYOUT_EXE else None
_NATIVE = _native_main_script()
_SKIP_NO_KLAYOUT_BINARY = pytest.mark.skipif(
    _KLAYOUT_EXE is None, reason="klayout binary is not installed on this machine"
)
_SKIP_NO_NATIVE_TIER = pytest.mark.skipif(
    not (
        _KLAYOUT_EXE and _NATIVE and _KLAYOUT_VERSION and _KLAYOUT_VERSION >= (0, 30, 9)
    ),
    reason=(
        "needs a standalone klayout >= 0.30.9 and a gf180mcu install shipping "
        "the tech/drc/gf180mcu.drc family main script"
    ),
)


def _native_report(gds, decks):
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    return run_drc_klayout_engine(
        str(gds),
        _NATIVE["deck_file"],
        deck_vars={
            **_NATIVE["deck_vars"],
            "threads": "2",
            "run_mode": "deep",
            "decks": decks,
        },
        min_klayout_version=_NATIVE["min_klayout_version"],
        deck_name="gf180mcu-native",
    )


@_SKIP_NO_KLAYOUT_BINARY
@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_native_selector_census_counts_every_unit(tmp_path, gf180mcu_root, flavor):
    """The selector in the runset's own words, run by KLayout itself: one
    marker per selected body, 16 for the folded reproduction."""
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    deck = tmp_path / "hres_census.drc"
    deck.write_text(_CENSUS_DECK, encoding="utf-8")
    report = run_drc_klayout_engine(
        str(_generate(tmp_path, gf180mcu_root, flavor, **FOLDED)),
        str(deck),
        deck_name="gf180mcu-hres-census",
    )

    assert report["rule_counts"] == {"HRES_CENSUS": 16}


@_SKIP_NO_NATIVE_TIER
@pytest.mark.parametrize("flavor", HIGH_SHEET)
def test_native_hres_deck_reports_no_marker_on_the_folded_array(tmp_path, flavor):
    """The issue's acceptance run: the native deck's HRES section evaluates the
    16-unit fold and reports nothing. The deck declares a category whether or
    not it fires, so the declared set proves the section ran."""
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    report = _native_report(_generate(tmp_path, root, flavor, **FOLDED), "hres")

    assert not {rule for rule in report["rule_counts"] if rule.startswith("HRES.")}
    assert _HRES_CATEGORIES <= set(report["coverage"]["rule_categories"])


@_SKIP_NO_NATIVE_TIER
@pytest.mark.parametrize(("spacing", "markers"), [(0.395, 14), (0.4, 0), (0, 0)])
def test_native_hres3_reports_the_gaps_the_warning_names(tmp_path, spacing, markers):
    """Issue #10273's reproduction on the PDK's own deck: 14 `HRES.3` markers
    at 0.395 um, none at 0.4 um or between abutting bars, and a warning
    exactly when the deck reports one."""
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    warnings, drawn, gds = _hres3(tmp_path, root, "1k", spacing, **FOLDED)

    report = _native_report(gds, "hres")

    assert report["rule_counts"] == ({"HRES.3": markers} if markers else {})
    assert (len(drawn), len(warnings)) == (markers, 1 if markers else 0)


@_SKIP_NO_NATIVE_TIER
def test_controlled_copy_fires_one_hres12a_marker_per_unit(tmp_path):
    """Selection is proved, not assumed from silence: with every RES_MK body
    grown 0.1 um into its entry head its edge no longer coincides with the
    Pplus-defined body, and `HRES.12a` -- which reports the marked bodies
    themselves -- fires exactly once per unit and nothing else does."""
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    source = _generate(tmp_path, root, "1k", **FOLDED)
    layout, top = _open(source)
    res_mk = layout.layer(*RES_MK)
    boxes = [kdb.Box(shape.box) for shape in top.shapes(res_mk).each()]
    top.shapes(res_mk).clear()
    for box in boxes:
        top.shapes(res_mk).insert(
            kdb.Box(box.left - 100, box.bottom, box.right, box.top)
        )
    control = tmp_path / "control.gds"
    layout.write(str(control))

    report = _native_report(control, "hres")

    assert report["rule_counts"] == {"HRES.12a": 16}


@_SKIP_NO_NATIVE_TIER
def test_native_full_deck_adds_no_marker_beyond_die_density(tmp_path):
    """Every deck of the runset, not only HRES: the head Pplus clears the
    Pplus rules too, so what a bare cell reports is its die-level density
    alone."""
    root = pdk.find_pdk(variant="gf180mcuD")["root"]
    report = _native_report(_generate(tmp_path, root, "1k", **FOLDED), "all")

    assert set(report["rule_counts"]) <= _DIE_DENSITY, report["rule_counts"]
