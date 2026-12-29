"""gf180mcu ``res_array`` ``generic`` (``ppolyf_u``) clears the runset's
``PRES.*`` and ``PP.9`` rules (issue #10168).

The PDK runset measures the resistor as ``Poly2 & Pplus`` that interacts with
SAB and ``RES_MK`` (``pres.rb``), so what Pplus covers decides every ``PRES``
rule. The generator drew Pplus over the body only -- flush with the poly's long
edges, stopping on the SAB ends, with no Pplus on the contacted heads -- under
a 0.42um default width, so the default cell failed ``PRES.1``, ``PRES.5``,
``PRES.6`` and ``PP.9``. It now draws:

- a 0.8um default ``width_um`` (``PRES.1``) for ``generic`` on gf180mcu only;
- Pplus 0.3um past the poly on every side, heads included (``PRES.5``, ``PP.9``);
- SAB 0.28um past the poly across the width (``PRES.6``), still ending where
  the marked body does, so the heads stay outside it;
- contacts 0.22um from the SAB (``PRES.7``, which fires once Pplus covers them).

``1k``/``2k``/``3k`` use the high-sheet HRES stack (issue #10214). The
geometry tests use a fabricated install; the last two drive the real runset and
skip without ``PDK_ROOT`` and a ``klayout`` binary (like ``test_gen_res_array_rm4``).
"""

from __future__ import annotations

import json
import os
import shutil
from collections import Counter

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_res_sab import _res_sab_geometry_um
from klayout_tools.gen_res_width import _res_width_default
from klayout_tools.pdk_native_drc import native_drc_main_script

# Captured at import: the ``pdk_isolation`` fixture scrubs PDK_ROOT.
_HOST_PDK_ROOT = os.environ.get("PDK_ROOT")

POLY, PPLUS, CONTACT = (30, 0), (31, 0), (33, 0)
SAB, RES_MK = (49, 0), (110, 5)
# The issue's folded reproduction: four 10um units at the 0.8um minimum, two rows.
FOLDED = {
    "length_um": 10.0,
    "width_um": 0.8,
    "spacing_um": 0.5,
    "num": 4,
    "rows": 2,
    "dummy": 0,
    "flavor": "generic",
}
SHAPES = pytest.mark.parametrize(
    "extra", [{}, FOLDED], ids=["default-six-units", "folded-four-units"]
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def gf180mcu_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "gf180mcuD", assets=())
    return root


def _generate(tmp_path, root, params, name="cell", variant="gf180mcuD"):
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"cell_name": name, "output": str(output)},
        }
    )
    return output, report


def _layers(path):
    """``({layer: merged Region}, dbu)`` of every layer the tests measure."""
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    regions = {
        pair: kdb.Region(top.begin_shapes_rec(layout.layer(*pair))).merged()
        for pair in (POLY, PPLUS, CONTACT, SAB, RES_MK)
    }
    return regions, layout.dbu


@SHAPES
def test_generic_cell_draws_the_pres_geometry(tmp_path, gf180mcu_root, extra):
    output, report = _generate(tmp_path, gf180mcu_root, extra)
    layers, dbu = _layers(output)
    poly, pplus, contact = layers[POLY], layers[PPLUS], layers[CONTACT]
    sab, marker = layers[SAB], layers[RES_MK]
    nm = lambda um: round(um / dbu)  # noqa: E731

    # PRES.1: each resistor poly (body and heads) is at least 0.8um wide.
    assert min(min(p.bbox().width(), p.bbox().height()) for p in poly.each()) >= nm(0.8)
    # PRES.5 / PP.9: Pplus runs 0.3um past the poly on every side, heads included.
    assert (poly.sized(nm(0.3)) - pplus).is_empty()
    assert (contact - pplus).is_empty()
    # PRES.6: the SAB encloses the Pplus-covered poly by 0.28um, measured as
    # pres.rb does (`poly2 & pplus` interacting with SAB and RES_MK).
    pres_poly = (poly & pplus).interacting(sab).interacting(marker)
    assert pres_poly.count() == poly.count()
    assert pres_poly.enclosed_check(sab, nm(0.28)).is_empty()
    # ... and along the current flow it ends where the marked body does, so the
    # contacted heads stay outside it (PRES.6 is a width-direction overlap).
    spans = {(p.bbox().left, p.bbox().right) for p in sab.each()}
    assert spans == {(p.bbox().left, p.bbox().right) for p in marker.each()}
    # PRES.7 (and SB.4 / SB.8): contacts are 0.22um from the SAB.
    assert (sab & contact).is_empty()
    assert sab.separation_check(contact, nm(0.22)).is_empty()
    assert report["warnings"] == []


def test_the_pres_measurement_flags_the_prefold_unit():
    """Negative control for the measurement above, on the rectangles the issue
    measured on the pre-fix folded unit: body-only Pplus flush with the poly,
    a 0.22um SAB side extension and a contact 0.15um from the SAB."""
    um = 1000
    rect = lambda x0, y0, x1, y1: kdb.Region(  # noqa: E731
        kdb.Box(round(x0 * um), round(y0 * um), round(x1 * um), round(y1 * um))
    )
    poly = rect(0.0, 0.0, 11.04, 0.8)
    pplus = marker = rect(0.52, 0.0, 10.52, 0.8)
    sab = rect(0.52, -0.22, 10.52, 1.02)
    contact = rect(0.15, 0.29, 0.37, 0.51)

    pres_poly = (poly & pplus).interacting(sab).interacting(marker)
    assert pres_poly.count() == 1
    assert not (poly.sized(300) - pplus).is_empty()
    assert not (contact - pplus).is_empty()
    assert pres_poly.enclosed_check(sab, 280).count() > 0
    assert sab.separation_check(contact, 220).count() > 0


def test_generic_default_width_is_the_pres1_minimum(tmp_path, gf180mcu_root):
    output, report = _generate(tmp_path, gf180mcu_root, {})
    poly = _layers(output)[0][POLY]
    assert {p.bbox().height() for p in poly.each()} == {800}
    assert report["warnings"] == []


def test_narrower_explicit_width_is_drawn_and_warned(tmp_path, gf180mcu_root):
    """Only the default moved: a request below ``PRES.1`` is not refused or
    widened, it is drawn as asked and reported."""
    output, report = _generate(tmp_path, gf180mcu_root, {"width_um": 0.42})
    assert {p.bbox().height() for p in _layers(output)[0][POLY].each()} == {420}
    assert any("PRES.1" in w and "0.42" in w for w in report["warnings"])


@pytest.mark.parametrize("width_um", (0.8, 1.2))
def test_width_at_or_above_the_minimum_draws_without_a_warning(
    tmp_path, gf180mcu_root, width_um
):
    _, report = _generate(tmp_path, gf180mcu_root, {"width_um": width_um})
    assert report["warnings"] == []


@pytest.mark.parametrize("flavor", ("1k", "2k", "3k"))
def test_high_sheet_flavors_keep_their_hres_geometry(tmp_path, gf180mcu_root, flavor):
    """High-sheet flavours keep their own default width, head-only Pplus and
    HRES-specific clearance and warning."""
    output, report = _generate(tmp_path, gf180mcu_root, {"flavor": flavor})
    layers, _ = _layers(output)
    assert {p.bbox().height() for p in layers[POLY].each()} == {420}
    assert not layers[PPLUS].is_empty()
    assert (layers[PPLUS] & layers[RES_MK]).is_empty()
    assert _res_sab_geometry_um("gf180mcu", flavor) == (0.32, 0.28)
    assert any("HRES.2" in w for w in report["warnings"])
    assert not any("PRES.1" in w for w in report["warnings"])


def test_generic_sab_geometry_follows_pres6_and_pres7():
    assert _res_sab_geometry_um("gf180mcu", "generic") == (0.22, 0.28)
    # SB.13's area floor still raises the extension where the body is small.
    assert _res_sab_geometry_um("gf180mcu", "generic", 0, 1.0, 0.42) == (0.22, 0.795)


@pytest.mark.parametrize(
    ("variant", "raw", "resolved", "expected_um"),
    [
        ("gf180mcuD", {}, {"flavor": "generic"}, 0.8),
        ("gf180mcuC", {}, {"flavor": "generic"}, 0.8),
        ("gf180mcuD", {"width_um": 0.5}, {"flavor": "generic"}, 0.42),  # explicit
        ("gf180mcuD", {}, {"flavor": "1k"}, 0.42),
        ("gf180mcuD", {}, {"flavor": "generic", "metal_level": 1}, 0.42),
        ("sky130A", {}, {"flavor": "generic"}, 0.42),
        ("sky130A", {}, {"flavor": "high"}, 0.42),
        ("sg13g2", {}, {"flavor": "generic"}, 0.42),
        ("sg13cmos5l", {}, {"flavor": "generic"}, 0.42),
    ],
)
def test_only_gf180mcu_generic_changes_the_default_width(
    variant, raw, resolved, expected_um
):
    params = {"width_um": 0.42, **resolved}
    _res_width_default(raw, params, {"variant": variant})
    assert params["width_um"] == expected_um


# --- the curated deck's own `PRES.*` rules (issue #11191) --------------------- #

PRES_RULES = (
    "pres.width.poly2.1",
    "pres.space.poly2.1",
    "pres.separation.comp.1",
    "pres.separation.poly2.1",
    "pres.enclosing.pplus.poly2.1",
    "pres.enclosing.sab.poly2.1",
    "pres.separation.sab.contact.1",
    "pres.coverage.res_mk.1",
)


@SHAPES
def test_curated_deck_reports_no_pres_rule(tmp_path, gf180mcu_root, extra):
    """The curated deck checks `PRES.*` itself since issue #11191: the default
    and folded cells add no `pres.*` finding to their `clean` status, with
    every body rule checked rather than inapplicable."""
    output, _ = _generate(tmp_path, gf180mcu_root, extra)

    report = run_drc(str(output), "gf180mcu")

    assert not {rule for rule in report["rule_counts"] if rule.startswith("pres.")}, (
        report["rule_counts"]
    )
    assert set(PRES_RULES) <= set(report["coverage"]["rules_checked"])


def test_curated_deck_reports_pres1_on_a_narrow_unit(tmp_path, gf180mcu_root):
    """Negative control for the test above: an explicit 0.42um width is drawn
    as asked and `PRES.1` fires once per unit, as the runset does."""
    output, _ = _generate(tmp_path, gf180mcu_root, {"width_um": 0.42})

    report = run_drc(str(output), "gf180mcu")

    assert report["rule_counts"]["pres.width.poly2.1"] == 6
    assert not {
        r
        for r in report["rule_counts"]
        if r.startswith("pres.") and r != "pres.width.poly2.1"
    }


# --- the real runset (PRES.* / PP.9 / SB.*) ---------------------------------- #

CHECKED_PREFIXES = ("PRES.", "PP.9", "SB.")


@pytest.fixture()
def native_runset():
    if not _HOST_PDK_ROOT or not shutil.which("klayout"):
        pytest.skip("needs PDK_ROOT with gf180mcuD and a klayout binary")
    if not native_drc_main_script(variant="gf180mcuD", root=_HOST_PDK_ROOT):
        pytest.skip("needs the gf180mcuD native deck")


def _native_counts(tmp_path, params, name):
    """Native-deck violation counts by rule id, restricted to the rules this
    cell is about: the deck also reports die-density rules on any bare cell."""
    gds, _ = _generate(tmp_path, _HOST_PDK_ROOT, params, name)
    report_path = tmp_path / f"{name}.json"
    main(
        [
            "drc",
            "--engine",
            "klayout",
            "--pdk",
            "gf180mcuD",
            "--pdk-root",
            _HOST_PDK_ROOT,
            "--deck-var",
            "threads=2",
            "--format",
            "json",
            "-o",
            str(report_path),
            str(gds),
        ]
    )
    report = json.loads(report_path.read_text())
    # The pres / pplus / sab groups must have run, or zero violations means nothing.
    assert report["native_deck"]["deck_selection"]["not_reached"] == []
    counts = Counter(v["rule"] for v in report["violations"])
    return {r: n for r, n in counts.items() if r.startswith(CHECKED_PREFIXES)}


@pytest.mark.slow
@SHAPES
def test_native_runset_accepts_the_generic_cell(tmp_path, native_runset, extra):
    """Width omitted for the default cell (the acceptance bar of #10168); the
    folded one is the second check of the mask and contact changes."""
    assert _native_counts(tmp_path, extra, "generic") == {}


@pytest.mark.slow
def test_native_runset_still_flags_a_width_below_pres1(tmp_path, native_runset):
    """Negative control: an explicit 0.42um unit is drawn as asked, so the check
    above cannot pass vacuously -- ``PRES.1`` fires once per unit and nothing else."""
    counts = _native_counts(tmp_path, {"width_um": 0.42}, "narrow")
    assert set(counts) == {"PRES.1"}, counts
