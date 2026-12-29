"""The curated gf180mcu deck's low-sheet poly-resistor rules: `PRES.*` for a
`Pplus` body and `LRES.*` for an `Nplus` one (issue #11191).

The baseline is a 10um x 1um body with a 1um contacted head at each end, the
implant 0.3um past the whole bar. Each case changes it to break (or just meet)
one rule, and names the runset ids the curated deck reports and the ids the
PDK's own `pres.rb`/`lres.rb` report for the same stream. Every case runs once
per chapter: ``X`` in an expected id is the chapter under test, and the case's
doping is drawn on `Pplus` for `PRES` and on `Nplus` for `LRES`. The two decks
differ only where the curated deck reports more, as `drc_poly_res` lists; a
case whose native set is ``None`` is one the runset's implant-clipped selector
cannot see at all.

The native tier, `test_drc_gf180mcu_poly_res_low_sheet_native.py`, runs
`pres.rb` and `lres.rb` themselves on the same cases wherever a gf180mcuD
install and a standalone `klayout` >= 0.30.9 are present.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import list_deck_rules, run_drc

POLY2, COMP, PPLUS, NPLUS, CONTACT, METAL1, SAB, RESISTOR, RES_MK = (
    (30, 0),
    (22, 0),
    (31, 0),
    (32, 0),
    (33, 0),
    (34, 0),
    (49, 0),
    (62, 0),
    (110, 5),
)
#: runset chapter -> the layer its implant is drawn on.
CHAPTERS = (("PRES", "pplus"), ("LRES", "nplus"))
_IMPLANT_OF = dict(CHAPTERS)

_RUNSET_ID = {
    rule.id: rule.provenance.rule_id
    for rule in get_deck("gf180mcu")
    if rule.check == "poly_res" and rule.scope in _IMPLANT_OF
}
_LOW_SHEET_IDS = {
    f"{c}.{n}" for c, _ in CHAPTERS for n in "1 2 3 4 5 6 7 9a 9b".split()
}

# --------------------------------------------------------------------------- #
# Geometry (database units of 1nm)
# --------------------------------------------------------------------------- #

_BODY = (-1000, 0, 11000, 1000)
_SAB = (0, -280, 10000, 1280)
_RES_MK = (0, 0, 10000, 1000)
_IMPLANT = (-1300, -300, 11300, 1300)
_LEFT_CONTACT, _RIGHT_CONTACT = (-700, 390, -480, 610), (10480, 390, 10700, 610)
_LEFT_METAL, _RIGHT_METAL = (-760, 330, -420, 670), (10420, 330, 10760, 670)


def _resistor(implant, **changes):
    """``{layer: [box]}`` of the clean baseline, its doping on ``implant``
    (``pplus`` or ``nplus``), with the named layers replaced; ``doping=``
    replaces the doping boxes (``None`` for none)."""
    layers = {
        "poly": [_BODY],
        "sab": [_SAB],
        "res_mk": [_RES_MK],
        "pplus": [],
        "nplus": [],
        "contact": [_LEFT_CONTACT, _RIGHT_CONTACT],
        "metal1": [_LEFT_METAL, _RIGHT_METAL],
        "comp": [],
        "resistor": [],
    }
    layers[implant] = changes.pop("doping", [_IMPLANT]) or []
    assert set(changes) <= set(layers), changes
    return {**layers, **changes}


def _stacked(implant, dy):
    """Two baseline resistors, the second ``dy`` above the first."""
    return {
        name: boxes + [(x0, y0 + dy, x1, y1 + dy) for x0, y0, x1, y1 in boxes]
        for name, boxes in _resistor(implant).items()
    }


def _notched():
    """A 3um tall bar with a 0.3um wide, 2um deep notch cut into its lower
    edge, everything over it scaled to match: one polygon whose two notch
    walls are nearer than `X.2`'s 0.4um, which the runset's `isolated` (a
    space check between different polygons) does not report."""
    bar = kdb.Polygon(
        [
            kdb.Point(x, y)
            for x, y in (
                (-1000, 0),
                (5000, 0),
                (5000, 2000),
                (5300, 2000),
                (5300, 0),
                (11000, 0),
                (11000, 3000),
                (-1000, 3000),
            )
        ]
    )
    return {
        "poly": [bar],
        "sab": [(0, -280, 10000, 3280)],
        "res_mk": [(0, 0, 10000, 3000)],
        "doping": [(-1300, -300, 11300, 3300)],
    }


def _large_res_mk(gap):
    """The baseline plus a 130um x 130um RES_MK and a small one ``gap`` above."""
    return {
        "res_mk": [
            _RES_MK,
            (0, 30_000, 130_000, 160_000),
            (0, 160_000 + gap, 5000, 165_000 + gap),
        ]
    }


def _bare_bar(implant, doping):
    """Issue #11191's reproduction: a 10um x 1um bar, SAB and RES_MK over
    x = 2..8, one contact and Metal1 pad at each end, no heads, no Resistor,
    the doping on the chapter's layer (``None`` for none)."""
    return _resistor(
        implant,
        poly=[(0, 0, 10000, 1000)],
        sab=[(2000, -400, 8000, 1400)],
        res_mk=[(2000, 0, 8000, 1000)],
        contact=[(390, 390, 610, 610), (9390, 390, 9610, 610)],
        metal1=[(200, 200, 800, 800), (9200, 200, 9800, 800)],
        doping=doping,
    )


def _poly_space(sab):
    """The baseline with a bare poly strip 0.5um above it, under ``sab``."""
    return {"poly": [_BODY, (0, 1500, 10000, 2000)], "sab": [sab]}


#: name -> (changes to the baseline, as a dict or a function of the implant
#: layer; curated runset ids; ids `pres.rb`/`lres.rb` report, ``None`` for a
#: geometry their implant-clipped selector cannot see).
_CASES = {
    "clean": ({}, set(), set()),
    "width": ({"poly": [(-1000, 0, 11000, 700)]}, {"X.1"}, {"X.1"}),
    "width-clean": ({"poly": [(-1000, 0, 11000, 800)]}, set(), set()),
    "spacing": (lambda implant: _stacked(implant, 1300), {"X.2"}, {"X.2"}),
    "spacing-clean": (lambda implant: _stacked(implant, 1400), set(), set()),
    "spacing-notch": (_notched(), set(), set()),
    "comp-space": ({"comp": [(2000, 1500, 4000, 2500)]}, {"X.3"}, {"X.3"}),
    "comp-space-clean": ({"comp": [(2000, 1600, 4000, 2600)]}, set(), set()),
    "comp-overlap": ({"comp": [(2000, 500, 4000, 2500)]}, {"X.3"}, {"X.3"}),
    "poly-space": (_poly_space(_SAB), {"X.4"}, {"X.4"}),
    "poly-space-clean": (
        {"poly": [_BODY, (0, 1600, 10000, 2100)]},
        set(),
        set(),
    ),
    "poly-under-the-sab": (
        _poly_space((0, -280, 10000, 2280)),
        set(),
        set(),
    ),
    "implant-short": ({"doping": [(-1200, -300, 11200, 1300)]}, {"X.5"}, {"X.5"}),
    "implant-heads-bare": (
        {"doping": [(-300, -300, 10300, 1300)]},
        {"X.5"},
        {"X.5"},
    ),
    "sab-width": ({"sab": [(0, -200, 10000, 1200)]}, {"X.6"}, {"X.6"}),
    "sab-width-clean": ({"sab": [(0, -280, 10000, 1280)]}, set(), set()),
    "sab-ending-inside": (
        {"sab": [(500, -280, 9500, 1280)], "res_mk": [(500, 0, 9500, 1000)]},
        set(),
        set(),
    ),
    "contact-sab": (
        {"contact": [(-350, 390, -130, 610), _RIGHT_CONTACT]},
        {"X.7"},
        {"X.7"},
    ),
    "contact-sab-clean": (
        {"contact": [(-440, 390, -220, 610), _RIGHT_CONTACT]},
        set(),
        set(),
    ),
    "contact-on-sab": (
        {"contact": [(-100, 390, 120, 610), _RIGHT_CONTACT]},
        {"X.7"},
        {"X.7"},
    ),
    "res-mk-long": ({"res_mk": [(-500, 0, 10500, 1000)]}, {"X.9a"}, {"X.9a"}),
    "res-mk-narrow": ({"res_mk": [(0, 100, 10000, 900)]}, {"X.9a"}, {"X.9a"}),
    # `9b` reads RES_MK alone, so both chapters report it, as the runsets do.
    "res-mk-large": (
        _large_res_mk(10_000),
        {"PRES.9b", "LRES.9b"},
        {"PRES.9b", "LRES.9b"},
    ),
    "res-mk-large-clean": (_large_res_mk(25_000), set(), set()),
}

#: The issue's table and its heads-only row: doping boxes on the bare bar ->
#: (curated runset ids, native ids; ``None`` where the runset sees no body).
_BARE_BAR_ROWS = {
    "whole-bar": ([(-400, -400, 10400, 1400)], set(), set()),
    "heads-bare": ([(1500, -400, 8500, 1400)], {"X.5"}, {"X.5"}),
    "past-the-ends": ([(-100, -400, 10100, 1400)], {"X.5"}, {"X.5"}),
    "heads-only": (
        [(-400, -400, 1500, 1400), (8500, -400, 10400, 1400)],
        {"X.5", "X.9a"},
        None,
    ),
}

_LAYERS = {
    "poly": POLY2,
    "sab": SAB,
    "res_mk": RES_MK,
    "resistor": RESISTOR,
    "pplus": PPLUS,
    "nplus": NPLUS,
    "contact": CONTACT,
    "metal1": METAL1,
    "comp": COMP,
}


def _corners(box):
    x0, y0, x1, y1 = box
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


def _draw(cell, geometry):
    layout = cell.layout()
    scale = round(layout.dbu / 0.001)
    for name, shapes in geometry.items():
        for shape in shapes:
            shape_dbu = (
                shape
                if isinstance(shape, kdb.Polygon)
                else kdb.Polygon([kdb.Point(x, y) for x, y in _corners(shape)])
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


def _case_geometry(name, implant):
    changes = _CASES[name][0]
    return _resistor(implant, **(changes(implant) if callable(changes) else changes))


def _run(tmp_path, geometry, **kwargs):
    return run_drc(_write(tmp_path / "cell.gds", geometry, **kwargs), "gf180mcu")


def _low_sheet_counts(report):
    """``{runset id: count}`` of the curated report's `PRES.*`/`LRES.*`
    findings."""
    return {
        _RUNSET_ID[rule_id]: count
        for rule_id, count in report["rule_counts"].items()
        if rule_id in _RUNSET_ID
    }


def _checked(report):
    return {
        _RUNSET_ID[i] for i in report["coverage"]["rules_checked"] if i in _RUNSET_ID
    }


def _inapplicable(report):
    return {
        _RUNSET_ID[e["id"]]
        for e in report["coverage"]["inapplicable"]
        if e["id"] in _RUNSET_ID
    }


def _spell(ids, chapter):
    return {rule_id.replace("X", chapter) for rule_id in ids}


def _deck_ids(runset_ids):
    return {
        deck_id for deck_id, runset_id in _RUNSET_ID.items() if runset_id in runset_ids
    }


# --------------------------------------------------------------------------- #
# Curated deck
# --------------------------------------------------------------------------- #


def test_all_eighteen_runset_ids_are_transcribed():
    assert set(_RUNSET_ID.values()) == _LOW_SHEET_IDS
    assert not {
        i for i in get_unmodeled_rules("gf180mcu") if i.startswith(("PRES", "LRES"))
    }


def test_list_rules_reports_the_distances():
    rules = {
        r["id"]: r
        for r in list_deck_rules("gf180mcu")["rules"]
        if r["id"] in _RUNSET_ID
    }

    assert {r["check"] for r in rules.values()} == {"poly_res"}
    assert rules["pres.width.poly2.1"]["threshold_um"] == 0.8
    assert rules["lres.enclosing.nplus.poly2.1"]["threshold_um"] == 0.3
    assert rules["lres.space.res_mk.1"]["threshold_um"] == 20.0


@pytest.mark.parametrize("chapter", [c for c, _ in CHAPTERS])
@pytest.mark.parametrize("name", _CASES)
def test_curated_case(tmp_path, name, chapter):
    """The curated deck reports the case's ids, every one checked or
    inapplicable, and nothing from either chapter besides."""
    _, expected, _ = _CASES[name]
    implant = _IMPLANT_OF[chapter]

    report = _run(tmp_path, _case_geometry(name, implant))

    assert set(_low_sheet_counts(report)) == _spell(expected, chapter), report[
        "rule_counts"
    ]
    assert set(_RUNSET_ID.values()) <= _checked(report) | _inapplicable(report)


@pytest.mark.parametrize("chapter", [c for c, _ in CHAPTERS])
@pytest.mark.parametrize(
    "name", ["clean", "width", "implant-heads-bare", "res-mk-long"]
)
def test_a_case_adds_no_finding_outside_its_chapter(tmp_path, name, chapter):
    """The baseline is clean under the whole deck, and a violation adds its
    own rule alone: nothing from any other rule, of either chapter."""
    _, expected, _ = _CASES[name]

    report = _run(tmp_path, _case_geometry(name, _IMPLANT_OF[chapter]))

    assert set(report["rule_counts"]) == _deck_ids(_spell(expected, chapter)), report[
        "rule_counts"
    ]


@pytest.mark.parametrize("chapter", [c for c, _ in CHAPTERS])
@pytest.mark.parametrize("row", _BARE_BAR_ROWS)
def test_issue_table(tmp_path, row, chapter):
    """Issue #11191's 10 x 1um bar: the curated deck reports what the runset
    does on the rows it sees, from the body's own chapter alone, and the
    heads-only row the runset cannot see."""
    boxes, curated, _ = _BARE_BAR_ROWS[row]

    report = _run(tmp_path, _bare_bar(_IMPLANT_OF[chapter], boxes))

    assert set(_low_sheet_counts(report)) == _spell(curated, chapter), report[
        "rule_counts"
    ]


def test_an_undoped_body_is_reported_under_both_implant_rules(tmp_path):
    """A marked body no implant covers could be either class: neither
    chapter's implant rule is met, so both report it, and no other rule
    guesses a class for it."""
    report = _run(tmp_path, _bare_bar("pplus", None))

    assert _low_sheet_counts(report) == {"PRES.5": 1, "LRES.5": 1}
    assert report["status"] == "violations"
    # Every other body rule is inapplicable; only `9b`, which reads RES_MK,
    # is checked beside the two implant rules.
    assert _checked(report) == {"PRES.5", "LRES.5", "PRES.9b", "LRES.9b"}
    (finding,) = [
        v for v in report["violations"] if v["rule"] == _deck_ids({"PRES.5"}).pop()
    ]
    assert [finding["bbox"][side] for side in ("left", "bottom", "right", "top")] == [
        0,
        0,
        10000,
        1000,
    ]


def test_the_other_chapter_is_inapplicable_without_its_implant(tmp_path):
    """A `Pplus` body is the `PRES` chapter's alone: every `LRES.*` body rule
    is inapplicable, and `LRES.9b`, which reads `RES_MK` alone, is checked."""
    report = _run(tmp_path, _resistor("pplus"))

    assert _inapplicable(report) == {f"LRES.{n}" for n in "1 2 3 4 5 6 7 9a".split()}
    assert "LRES.9b" in _checked(report)


def test_a_body_the_doping_only_touches_is_undoped(tmp_path):
    """The chapter is chosen by the implant that overlaps the body, as the
    runset's `poly2.and(implant)` does: one merely abutting it selects nothing
    in either chapter, so the body reads as undoped."""
    report = _run(tmp_path, _resistor("pplus", doping=[(11000, -300, 12300, 1300)]))

    assert set(_low_sheet_counts(report)) == {"PRES.5", "LRES.5"}


def test_a_high_sheet_body_is_not_a_low_sheet_body(tmp_path):
    """The `HRES` baseline (a `Resistor` around a `Pplus` body, issue #11185)
    adds no `PRES.*`/`LRES.*` finding."""
    report = _run(tmp_path, _resistor("pplus", resistor=[(-1400, -400, 11400, 1400)]))

    assert _low_sheet_counts(report) == {}
    assert "hres.enclosing.pplus.contact.1" in report["coverage"]["rules_checked"]


def test_the_large_marker_rule_reads_res_mk_alone(tmp_path):
    """`X.9b` is every chapter's: one bad `RES_MK` pair is reported under
    `HRES.12b`, `PRES.9b` and `LRES.9b`, as the three runsets each emit it."""
    report = _run(tmp_path, _resistor("pplus", **_large_res_mk(10_000)))

    assert _low_sheet_counts(report) == {"PRES.9b": 1, "LRES.9b": 1}
    assert report["rule_counts"]["hres.space.res_mk.1"] == 1


def test_a_resistor_marked_body_is_the_high_sheet_chapters_alone(tmp_path):
    """`lres.rb` does not exclude `Resistor`-marked bodies; here the marker
    routes a body to `HRES` whatever implant it carries, so this `Nplus` one
    reports its missing `Pplus` there and nothing under `LRES.*`."""
    report = _run(tmp_path, _resistor("nplus", resistor=[(-1400, -400, 11400, 1400)]))

    assert _low_sheet_counts(report) == {}
    assert report["rule_counts"]["hres.enclosing.pplus.contact.1"] == 2


def test_contacts_on_other_structures_are_not_reported(tmp_path):
    """A contacted poly line with no marker and a contacted COMP, both under
    the implant, are no business of `PRES.7`."""
    geometry = _resistor("pplus")
    geometry["poly"] += [(0, 3000, 4000, 3500)]
    geometry["comp"] = [(0, 5000, 2000, 6000)]
    geometry["contact"] += [(100, 3140, 320, 3360), (500, 5400, 720, 5620)]

    assert _low_sheet_counts(_run(tmp_path, geometry)) == {}


def test_a_body_without_the_marker_is_no_resistor(tmp_path):
    """No `RES_MK`: nothing is selected, so every body rule is inapplicable
    for an empty selection, and the four rules reporting on `RES_MK` for
    absent geometry."""
    report = _run(tmp_path, _resistor("pplus", res_mk=[]))

    assert _low_sheet_counts(report) == {}
    assert _inapplicable(report) == _LOW_SHEET_IDS
    reasons = {
        _RUNSET_ID[e["id"]]: e["reason"]
        for e in report["coverage"]["inapplicable"]
        if e["id"] in _RUNSET_ID
    }
    absent = {
        rule_id
        for rule_id, reason in reasons.items()
        if reason == "no_applicable_geometry"
    }
    assert absent == {"PRES.9a", "PRES.9b", "LRES.9a", "LRES.9b"}
    assert set(reasons.values()) == {
        "no_applicable_geometry",
        "inapplicable_empty_checked_region",
    }


def test_selection_is_the_same_on_a_coarser_database_unit(tmp_path):
    clean = _run(tmp_path, _resistor("nplus"), dbu=0.005)
    bare = _run(tmp_path, _bare_bar("nplus", None), dbu=0.005)

    assert _low_sheet_counts(clean) == {}
    assert _low_sheet_counts(bare) == {"PRES.5": 1, "LRES.5": 1}
