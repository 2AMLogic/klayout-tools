"""gf180mcu's gate Poly2/COMP rules: ``PL.4``, ``PL.5a``/``PL.5b`` and ``DF.6``
(issue #12046).

Until this issue the curated deck passed a MOSFET drawn with no Poly2 end cap,
or with field Poly2 abutting COMP. Each rule is a literal transcription of
``rule_decks/poly2.rb`` / ``comp.rb``, split 3.3V / 5V-6V by ``Dualgate``; see
:mod:`klayout_tools.decks.gf180mcu_gate`.

The fixture is the issue's: a 2 x 2 um COMP and one Poly2 box, in nm. Only the
gate rules are asserted, since the bare fixture draws no implant or tap.
"""

from __future__ import annotations

import pytest

from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import run_drc
from test_drc_gf180mcu_cut_containment import COMP, POLY2, SRAMCORE, _layout

ENDCAP, ENDCAP_MV = "poly2.endcap.comp.1", "poly2.endcap.comp.mv.1"
SPACE, SPACE_MV = "poly2.separation.comp.1", "poly2.separation.comp.mv.1"
OVERHANG, OVERHANG_MV = "comp.enclosing.poly2.1", "comp.enclosing.poly2.mv.1"
GATE_RULES = (ENDCAP, ENDCAP_MV, SPACE, SPACE_MV, OVERHANG, OVERHANG_MV)

DUALGATE = (55, 0)
OTP_MK, YMTP_MK, MVSD, MVPSD = (173, 5), (86, 17), (210, 0), (11, 39)

ACTIVE = (COMP, (0, 0, 2000, 2000))
UNDER_DUALGATE = (DUALGATE, (-1000, -1000, 3000, 3000))


def _gate(x0=860, x1=1140, *, bottom=220, top=220):
    """A Poly2 stripe crossing the COMP with the given end caps (nm)."""
    return (POLY2, (x0, -bottom, x1, 2000 + top))


def _field(gap):
    """Field Poly2 ``gap`` nm above the COMP's top edge."""
    return (POLY2, (0, 2000 + gap, 2000, 2500 + gap))


FLUSH = _gate(top=0)
ABUTTING = _field(0)


def _gate_hits(tmp_path, *shapes, child=None):
    """``{gate rule id: violation count}`` for ``ACTIVE`` plus ``shapes``."""
    path = _layout(tmp_path, "gate.gds", [ACTIVE, *shapes], child=child)
    counts = run_drc(path, "gf180mcu")["rule_counts"]
    return {rule: n for rule, n in counts.items() if rule in GATE_RULES}


def test_flush_end_cap_reports_end_cap_and_overhang(tmp_path):
    assert set(_gate_hits(tmp_path, FLUSH)) == {ENDCAP, OVERHANG}


def test_abutting_field_poly_reports_space_but_no_overhang(tmp_path):
    """The COMP carries no gate, so ``DF.6`` does not apply to it, as in the
    runset (which also reports ``PL.4`` here)."""
    assert set(_gate_hits(tmp_path, ABUTTING)) == {ENDCAP, SPACE}


def test_abutting_field_poly_does_not_add_an_overhang_beside_a_real_gate(tmp_path):
    """A second COMP with a legal gate is selected by ``DF.6``; the abutted,
    gate-less one still is not."""
    other = [(COMP, (5000, 0, 7000, 2000)), (POLY2, (5860, -220, 6140, 2220))]
    assert set(_gate_hits(tmp_path, ABUTTING, *other)) == {ENDCAP, SPACE}


def test_normal_transistor_raises_no_gate_rule(tmp_path):
    fingers = [_gate(x, x + 280) for x in (240, 860, 1480)]
    assert _gate_hits(tmp_path, *fingers) == {}


@pytest.mark.parametrize("marked", [False, True])
def test_end_cap_threshold_is_0_22_um_in_both_columns(tmp_path, marked):
    """A wide gate keeps the 5V/6V overhang legal while the cap varies."""
    extra = [UNDER_DUALGATE] if marked else []
    rule = ENDCAP_MV if marked else ENDCAP
    assert _gate_hits(tmp_path, _gate(top=215), *extra) == {rule: 1}
    assert _gate_hits(tmp_path, _gate(top=220), *extra) == {}
    assert _gate_hits(tmp_path, _gate(bottom=215), *extra) == {rule: 1}


@pytest.mark.parametrize(
    ("marked", "gap", "expected"),
    [
        (False, 95, {SPACE: 1}),
        (False, 100, {}),
        (True, 295, {SPACE_MV: 1}),
        (True, 300, {}),
    ],
)
def test_field_poly_space_threshold(tmp_path, marked, gap, expected):
    extra = [UNDER_DUALGATE] if marked else []
    assert _gate_hits(tmp_path, _field(gap), *extra) == expected


@pytest.mark.parametrize(
    ("marked", "overhang", "expected"),
    [
        (False, 235, {OVERHANG: 1}),
        (False, 240, {}),
        (True, 395, {OVERHANG_MV: 1}),
        (True, 400, {}),
    ],
)
def test_overhang_threshold(tmp_path, marked, overhang, expected):
    extra = [UNDER_DUALGATE] if marked else []
    gate = _gate(overhang, overhang + 700)
    assert _gate_hits(tmp_path, gate, *extra) == expected


@pytest.mark.parametrize(
    ("shape", "expected"),
    [(FLUSH, {ENDCAP_MV, OVERHANG_MV}), (ABUTTING, {ENDCAP_MV, SPACE_MV})],
)
def test_under_dualgate_only_the_5v_rules_report(tmp_path, shape, expected):
    assert set(_gate_hits(tmp_path, shape, UNDER_DUALGATE)) == expected


@pytest.mark.parametrize("marker", [OTP_MK, YMTP_MK, MVSD, MVPSD])
@pytest.mark.parametrize("shape", [FLUSH, ABUTTING])
def test_marker_exclusions(tmp_path, marker, shape):
    cover = (marker, (-500, -500, 2500, 2500))
    assert _gate_hits(tmp_path, shape, cover) == {}


@pytest.mark.parametrize("marker", [OTP_MK, YMTP_MK])
def test_otp_and_ymtp_are_clips(tmp_path, marker):
    """The part of the device outside the marker is still checked."""
    upper = (marker, (-500, 1000, 2500, 2500))
    assert set(_gate_hits(tmp_path, FLUSH, upper)) == {ENDCAP, OVERHANG}


@pytest.mark.parametrize("marker", [MVSD, MVPSD])
def test_comp_touching_an_ldmos_drain_marker_is_skipped_whole(tmp_path, marker):
    """The documented approximation: clipping there, as the pinned runset
    does, reports the PDK's own 10V PCells."""
    upper = (marker, (-500, 1000, 2500, 2500))
    assert _gate_hits(tmp_path, FLUSH, upper) == {}


def test_sramcore_excludes_only_the_overhang_at_3v3(tmp_path):
    """``df6_exclude`` names ``sramcore``; ``PL.4``/``PL.5_LV`` do not."""
    cover = (SRAMCORE, (-500, -500, 2500, 2500))
    assert set(_gate_hits(tmp_path, FLUSH, cover)) == {ENDCAP}
    assert set(_gate_hits(tmp_path, ABUTTING, cover)) == {ENDCAP, SPACE}


def test_sramcore_also_excludes_the_5v_field_space(tmp_path):
    cover = (SRAMCORE, (-500, -500, 2500, 2800))
    shapes = [_field(200), UNDER_DUALGATE]
    assert _gate_hits(tmp_path, *shapes) == {SPACE_MV: 1}
    assert _gate_hits(tmp_path, *shapes, cover) == {}


def test_gate_drawn_in_a_child_cell_is_checked(tmp_path):
    hits = _gate_hits(tmp_path, FLUSH, child=((POLY2,), (0, 0)))
    assert set(hits) == {ENDCAP, OVERHANG}


def test_native_ids_are_cited_and_no_longer_listed_unmodeled():
    cited = {
        rule.id: rule.provenance.rule_id
        for rule in get_deck("gf180mcu")
        if rule.id in GATE_RULES
    }
    assert cited == {
        ENDCAP: "PL.4_LV",
        ENDCAP_MV: "PL.4_MV",
        SPACE: "PL.5a_LV",
        SPACE_MV: "PL.5a_MV",
        OVERHANG: "DF.6_LV",
        OVERHANG_MV: "DF.6_MV",
    }
    native = {
        f"{r}_{c}" for r in ("PL.4", "PL.5a", "PL.5b", "DF.6") for c in ("LV", "MV")
    }
    assert native.isdisjoint(get_unmodeled_rules("gf180mcu"))
