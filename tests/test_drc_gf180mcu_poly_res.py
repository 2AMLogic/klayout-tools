"""The curated gf180mcu deck's high-sheet poly-resistor rules (`HRES.*`,
issue #11185). The low-sheet `PRES.*`/`LRES.*` chapters have their own file,
`test_drc_gf180mcu_poly_res_low_sheet.py` (issue #11191).

The baseline is one 4um x 1um high-sheet body with a `Pplus` head at each end,
shaped like the foundry's `ppolyf_u_high_Rs` cell. Each case changes it to
break (or just meet) one rule, and names the runset ids the curated deck
reports and the ids the PDK's own `hres.rb` reports for the same stream. The
two differ only where the curated deck reports more, as `drc_poly_res` lists.

The native tier runs `hres.rb` itself wherever a gf180mcuD install and a
standalone `klayout` >= 0.30.9 are present, and is skipped elsewhere like the
repo's other real-binary tiers (CI downloads no PDK).
"""

from __future__ import annotations

import re
import shutil
import subprocess

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_poly_res import PolyResSpec, run_poly_res_check
from klayout_tools.pdk_native_drc import native_drc_main_script

POLY2, COMP, PPLUS, CONTACT, METAL1, SAB, RESISTOR, RES_MK = (
    (30, 0),
    (22, 0),
    (31, 0),
    (33, 0),
    (34, 0),
    (49, 0),
    (62, 0),
    (110, 5),
)

_RUNSET_ID = {
    rule.id: rule.provenance.rule_id
    for rule in get_deck("gf180mcu")
    if rule.check == "poly_res" and rule.scope == "HRES"
}
_HRES_IDS = {f"HRES.{n}" for n in "1 2 3 4 5 6 7 8 9 10 12a 12b".split()}

# --------------------------------------------------------------------------- #
# Geometry (database units of 1nm)
# --------------------------------------------------------------------------- #

_LEFT_PPLUS = (-1060, -200, 0, 1200)
_RIGHT_PPLUS = (4000, -200, 5060, 1200)
_LEFT_CONTACT = (-540, 390, -320, 610)
_RIGHT_CONTACT = (4320, 390, 4540, 610)
_SAB_BOX = (-100, -280, 4100, 1280)
# Outside the body: each only touches it at a corner of the Pplus-SAB overlap.
_TOUCHING_PPLUS = [(-1060, 1000, 0, 1200), (4000, 1000, 5060, 1200)]


def _resistor(**changes):
    """``{layer: [box or polygon points]}`` of the clean baseline resistor,
    with the named layers replaced."""
    layers = {
        "poly": [(-860, 0, 4860, 1000)],
        "sab": [_SAB_BOX],
        "res_mk": [(0, 0, 4000, 1000)],
        "resistor": [(-1260, -400, 5260, 1400)],
        "pplus": [_LEFT_PPLUS, _RIGHT_PPLUS],
        "contact": [_LEFT_CONTACT, _RIGHT_CONTACT],
        "metal1": [(-600, 330, -260, 670), (4260, 330, 4600, 670)],
        "comp": [],
    }
    assert set(changes) <= set(layers), changes
    return {**layers, **changes}


def _stacked(dy):
    """Two baseline resistors, the second ``dy`` above the first."""
    one = _resistor()
    return {
        name: boxes + [(x0, y0 + dy, x1, y1 + dy) for x0, y0, x1, y1 in boxes]
        for name, boxes in one.items()
    }


def _ganged(gap):
    """Two bars ``gap`` apart sharing one SAB, Resistor and head Pplus."""
    dy = 1000 + gap
    bars = _stacked(dy)
    bars["sab"] = [(-100, -280, 4100, 1280 + dy)]
    bars["resistor"] = [(-1260, -400, 5260, 1400 + dy)]
    bars["pplus"] = [(-1060, -200, 0, 1200 + dy), (4000, -200, 5060, 1200 + dy)]
    return bars


def _narrow(width):
    """The baseline at Poly2 width ``width``."""
    mid = width // 2
    return _resistor(
        poly=[(-860, 0, 4860, width)],
        sab=[(-100, -280, 4100, width + 280)],
        res_mk=[(0, 0, 4000, width)],
        resistor=[(-1260, -400, 5260, width + 400)],
        pplus=[(-1060, -200, 0, width + 200), (4000, -200, 5060, width + 200)],
        contact=[
            (-540, mid - 110, -320, mid + 110),
            (4320, mid - 110, 4540, mid + 110),
        ],
        metal1=[(-600, mid - 170, -260, mid + 170), (4260, mid - 170, 4600, mid + 170)],
    )


def _large_res_mk(gap):
    """The baseline plus a 130um x 130um RES_MK and a small one ``gap`` above."""
    base = _resistor()
    base["res_mk"] += [
        (0, 30_000, 130_000, 160_000),
        (0, 160_000 + gap, 5_000, 165_000 + gap),
    ]
    return base


def _polygon(points):
    return kdb.Polygon([kdb.Point(x, y) for x, y in points])


def _holed_sab():
    sab = _polygon([(-100, -280), (-100, 1280), (4100, 1280), (4100, -280)])
    sab.insert_hole([kdb.Point(x, y) for x, y in _corners((1000, 300, 1500, 700))])
    return _resistor(sab=[sab])


def _corners(box):
    x0, y0, x1, y1 = box
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


#: name -> (geometry, curated runset ids, ids `hres.rb` reports; ``None`` for
#: a geometry its ``Pplus``-reading selector cannot see).
_CASES = {
    "clean": (_resistor(), set(), set()),
    "hres1": (_stacked(2100), {"HRES.1"}, {"HRES.1"}),
    "hres1-clean": (_stacked(2200), set(), set()),
    "hres2": (_narrow(900), {"HRES.2"}, {"HRES.2"}),
    "hres2-clean": (_narrow(1000), set(), set()),
    "hres3": (_ganged(300), {"HRES.3"}, {"HRES.3"}),
    "hres3-clean": (_ganged(400), set(), set()),
    "hres4": (
        _resistor(resistor=[(-1260, -400, 5260, 1300)]),
        {"HRES.4"},
        {"HRES.4"},
    ),
    "hres5": (
        _resistor(poly=[(-860, 0, 4860, 1000), (-1260, 1600, 0, 2000)]),
        {"HRES.5"},
        {"HRES.5"},
    ),
    "hres5-clean": (
        _resistor(poly=[(-860, 0, 4860, 1000), (-1260, 1700, 0, 2100)]),
        set(),
        set(),
    ),
    "hres6": (_resistor(comp=[(0, 1600, 1000, 2200)]), {"HRES.6"}, {"HRES.6"}),
    "hres6-overlap": (
        _resistor(comp=[(0, 1200, 1000, 2200)]),
        {"HRES.6"},
        {"HRES.6"},
    ),
    "hres6-clean": (_resistor(comp=[(0, 1700, 1000, 2300)]), set(), set()),
    "hres7": (
        _resistor(pplus=[(-640, -200, 0, 1200), _RIGHT_PPLUS]),
        {"HRES.7"},
        {"HRES.7"},
    ),
    "hres7-clean": (
        _resistor(pplus=[(-740, -200, 0, 1200), _RIGHT_PPLUS]),
        set(),
        set(),
    ),
    "hres7-no-pplus": (
        _resistor(pplus=[]),
        {"HRES.7", "HRES.10", "HRES.12a"},
        None,
    ),
    "hres7-one-bare-head": (
        _resistor(pplus=[_RIGHT_PPLUS]),
        {"HRES.7", "HRES.10", "HRES.12a"},
        {"HRES.12a"},
    ),
    "hres8": (
        _resistor(contact=[(-520, 390, -300, 610), _RIGHT_CONTACT]),
        {"HRES.8"},
        {"HRES.8"},
    ),
    "hres9": (_resistor(sab=[(-100, -200, 4100, 1200)]), {"HRES.9"}, {"HRES.9"}),
    "hres9-partial-width": (
        _resistor(sab=[(-100, -280, 4100, 600)]),
        # The long `SAB` edge inside the body has `Pplus` at its ends only.
        {"HRES.9", "HRES.10", "HRES.12a"},
        {"HRES.9", "HRES.12a"},
    ),
    "hres9-hole": (_holed_sab(), {"HRES.9", "HRES.10"}, {"HRES.9"}),
    "hres10-long": (
        _resistor(
            sab=[(-200, -280, 4100, 1280)],
            contact=[(-660, 390, -440, 610), _RIGHT_CONTACT],
            metal1=[(-720, 330, -380, 670), (4260, 330, 4600, 670)],
        ),
        {"HRES.10"},
        {"HRES.10"},
    ),
    "hres10-short": (
        _resistor(sab=[(-50, -280, 4100, 1280)]),
        {"HRES.10"},
        {"HRES.10"},
    ),
    "hres10-abutting": (
        _resistor(sab=[(0, -280, 4100, 1280)]),
        {"HRES.10"},
        {"HRES.10"},
    ),
    "hres10-implant-outside-body": (
        _resistor(pplus=_TOUCHING_PPLUS),
        {"HRES.7", "HRES.10", "HRES.12a"},
        {"HRES.12a"},
    ),
    "hres10-half-covered": (
        _resistor(pplus=[(-1060, -200, 0, 900), _RIGHT_PPLUS]),
        {"HRES.10", "HRES.12a"},
        {"HRES.12a"},
    ),
    "hres12a": (
        _resistor(res_mk=[(200, 0, 4000, 1000)]),
        {"HRES.12a"},
        {"HRES.12a"},
    ),
    "hres12b": (_large_res_mk(10_000), {"HRES.12b"}, {"HRES.12b"}),
    "hres12b-clean": (_large_res_mk(25_000), set(), set()),
}

_LAYERS = {
    "poly": POLY2,
    "sab": SAB,
    "res_mk": RES_MK,
    "resistor": RESISTOR,
    "pplus": PPLUS,
    "contact": CONTACT,
    "metal1": METAL1,
    "comp": COMP,
}


def _draw(cell, geometry):
    layout = cell.layout()
    scale = round(layout.dbu / 0.001)
    for name, shapes in geometry.items():
        for shape in shapes:
            shape_dbu = (
                shape if isinstance(shape, kdb.Polygon) else _polygon(_corners(shape))
            )
            region = kdb.Region(shape_dbu)
            if scale != 1:
                region = region.scaled_and_snapped(0, 1, scale, 0, 1, scale)
            cell.shapes(layout.layer(*_LAYERS[name])).insert(region)


def _write(path, geometry, dbu=0.001):
    layout = kdb.Layout()
    layout.dbu = dbu
    _draw(layout.create_cell("TOP"), geometry)
    layout.write(str(path))
    return str(path)


def _hres_counts(report):
    """``{runset id: count}`` of the curated report's `HRES.*` findings."""
    return {
        _RUNSET_ID[rule_id]: count
        for rule_id, count in report["rule_counts"].items()
        if rule_id in _RUNSET_ID
    }


def _run(tmp_path, geometry, **kwargs):
    return run_drc(_write(tmp_path / "cell.gds", geometry, **kwargs), "gf180mcu")


# --------------------------------------------------------------------------- #
# Curated deck
# --------------------------------------------------------------------------- #


def test_all_twelve_runset_ids_are_transcribed():
    assert set(_RUNSET_ID.values()) == _HRES_IDS
    assert not {i for i in get_unmodeled_rules("gf180mcu") if i.startswith("HRES")}


def test_list_rules_reports_the_distances():
    rules = {
        r["id"]: r
        for r in list_deck_rules("gf180mcu")["rules"]
        if r["id"] in _RUNSET_ID
    }

    assert {r["check"] for r in rules.values()} == {"poly_res"}
    assert rules["hres.enclosing.pplus.contact.1"]["threshold_um"] == 0.2
    assert rules["hres.space.res_mk.1"]["threshold_um"] == 20.0


@pytest.mark.parametrize("name", _CASES)
def test_curated_case(tmp_path, name):
    geometry, expected, _ = _CASES[name]

    report = _run(tmp_path, geometry)

    assert set(_hres_counts(report)) == expected, report["rule_counts"]


@pytest.mark.parametrize("name", ["clean", "hres7-clean", "hres10-long"])
def test_baseline_checks_every_rule_and_adds_no_other_finding(tmp_path, name):
    """The baseline is clean under the whole deck, not only `HRES.*`."""
    report = _run(tmp_path, _CASES[name][0])

    checked = set(report["coverage"]["rules_checked"])
    assert set(_RUNSET_ID) <= checked
    assert set(report["rule_counts"]) <= set(_RUNSET_ID), report["rule_counts"]


def test_issue_reproduction_reports_both_bare_heads(tmp_path):
    """A high-sheet body with no Pplus anywhere in the stream (no 31/0 layer
    at all) reports `HRES.7` on each head contact."""
    report = _run(tmp_path, _resistor(pplus=[]))

    assert _hres_counts(report) == {"HRES.7": 2, "HRES.10": 2, "HRES.12a": 1}
    assert report["status"] == "violations"
    checked = {_RUNSET_ID.get(i) for i in report["coverage"]["rules_checked"]}
    assert _HRES_IDS <= checked
    boxes = sorted(
        (v["bbox"]["left"], v["bbox"]["right"])
        for v in report["violations"]
        if v["rule"] == "hres.enclosing.pplus.contact.1"
    )
    assert boxes == [(-540, -320), (4320, 4540)]


@pytest.mark.parametrize(
    "pplus, expected",
    [
        ([_LEFT_PPLUS, _RIGHT_PPLUS], []),
        (_TOUCHING_PPLUS, [(-101, 0, -99, 1000), (4099, 0, 4101, 1000)]),
        ([(-1060, -200, 0, 900), _RIGHT_PPLUS], [(-101, 900, -99, 1000)]),
    ],
    ids=["covered", "touching-at-a-point", "half-covered"],
)
def test_overlap_hides_only_the_sab_edge_it_runs_along(tmp_path, pplus, expected):
    """`HRES.10` measures `Pplus` coverage along the in-body `SAB` edge: an
    overlap touching it at one end, outside the body, hides none of it."""
    report = _run(tmp_path, _resistor(pplus=pplus))

    boxes = sorted(
        tuple(v["bbox"][side] for side in ("left", "bottom", "right", "top"))
        for v in report["violations"]
        if v["rule"] == "hres.overlap.pplus.sab.1"
    )
    assert boxes == expected


def test_contacts_on_other_structures_are_not_reported(tmp_path):
    """A contacted poly line with no marker and a contacted COMP, both without
    Pplus, are no business of `HRES.7`/`HRES.8`."""
    geometry = _resistor()
    geometry["poly"] += [(0, 3000, 4000, 3500)]
    geometry["comp"] = [(0, 5000, 2000, 6000)]
    geometry["contact"] += [(100, 3140, 320, 3360), (500, 5400, 720, 5620)]

    assert _hres_counts(_run(tmp_path, geometry)) == {}


def test_high_sheet_and_transistor_contact_rules_run_together(tmp_path):
    geometry = _resistor(pplus=[])
    # A separate transistor has a 0.14 um gap between contact and gate.
    geometry["comp"] = [(0, 5000, 1800, 6000)]
    geometry["poly"] += [(500, 4700, 1000, 6300)]
    geometry["contact"] += [(140, 5390, 360, 5610)]

    report = _run(tmp_path, geometry)
    assert _hres_counts(report)["HRES.7"] == 2
    assert report["rule_counts"]["contact.separation.poly2.1"] == 1  # CO.7


def test_a_body_without_the_resistor_marker_is_not_high_sheet(tmp_path):
    report = _run(tmp_path, _resistor(resistor=[], pplus=[]))

    assert _hres_counts(report) == {}
    inapplicable = {
        _RUNSET_ID[entry["id"]]
        for entry in report["coverage"]["inapplicable"]
        if entry["id"] in _RUNSET_ID
    }
    # `HRES.12b` reads RES_MK alone, so it still applies.
    assert inapplicable == _HRES_IDS - {"HRES.12b"}


def test_selection_is_the_same_on_a_coarser_database_unit(tmp_path):
    clean = _run(tmp_path, _resistor(), dbu=0.005)
    bare = _run(tmp_path, _resistor(pplus=[]), dbu=0.005)

    assert _hres_counts(clean) == {}
    assert _hres_counts(bare) == {"HRES.7": 2, "HRES.10": 2, "HRES.12a": 1}


def test_spec_rejects_an_unknown_statement_and_a_negative_distance():
    spec = next(r for r in get_deck("gf180mcu") if r.check == "poly_res").region_spec
    fields = {
        name: getattr(spec, name)
        for name in "poly2 sab res_mk resistor pplus nplus comp contact".split()
    }

    with pytest.raises(ValueError, match="unknown poly_res statement"):
        PolyResSpec(statement="HRES.11", distance_um=1.0, **fields)
    with pytest.raises(ValueError, match="distance_um"):
        PolyResSpec(statement="HRES.1", distance_um=-0.1, **fields)


def test_a_poly_res_rule_without_its_spec_is_refused():
    rule = next(r for r in get_deck("gf180mcu") if r.check != "poly_res")

    with pytest.raises(DrcError, match="requires region_spec"):
        run_poly_res_check(rule, None, [], {})


# --------------------------------------------------------------------------- #
# Native tier: the runset's own `hres.rb` (real klayout binary)
# --------------------------------------------------------------------------- #


def _klayout_version():
    exe = shutil.which("klayout")
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [exe, "-v"], capture_output=True, text=True, timeout=30
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", out or "")
    return tuple(int(part) for part in match.groups()) if match else None


@pytest.fixture(scope="module")
def native():
    try:
        script = native_drc_main_script(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        script = None
    version = _klayout_version()
    if not script or not version or version < (0, 30, 9):
        pytest.skip("needs klayout >= 0.30.9 and a gf180mcuD native DRC deck")
    return script


@pytest.mark.parametrize(
    "name", [name for name, case in _CASES.items() if case[2] is not None]
)
def test_native_hres_deck_agrees(tmp_path, native, name):
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    geometry, _, expected = _CASES[name]
    report = run_drc_klayout_engine(
        _write(tmp_path / "cell.gds", geometry),
        native["deck_file"],
        deck_vars={
            **native["deck_vars"],
            "threads": "2",
            "run_mode": "deep",
            "decks": "hres",
        },
        min_klayout_version=native["min_klayout_version"],
        deck_name="gf180mcu-native",
    )

    assert set(report["rule_counts"]) == expected
    assert _HRES_IDS <= set(report["coverage"]["rule_categories"])
