"""gf180mcu CO.7, the COMP contact to gate Poly2 spacing (issue #11308).

``rule_decks/contact.rb`` checks ``contact.and(comp).not(otp_mk).separation(
tgate.not(otp_mk), 0.15.um, euclidian)`` with ``tgate = poly2_drawn.and(
comp).not(res_mk)``. Both operands are boolean combinations of drawn layers,
so ``contact.separation.poly2.1`` carries a ``DerivedLayer`` on each side:
``derived_layer`` for the contact and the ``other_derived_layer`` engine
field for the gate. Until this issue the curated deck listed ``CO.7`` as
unmodeled and passed a source/drain contact 0.14 um from its own gate.

The single-transistor fixture is the issue's: COMP 1.8 x 1.0 um, a 0.5 um
Poly2 gate stripe crossing it, one 0.22 um contact under a Metal1 strap
0.5 um from the COMP edge, Nplus over the COMP. Only the ``CO.*`` family is
asserted on it: the fixture draws no tap, so both decks report unrelated
rules as well.
"""

from __future__ import annotations

import json

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import DerivedLayer, DrcRule, get_deck, get_unmodeled_rules
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.gen import generate
from test_drc_gf180mcu_cut_containment import (
    COMP,
    CONTACT,
    M1,
    POLY2,
    SRAMCORE,
    _hits,
    _layout,
    _synthetic_deck,
)

CO7 = "contact.separation.poly2.1"
NPLUS = (32, 0)
RES_MK, OTP_MK = (110, 5), (173, 5)
GATE = (POLY2, (500, -300, 1000, 1300))

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _device(contact_x0, *extra):
    """The issue's transistor, the contact's left edge at ``contact_x0`` nm:
    140 is 0.14 um from the gate's near edge at 500."""
    shapes = [
        (COMP, (0, 0, 1800, 1000)),
        GATE,
        (NPLUS, (-300, -300, 2100, 1300)),
        (CONTACT, (contact_x0, 390, contact_x0 + 220, 610)),
        (M1, (contact_x0 - 90, 250, contact_x0 + 310, 750)),
    ]
    return shapes + list(extra)


def _report(tmp_path, shapes, child=None):
    path = _layout(tmp_path, "co7.gds", shapes, child=child)
    return run_drc(path, "gf180mcu")


def _co7(tmp_path, shapes):
    return len(_hits(_report(tmp_path, shapes), CO7))


def _co_family(tmp_path, shapes):
    """``{rule id: hits}`` over the contact rules the deck runs."""
    report = _report(tmp_path, shapes)
    return {
        rule_id: len(_hits(report, rule_id))
        for rule_id in report["rule_counts"]
        if rule_id.startswith("contact.") or rule_id.endswith(".contact.1")
    }


# --- the rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("contact_x0", "expected"),
    [(140, 1), (130, 0), (100, 0)],
    ids=("140", "150", "180"),
)
def test_co7_threshold_is_0_15_um(tmp_path, contact_x0, expected):
    """The issue's table: 0.14 um from the gate reports ``CO.7``; exactly
    0.15 um, and 0.18 um, report no ``CO.*`` rule."""
    assert _co_family(tmp_path, _device(contact_x0)) == ({CO7: 1} if expected else {})


@pytest.mark.parametrize("dbu", [0.012, 0.001], ids=["12 nm grid", "1 nm grid"])
@pytest.mark.parametrize(("gap_nm", "expected"), [(144, 1), (156, 0)])
def test_co7_threshold_on_a_coarse_grid(tmp_path, dbu, gap_nm, expected):
    # The 150 nm threshold is 12.5 units on a 12 nm grid. The runset rounds
    # it to 13 units, so a 12-unit gap fails and a 13-unit gap passes.
    gate_x = 360 + gap_nm
    shapes = [
        (COMP, (0, 0, 1800, 996)),
        (POLY2, (gate_x, -300, 996, 1296)),
        (CONTACT, (132, 384, 360, 612)),
    ]
    path = _layout(tmp_path, "co7-grid.gds", shapes, dbu=dbu)
    report = run_drc(path, "gf180mcu", rules=[CO7])
    assert CO7 in report["coverage"]["rules_checked"]
    assert len(_hits(report, CO7)) == expected


@pytest.mark.parametrize(
    ("gate_top", "expected"),
    [(250, 0), (340, 2)],  # corner to corner: 140 x 140 = 198; 140 x 50 = 148.6
    ids=("198 nm clean", "148.6 nm violates"),
)
def test_co7_measures_euclidean(tmp_path, gate_top, expected):
    """``separation(..., euclidian)``: beside the gate's end the contact is
    held to the corner distance, not to the x gap of 140 nm alone."""
    shapes = [
        (POLY2, (500, -300, 1000, gate_top)) if s is GATE else s for s in _device(140)
    ]
    assert _co7(tmp_path, shapes) == expected


def test_co7_is_orientation_free(tmp_path):
    """A vertical gate crossing a horizontal COMP: a contact 0.14 um above it
    is the same defect."""
    shapes = [
        (COMP, (0, 0, 1000, 1800)),
        (POLY2, (-300, 500, 1300, 1000)),
        (NPLUS, (-300, -300, 1300, 2100)),
        (CONTACT, (390, 140, 610, 360)),
        (M1, (250, 50, 750, 450)),
    ]
    assert _co7(tmp_path, shapes) == 1


@pytest.mark.parametrize(
    "poly_bottom", [740, 700], ids=("130 nm away", "abutting COMP")
)
def test_co7_ignores_poly2_that_is_not_over_comp(tmp_path, poly_bottom):
    """The gate operand is ``poly2.and(comp)``: Poly2 off the COMP, even
    abutting it, is field poly and is never measured. Drawn ``poly2 -
    res_mk`` would have flagged both. COMP stops at y = 700 here, so the
    contact's 90 nm enclosure still clears CO.4's 70."""
    shapes = [
        (COMP, (0, 300, 1800, 700)),
        (NPLUS, (-300, -300, 2100, 1300)),
        (CONTACT, (140, 390, 360, 610)),
        (M1, (50, 250, 450, 750)),
        (POLY2, (140, poly_bottom, 360, 1000)),
    ]
    assert _co7(tmp_path, shapes) == 0


def test_co7_ignores_a_res_mk_body(tmp_path):
    """``tgate`` drops Poly2 over COMP marked ``RES_MK``: a resistor body's
    poly is not a gate."""
    assert _co7(tmp_path, _device(140, (RES_MK, (400, -400, 1100, 1400)))) == 0


def test_co7_res_mk_is_a_clip_not_a_whole_shape_selection(tmp_path):
    """``.not(res_mk)`` is a boolean clip: a gate only partly marked keeps
    its unmarked part, and a contact beside that part is still measured."""
    contact = [(CONTACT, (140, 800, 360, 1020)), (M1, (50, 660, 450, 1160))]
    device = [s for s in _device(140) if s[0] not in (CONTACT, M1)] + contact
    assert _co7(tmp_path, device + [(RES_MK, (400, -400, 1100, 700))]) == 1
    assert _co7(tmp_path, device + [(RES_MK, (400, -400, 1100, 1400))]) == 0


@pytest.mark.parametrize(
    "marker_box",
    [(100, 350, 400, 650), (450, -350, 1050, 1350)],
    ids=("over the contact", "over the gate"),
)
def test_co7_keeps_the_otp_mk_exclusion_on_both_operands(tmp_path, marker_box):
    """``O.CO.7`` covers the OTP marks; ``CO.7`` excludes them on both sides."""
    assert _co7(tmp_path, _device(140, (OTP_MK, marker_box))) == 0


def test_co7_otp_mk_is_a_clip(tmp_path):
    """An ``otp_mk`` over the contact's right 120 nm leaves its left 100 nm,
    now 0.26 um from the gate; the unmarked control fires."""
    assert _co7(tmp_path, _device(140, (OTP_MK, (260, 350, 400, 650)))) == 0
    assert _co7(tmp_path, _device(140)) == 1


def test_co7_subject_is_the_comp_contact_only(tmp_path):
    """A contact on field Poly2, 0.05 um from a gate's end, is a poly
    contact: ``contact.and(comp)`` never selects it."""
    shapes = [
        (COMP, (0, 0, 1800, 1000)),
        GATE,
        (POLY2, (400, 1300, 1500, 2000)),
        (CONTACT, (600, 1350, 820, 1570)),
        (M1, (550, 1300, 870, 1620)),
    ]
    assert _co7(tmp_path, shapes) == 0


def test_co7_has_no_sramcore_exclusion(tmp_path):
    """CO.3/CO.4 measure ``contact.not(sramcore)``; CO.7 has no such term."""
    report = _report(tmp_path, _device(140, (SRAMCORE, (-1000, -1000, 3000, 3000))))
    assert len(_hits(report, CO7)) == 1
    assert not _hits(report, "comp.enclosing.contact.1")


def test_co7_reads_shapes_drawn_in_a_child_cell(tmp_path):
    report = _report(tmp_path, _device(140), child=({POLY2, CONTACT, COMP}, (0, 0)))
    (hit,) = _hits(report, CO7)
    assert hit["source_cell"] == "SUB"


@pytest.mark.parametrize(
    "absent", [CONTACT, COMP, POLY2], ids=("contact", "comp", "poly2")
)
def test_co7_is_inapplicable_without_an_operand(tmp_path, absent):
    """Each operand's inputs are the rule's own: with one absent the rule
    cannot report and is graded inapplicable, not checked."""
    report = _report(tmp_path, [s for s in _device(140) if s[0] != absent])
    assert not _hits(report, CO7)
    assert CO7 in report["coverage"]["rules_skipped"]
    assert {"id": CO7, "reason": "no_applicable_geometry"} in report["coverage"][
        "inapplicable"
    ]
    assert CO7 not in report["coverage"]["rules_checked"]
    assert report["coverage"]["drm_rule_ids"][CO7] == "CO.7"


@pytest.mark.parametrize("kept", [RES_MK, OTP_MK], ids=("res_mk", "otp_mk"))
def test_co7_subtraction_layers_never_skip_it(tmp_path, kept):
    """``res_mk``/``otp_mk`` only carve the operands: absent they carve
    nothing, and present-but-elsewhere they change nothing."""
    far = (kept, (3000, 3000, 3100, 3100))
    assert _co7(tmp_path, _device(140, far)) == 1
    report = _report(tmp_path, _device(140, far))
    assert f"{kept[0]}/{kept[1]}" in report["coverage"]["layers_checked"]


def test_co7_is_listed_with_its_provenance_and_leaves_the_unmodeled_list():
    assert "CO.7" not in get_unmodeled_rules("gf180mcu")
    assert "O.CO.7" in get_unmodeled_rules("gf180mcu")
    (rule,) = [r for r in get_deck("gf180mcu") if r.id == CO7]
    assert (rule.check, rule.threshold_dbu, rule.scope) == (
        "separation",
        150,
        "7.12 Contact",
    )
    assert rule.provenance.rule_id == "CO.7"
    assert rule.provenance.source_path.endswith("rule_decks/contact.rb")
    assert rule.other_layer is None
    (listed,) = [r for r in list_deck_rules("gf180mcu")["rules"] if r["id"] == CO7]
    assert listed["threshold_um"] == 0.15
    assert listed["derived_layer"]["subtract"] == ["173/5"]
    assert listed["other_derived_layer"] == {
        "mode": "sized_intersection",
        "base": "30/0",
        "intersect_with": "22/0",
        "sized_by_um": 0.0,
        "subtract": ["110/5", "173/5"],
    }


# --- generated geometry -----------------------------------------------------


@pytest.fixture()
def gf180mcu_root(tmp_path):
    return make_install(tmp_path / "pdk_install", "gf180mcuD", assets=())


@pytest.mark.parametrize(
    ("generator", "params"),
    [
        ("mos_array", {}),
        ("mos_array", {"rows": 2, "cols": 3, "dummy": 1, "flavor": "pfet"}),
        ("diff_pair", {"splits": 1}),
    ],
    ids=("mos_array default", "mos_array pfet array", "diff_pair"),
)
def test_generated_devices_clear_co7(tmp_path, gf180mcu_root, generator, params):
    """``_PDK_CONTACT_GATE_EXTRA_OFFSET_UM`` spaces every S/D contact 0.18 um
    from its gate; the rule must run on that geometry and find nothing."""
    output = tmp_path / f"{generator}.gds"
    generate(
        {
            "generator": generator,
            "pdk": {"variant": "gf180mcuD", "root": str(gf180mcu_root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    report = run_drc(str(output), "gf180mcu")
    assert not _hits(report, CO7), report["rule_counts"]
    assert CO7 in report["coverage"]["rules_checked"]


# --- engine contract of `other_derived_layer` / `DerivedLayer.subtract` -----


def _and(base, other, subtract=()):
    return DerivedLayer(
        base=base, sized_by_um=0.0, intersect_with=other, subtract=subtract
    )


def _two_region_rule(**overrides):
    fields = dict(
        id="syn.sep.1",
        description="synthetic",
        layer=(1, 0),
        check="separation",
        threshold_dbu=100,
        derived_layer=_and((2, 0), (1, 0)),
        other_derived_layer=_and((3, 0), (2, 0), ((4, 0),)),
    )
    fields.update(overrides)
    return DrcRule(**fields)


def _synthetic_hits(tmp_path, shapes):
    report = run_drc(_layout(tmp_path, "syn.gds", shapes), "synthetic")
    return len(_hits(report, "syn.sep.1"))


_L2 = ((2, 0), (-100, -100, 1500, 1100))  # the context both operands are clipped to
_SUBJECT = ((1, 0), (0, 0, 100, 1000))


def test_other_derived_layer_measures_region_against_region(tmp_path, monkeypatch):
    """Layer 1 is checked only where it lies on layer 2; layer 3 is measured
    only where it lies on layer 2 and off layer 4."""
    _synthetic_deck(monkeypatch, [_two_region_rule()])
    assert (
        _synthetic_hits(tmp_path, [_SUBJECT, _L2, ((3, 0), (300, 0, 400, 1000))]) == 0
    )
    close = [_SUBJECT, _L2, ((3, 0), (180, 0, 280, 1000))]  # 80 nm away (< 100)
    assert _synthetic_hits(tmp_path, close) == 1
    off_context = close + [((3, 0), (0, 0, 80, 1000))]  # over the subject, off layer 2
    off_context += [((1, 0), (1600, 0, 1700, 1000)), ((3, 0), (1720, 0, 1820, 1000))]
    assert _synthetic_hits(tmp_path, off_context) == 1
    # The other operand's `subtract`: layer 4 over the close shape hides it.
    assert _synthetic_hits(tmp_path, close + [((4, 0), (150, -50, 300, 1050))]) == 0
    # A partial cover leaves the uncovered 30 nm strip, still 80 nm away.
    assert _synthetic_hits(tmp_path, close + [((4, 0), (230, -50, 300, 1050))]) == 1


def test_derived_subtract_carves_the_checked_side(tmp_path, monkeypatch):
    """Layer 4 over the subject removes exactly the covered part. With A 80 nm
    from the subject's right edge and B 50 nm from its left, both fire; a
    marker over the right 60 nm leaves only B in reach. A whole-shape
    selection would have dropped the subject and reported neither."""
    rule = _two_region_rule(derived_layer=_and((2, 0), (1, 0), ((4, 0),)))
    _synthetic_deck(monkeypatch, [rule])
    shapes = [
        _SUBJECT,
        ((2, 0), (-200, -100, 1500, 1100)),
        ((3, 0), (180, 0, 280, 1000)),  # A
        ((3, 0), (-150, 0, -50, 1000)),  # B
    ]
    assert _synthetic_hits(tmp_path, shapes) == 2
    assert _synthetic_hits(tmp_path, shapes + [((4, 0), (40, -50, 150, 1050))]) == 1
    assert _synthetic_hits(tmp_path, shapes + [((4, 0), (-200, -50, 300, 1050))]) == 0


def test_derived_subtract_layers_are_deck_layers_and_never_skip(tmp_path, monkeypatch):
    """Layer 4 is read when drawn and carved as nothing when absent; either
    way the rule runs. It belongs to the deck's layers like any input."""
    _synthetic_deck(monkeypatch, [_two_region_rule()])
    shapes = [_SUBJECT, _L2, ((3, 0), (300, 0, 400, 1000))]
    for extra in ([], [((4, 0), (0, 0, 50, 50))]):
        report = run_drc(_layout(tmp_path, "syn.gds", shapes + extra), "synthetic")
        assert "syn.sep.1" in report["coverage"]["rules_checked"]
        assert "4/0" in report["coverage"]["deck_layers"]
        assert ("4/0" in report["coverage"]["layers_checked"]) == bool(extra)


def test_selecting_child_cannot_waive_top_level_separation(tmp_path, monkeypatch):
    rule = _two_region_rule(
        derived_layer=None,
        other_derived_layer=DerivedLayer(
            base=(2, 0), sized_by_um=0.0, intersect_with=(3, 0), mode="overlapping"
        ),
    )
    _synthetic_deck(monkeypatch, [rule])
    shapes = [
        _SUBJECT,
        ((2, 0), (180, 0, 280, 1000)),
        ((3, 0), (90, -100, 300, 1100)),
    ]
    path = _layout(tmp_path, "selector-child.gds", shapes, child=([(3, 0)], (0, 0)))
    waiver = {"cell": "SUB", "rule": rule.id, "justification": "child spacing"}
    waivers = tmp_path / "waivers.json"
    waivers.write_text(json.dumps({"waivers": [waiver]}))
    report = run_drc(path, "synthetic", waivers_file=str(waivers))

    assert report["status"] == "violations"
    [violation] = _hits(report, rule.id)
    assert violation["cell"] == "TOP"
    assert violation["source_cell"] is None
    assert report["waived_count"] == 0
    assert report["unused_waivers"] == [waiver]


def test_derived_coverage_includes_optional_selector_and_context_layers(
    tmp_path, monkeypatch
):
    rule = _two_region_rule(
        derived_layer=None,
        other_derived_layer=DerivedLayer(
            base=(2, 0),
            sized_by_um=0.0,
            intersect_with=(3, 0),
            mode="not_interacting",
            context="near",
            context_layers=((4, 0),),
            context2="far",
            context2_layers=((5, 0),),
        ),
    )
    _synthetic_deck(monkeypatch, [rule])
    cover = (170, -10, 290, 1010)
    shapes = [_SUBJECT, ((2, 0), (180, 0, 280, 1000)), ((4, 0), cover)]
    for extra in ([], [((3, 0), cover)], [((5, 0), cover)]):
        path = _layout(tmp_path, "optional.gds", shapes + extra)
        report = run_drc(path, "synthetic")
        assert len(_hits(report, rule.id)) == (0 if extra else 1)
        coverage = report["coverage"]
        assert coverage["deck_layers"] == ["1/0", "2/0", "3/0", "4/0", "5/0"]
        assert coverage["layers_in_stream_without_rules"] == []


@pytest.mark.parametrize("operand", ["derived_layer", "other_derived_layer"])
@pytest.mark.parametrize(
    ("contexts", "message"),
    [
        ({"context": "nera", "context_layers": ((4, 0),)}, "unknown .* context 'nera'"),
        ({"context": "near"}, "context and context_layers must be set together"),
        (
            {"context": "near", "context_layers": ((4, 0),), "context2": "far"},
            "context2 and context2_layers must be set together",
        ),
        (
            {"context2": "near", "context2_layers": ((5, 0),)},
            "context2 requires context",
        ),
        (
            {
                "context": "near",
                "context_layers": ((4, 0),),
                "context2": "farr",
                "context2_layers": ((5, 0),),
            },
            "unknown .* context2 'farr'",
        ),
    ],
)
def test_derived_contexts_validated_before_applicability(
    tmp_path, monkeypatch, operand, contexts, message
):
    derived = DerivedLayer(
        base=(2, 0), sized_by_um=0.0, intersect_with=(3, 0), **contexts
    )
    rule = _two_region_rule(**{operand: derived})
    _synthetic_deck(monkeypatch, [rule])
    path = _layout(tmp_path, "missing-inputs.gds", [_SUBJECT])
    with pytest.raises(DrcError, match=rf"syn\.sep\.1.*{message}") as exc:
        run_drc(path, "synthetic")
    assert f" {operand} " in str(exc.value)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"other_layer": (3, 0)}, "replaces other_layer"),
        ({"check": "space"}, "replaces other_layer"),
        (
            {
                "other_derived_layer": DerivedLayer(
                    base=(3, 0), sized_by_um=0.0, intersect_with=(4, 0), mode="union"
                )
            },
            "mode 'union' is not a plain region",
        ),
    ],
    ids=("beside other_layer", "single-layer check", "union mode"),
)
def test_other_derived_layer_misuse_is_rejected(
    tmp_path, monkeypatch, overrides, message
):
    _synthetic_deck(monkeypatch, [_two_region_rule(**overrides)])
    shapes = [((1, 0), (0, 0, 100, 100)), _L2]
    with pytest.raises(DrcError, match=f"syn.sep.1.*{message}"):
        run_drc(_layout(tmp_path, "syn.gds", shapes), "synthetic")
