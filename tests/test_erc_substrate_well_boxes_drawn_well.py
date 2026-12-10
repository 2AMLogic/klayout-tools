"""Issue #9659: a ``well_boxes`` substrate assertion covering a drawn well.

A ``ties[]`` substrate assertion in the ``well_layer: null`` + ``well_boxes``
form whose box reaches over a *drawn* well used to register that well's own
transistor diffusion as the substrate tie's tap conductor. The tie graph has no
device recognition, so a diffusion strip one gate crosses is one conductor: the
strip shorted its own two terminals (a supply rail and an internal node) and
welded the two supplies together -- a false substrate ``erc.supply_short`` on a
correct layout, and a severed supply drop's ``erc.missing_tie`` masked.

Issue #5745 already kept such a tap out of the substrate *body*; these tests
pin the other half: it must stay out of the tie graph too, so the
``well_boxes`` form grades exactly like the ``well_complement_of`` form on the
same layout.

The geometry is the issue's synthetic repro (sg13g2 layer numbers): one drawn
n-well holding an n+ tap on ``VDD`` and two p+ strips, each crossed by a gate,
bottom terminal on ``VSS`` and top terminal on ``VDD``; a p+ substrate tap on
``VSS`` outside the well.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import DBU, _box, _ptie, _rail, _run, _shorts, _spec

NWELL, ACTIV, NSD, PSD, CONT, M1, M1TXT, POLY = (
    (31, 0),
    (1, 0),
    (7, 0),
    (14, 0),
    (6, 0),
    (8, 0),
    (8, 25),
    (5, 0),
)

INTACT, SEVERED, NO_TAP_CONT = "intact", "VDD rail severed", "tap cont removed"
VARIANTS = (INTACT, SEVERED, NO_TAP_CONT)

#: Expected ``(rule, via-or-tie)`` findings per layout -- the same for both
#: spellings of the substrate tie, which is the whole point.
EXPECTED = {
    INTACT: [],
    SEVERED: [("erc.missing_tie", "nwell_tie")],
    NO_TAP_CONT: [("erc.missing_tie", "nwell_tie")],
}


def _build(variant: str) -> kdb.Layout:
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")

    def box(layer, x0, y0, x1, y1):
        top.shapes(ly.layer(*layer)).insert(
            kdb.Box(
                round(x0 * 1000), round(y0 * 1000), round(x1 * 1000), round(y1 * 1000)
            )
        )

    def text(s, x, y):
        top.shapes(ly.layer(*M1TXT)).insert(
            kdb.Text(s, round(x * 1000), round(y * 1000))
        )

    box(NWELL, 2, 2, 19, 8)  # one drawn n-well
    # n+ well tap, its Metal1 on the (left part of the) VDD rail
    box(ACTIV, 3, 3, 4, 5)
    box(NSD, 2.85, 2.85, 4.15, 5.15)
    box(M1, 3, 3.2, 4, 7.0)
    if variant != NO_TAP_CONT:
        box(CONT, 3.3, 3.7, 3.7, 4.3)
    # VDD rail, optionally severed between the tap's column and the right part
    if variant == SEVERED:
        box(M1, 3, 6.2, 7.2, 7.0)
        box(M1, 7.5, 6.2, 19, 7.0)
    else:
        box(M1, 3, 6.2, 19, 7.0)
    text("VDD", 15, 6.6)
    # two p+ strips, a gate across each: both terminals of A and B on the rails
    for x0 in (5.5, 10.0):
        box(ACTIV, x0, 3, x0 + 1, 5)
        box(PSD, x0 - 0.15, 2.85, x0 + 1.15, 5.15)
        box(POLY, x0 - 0.4, 3.7, x0 + 1.9, 4.3)  # the gate, across the strip
        box(CONT, x0 + 1.6, 3.8, x0 + 1.8, 4.2)  # gate contact
        box(M1, x0 + 1.5, 3.7, x0 + 2.0, 4.4)
        box(CONT, x0 + 0.3, 3.1, x0 + 0.7, 3.5)  # bottom terminal -> VSS
        box(M1, x0 + 0.2, 2.4, x0 + 0.8, 3.6)
        box(CONT, x0 + 0.3, 4.5, x0 + 0.7, 4.9)  # top terminal -> VDD
        box(M1, x0 + 0.2, 4.4, x0 + 0.8, 7.0)
    # p+ substrate tap on VSS, beside bare diffusion with no implant drawn
    box(ACTIV, 3, 0.3, 4, 1.5)
    box(PSD, 2.85, 0.15, 4.15, 1.65)
    box(CONT, 3.3, 0.6, 3.7, 1.2)
    box(M1, 3, 0.2, 4, 1.6)
    box(ACTIV, 14, 0.2, 15, 0.5)
    box(M1, 3, 0.6, 19, 1.4)
    box(M1, 5.7, 2.4, 19, 3.2)
    box(M1, 18, 0.6, 19, 3.2)
    text("VSS", 15, 2.8)
    box(M1, 0, 19.8, 40, 20)  # far conductor: sets the extent
    return ly


_BASE = {
    "stackup": [
        {"name": "poly", "layer": "5/0", "role": "gate"},
        {"name": "metal1", "layer": "8/0", "label_layer": "8/25"},
    ],
    "vias": [{"name": "cont", "layer": "6/0", "between": ["poly", "metal1"]}],
    "nets": [{"name": "VDD", "kind": "supply"}, {"name": "VSS", "kind": "supply"}],
}
_NWELL_TIE = {
    "name": "nwell_tie",
    "well_layer": "31/0",
    "tap_layer": "1/0",
    "tap_requires": ["7/0"],
    "connect_to": "metal1",
    "through": "cont",
    "net": "VDD",
}
_SUBSTRATE_TIE = {
    "name": "substrate_tie",
    "well_layer": None,
    "tap_layer": "1/0",
    "tap_requires": ["14/0"],
    "connect_to": "metal1",
    "through": "cont",
    "net": "VSS",
}
FORMS = {
    # The box covers the drawn n-well (and everything else).
    "well_boxes": {"well_boxes": [[0.5, 0.5, 19.5, 9.5]]},
    "well_complement_of": {"well_complement_of": ["31/0"]},
}


def _grade(tmp_path, variant: str, form: str, *, substrate_first: bool = False):
    gds = tmp_path / f"{variant.replace(' ', '_')}.gds"
    _build(variant).write(str(gds))
    ties = [_NWELL_TIE, {**_SUBSTRATE_TIE, **FORMS[form]}]
    if substrate_first:
        ties.reverse()
    spec = tmp_path / f"{form}-{substrate_first}.json"
    spec.write_text(json.dumps({**_BASE, "ties": ties}))
    from klayout_tools.erc import run_erc

    return run_erc(str(gds), str(spec), top="TOP", deck="sg13g2", findings_only=True)


def _findings(report) -> list[tuple[str, str]]:
    return sorted(
        (f["rule"], f.get("via") or f.get("layer") or "")
        for f in report["erc_findings"]
    )


@pytest.mark.parametrize(
    "substrate_first", [False, True], ids=["nwell-first", "substrate-first"]
)
@pytest.mark.parametrize("variant", VARIANTS)
def test_well_boxes_over_a_drawn_well_grades_like_the_complement(
    tmp_path, variant, substrate_first
):
    """The ``well_boxes`` verdict equals the ``well_complement_of`` verdict, for
    an intact layout and for both genuine defects, whatever the tie order --
    and both equal the layout's true state (not merely each other)."""
    boxes = _grade(tmp_path, variant, "well_boxes", substrate_first=substrate_first)
    complement = _grade(
        tmp_path, variant, "well_complement_of", substrate_first=substrate_first
    )
    assert _findings(complement) == EXPECTED[variant]
    assert _findings(boxes) == EXPECTED[variant]
    assert boxes["erc_status"] == complement["erc_status"]


@pytest.mark.parametrize("variant", VARIANTS)
def test_well_boxes_over_a_drawn_well_skips_nothing_new(tmp_path, variant):
    """Narrowing the substrate tie's tap conductor must not turn a graded tie
    into a skipped one: the coverage block matches the complement form's."""
    boxes = _grade(tmp_path, variant, "well_boxes")
    complement = _grade(tmp_path, variant, "well_complement_of")
    assert (
        boxes["erc_coverage"]["skipped"] == complement["erc_coverage"]["skipped"] == []
    )


def test_a_tap_straddling_a_drawn_well_edge_joins_through_its_substrate_side(tmp_path):
    """A tap polygon half inside a drawn well is registered as the substrate
    assertion's conductor only where it lies *outside* the well -- the same
    clip :func:`_substrate_bodies` applies to the body's sites -- so the join
    that names it stops at the well edge instead of reporting the whole
    diffusion, half of which taps the well.

    ``a1`` asserts VSS over ``b1``'s drawn well (y 4..8 um); the VSS tap at
    y 3.8..4.4 um straddles the well's bottom edge (y = 4.0 um). Its part
    inside the well is also ``b1``'s own (net-agnostic) tap site, on another
    net's rail, which is what makes the layout a genuine short to report."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    _rail(layout, top, 0, "VSS")
    _box(top, layout, (10, 0), 0, 4, 12, 8)  # b1's drawn n-well, bottom edge y = 4
    _rail(layout, top, 3.6, "VSS", tap_x=6.0)  # tap diffusion y 3.8..4.4: straddles
    _rail(layout, top, 5, "VSS2")  # b1's own tap, inside the well
    spec = _spec(
        [
            _ptie("a1", "VSS", well_complement_of=None, well_boxes=[[0, -1, 12, 9]]),
            _ptie("b1", "VSS2", well_layer="10/0", well_complement_of=None),
        ]
    )
    (short,) = _shorts(_run(tmp_path, layout, spec, stem="straddle"))
    straddling = [j for j in short["body"]["joins"] if j["bbox"]["left"] == 6000]
    assert [j["bbox"] for j in straddling] == [
        {"left": 6000, "bottom": 3800, "right": 6600, "top": 4000}
    ]
