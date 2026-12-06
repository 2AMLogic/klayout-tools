"""gf180mcu's salicide-block (`SB.*`) rules -- `rule_decks/sab.rb` (issues
#3001, #9059).

The four `SB.*` rules issue #3001 transcribed are a pure move out of
:mod:`.gf180mcu`, with no behaviour change to DRC verdicts; `SB.13` is added
beside them. That module sits at its file-size ceiling, so it calls
:func:`sab_rules` with its own provenance builder (passed in, so this module
never imports :mod:`.gf180mcu` back).

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from . import DrcRule, RuleProvenance

# ---------------------------------------------------------------------------
# Salicide-block (`SB.*`) rules -- `rule_decks/sab.rb` (issues #3001, #9059)
# ---------------------------------------------------------------------------
#
# `sab.rb` defines `SB.1`-`SB.16` over the SAB layer (49/0), under `if FEOL`
# (on by default in `run_drc.py`). Until issue #3001 this deck carried SAB as a
# layer name only, so a poly-resistor cell with SAB too close to a contact
# (`SB.4`) or a poly that stops short of the SAB edge (`SB.10`) read `clean`;
# until #9059 so did a SAB shape under 2um^2 (`SB.13`).
#
# Transcribed (the check kinds that express them exactly):
#
# - `SB.1`/`SB.2`: SAB width / space, 0.42um. The runset measures `SB.2` on
#   `sab.outside(otp_mk)`; `OTP_MK` is not a curated layer, so every SAB shape
#   is checked (the same set, in a stream with no OTP mark).
# - `SB.13`: `sab_out_otp.with_area(nil, 2.um)`, minimum SAB area 2um^2. As
#   for `SB.2`, `OTP_MK` is not a curated layer, so every SAB shape is
#   checked.
# - `SB.4`: `sab.separation(contact, 0.15, euclidian)`. The runset also ORs in
#   `sab & contact` (SAB *over* a contact); `Region.separation_check` reports
#   nothing for overlapping shapes, and that case is `SB.8` ("non-salicided
#   contacts are forbidden"), which is not transcribed -- see below.
# - `SB.10`: `sab.enclosed(poly_sab, 0.22, euclidian)` with
#   `poly_sab = poly2.interacting(sab)`, i.e. poly must extend 0.22um past the
#   SAB edge. Declared `report_escapes=False`: the DSL statement has no
#   zero-overlap escape term, and a correct poly resistor's SAB overhangs the
#   poly sideways, which the default #318 escape term would flag.
#
# Not transcribed, with the reason each is out of reach of the existing check
# kinds (or of this deck's curated layer set):
#
# - `SB.3`, `SB.5a`, `SB.5b`, `SB.9`, `SB.15a`, `SB.15b`: scoped to "unrelated"
#   COMP / Poly2 / Nplus-Pplus (`not_overlapping(sab)`, `interacting` chains).
#   The only whole-polygon selectors a `DerivedLayer` offers are
#   `not_interacting`/`overlapping`, which differ from `not_overlapping` on
#   touching shapes, and a derived-layer `"separation"` against the same drawn
#   layer is reserved for the MiM construction (`mim.space.1`).
# - `SB.6`, `SB.7`, `SB.11`: `comp.interacting(sab)` / `enclosed` / `overlap`
#   with `euclidian` polygon outputs, including a zero-overlap escape term
#   the default engine would add to the wrong side.
# - `SB.8`: `contact & sab` is a Boolean AND with no check-kind equivalent.
# - `SB.12`: needs `ESD_MK`, not a curated layer.
# - `SB.14a`/`SB.14b`/`SB.16`: need `pgate`/`tgate`/`LVS_IO`, i.e. MOS gate
#   recognition, which is device-extraction context, not a drawn layer.
_SAB = (49, 0)  # SAB
_SB_PROVENANCE_FILE = "sab"


def sab_rules(provenance: Callable[[str, str], RuleProvenance]) -> list[DrcRule]:
    """The five `sab.rb` rules the existing check kinds express exactly, in
    the runset's own order."""
    return [
        DrcRule(
            id="sab.width.1",
            description="minimum SAB width",
            layer=_SAB,
            check="width",
            threshold_dbu=420,  # 0.42 um
            # sab.rb "SB.1": `sab.width(0.42.um, euclidian)`
            scope="SB",
            provenance=provenance(_SB_PROVENANCE_FILE, "SB.1"),
            voltage_independent=True,
        ),
        DrcRule(
            id="sab.space.1",
            description="minimum SAB spacing",
            layer=_SAB,
            check="space",
            threshold_dbu=420,  # 0.42 um
            # sab.rb "SB.2": `sab_out_otp.space(0.42.um, euclidian)` -- every
            # SAB shape here, since OTP_MK is not a curated layer.
            scope="SB",
            provenance=provenance(_SB_PROVENANCE_FILE, "SB.2"),
            voltage_independent=True,
        ),
        DrcRule(
            id="sab.separation.contact.1",
            description="minimum SAB spacing to contact",
            layer=_SAB,
            other_layer=(33, 0),  # Contact
            check="separation",
            threshold_dbu=150,  # 0.15 um
            # sab.rb "SB.4": `sab_out_otp.separation(contact, 0.15.um,
            # euclidian)` (plus the `sab & contact` overlap term, see above).
            scope="SB",
            provenance=provenance(_SB_PROVENANCE_FILE, "SB.4"),
            voltage_independent=True,
        ),
        DrcRule(
            id="poly2.enclosing.sab.1",
            description="minimum Poly2 extension beyond related SAB",
            layer=(30, 0),  # Poly2
            other_layer=_SAB,
            check="enclosing",
            threshold_dbu=220,  # 0.22 um
            report_escapes=False,
            # sab.rb "SB.10": `sab.enclosed(poly_sab, 0.22.um, euclidian)` with
            # `poly_sab = poly2.interacting(sab)`; `a.enclosed(b)` is
            # `b.enclosing(a)`, so Poly2 is the enclosing layer here. Edges of
            # Poly2 that no SAB edge faces produce nothing, which is what the
            # `interacting` pre-filter achieves in the DSL.
            scope="SB",
            provenance=provenance(_SB_PROVENANCE_FILE, "SB.10"),
            voltage_independent=True,
        ),
        DrcRule(
            id="sab.area.1",
            description="minimum SAB area",
            layer=_SAB,
            check="area",
            threshold_dbu=0,  # unused by "area" -- see area_min_dbu2
            area_min_dbu2=2_000_000,  # 2 um^2
            # sab.rb "SB.13": `sab_out_otp.with_area(nil, 2.um)` -- every SAB
            # shape here, since OTP_MK is not a curated layer.
            scope="SB",
            provenance=provenance(_SB_PROVENANCE_FILE, "SB.13"),
            voltage_independent=True,
        ),
    ]
