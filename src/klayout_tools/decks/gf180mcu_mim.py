"""gf180mcu's MiM capacitor Option B rules: ``MIMTM.1``-``MIMTM.3`` and
``MIMTM.10`` (issues #345, #1033, #11285, #11665).

``MIMTM.1`` (``mim.space.1``), ``MIMTM.2`` (``mim.enclosing.via4.1``) and
``MIMTM.3`` (``mim.enclosing.fusetop.1``) moved here from :mod:`.gf180mcu`,
which is at its file-size ceiling, with only the mechanical changes the move
needs (the provenance builder is passed in, as :mod:`.gf180mcu_contact`
receives its). That module's docstring keeps their long notes on the
``mim.space.1`` approximations and the ``"scope_other"`` reading of
``MIMTM.2``. ``MIMTM.10`` is new (issue #11665).

``MIMTM.10`` reads "(a) There cannot be any Vian-2 touching MIM bottom plate
Metaln-1 (b) MIM bottom plate Metaln-1 can only be connected through the
higher Via (Vian-1)". The plate is the DRM's virtual bottom plate -- the
``mimtm_virtual`` of ``rule_decks/mim_b.rb``, ``FuseTop`` oversized by
1.06um and clipped to the ``Metal4`` that touches ``FuseTop`` -- which is
the "bottom plate" of every other ``MIMTM`` rule and the zone the three
rules above already derive. A ``Via3`` anywhere on it connects the plate
through the *lower* via, so the rule is a plain exclusion: every whole
``Via3`` polygon sharing area with the zone is one violation, through the
``"no_overlap"`` check kind, reported on ``Via3`` because the cut is what
must move.

The foundry deck is narrower: ``mimtm10_l1 = topmin1_via.and(
topmin1_metal.and(fusetop))`` sees only the area under ``FuseTop``, so a
``Via3`` in the 0.6um enclosure ring (``MIMTM.3``'s own minimum overlap) or
on a landing tab outside ``FuseTop`` passed both decks before #11665. Two
scope decisions are deliberate and pinned in
``tests/test_drc_gf180mcu_mim_via3_plate.py``:

- A ``Via3`` on the same ``Metal4`` polygon but beyond the 1.06um zone (a
  long lead away from the plate) is *not* reported. Reading (b) over the
  whole plate polygon, ``Metal4.interacting(FuseTop)``, would be stricter
  than the foundry deck there, and the zone is the plate as the DRM defines
  it for this family.
- A cut whose edge only meets the zone's boundary shares no area with the
  plate and is not reported, matching the foundry deck's ``.and``.

Like :mod:`.gf180mcu_contact`, :mod:`.gf180mcu` calls :func:`mim_rules` with
its own provenance builder, so this module never imports it back.

Provenance: listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers this module together with
``decks/gf180mcu.py`` (#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance

_METAL4, _FUSETOP = (46, 0), (75, 0)
_VIA3 = (40, 0)
_SCOPE = "10.4.2 MIM Option B"


def mim_rules(provenance: Callable[[str, str], RuleProvenance]) -> list[DrcRule]:
    """``MIMTM.1``-``MIMTM.3`` and ``MIMTM.10``, in deck order."""
    return [
        DrcRule(
            id="mim.space.1",
            description=(
                "minimum MiM virtual bottom plate spacing to other bottom-plate-"
                "or-routing metal4 (fusetop-sized metal4, scoped to genuine MiM "
                "structures)"
            ),
            layer=(
                46,
                0,
            ),  # Metal4 -- reporting identity, matches the sibling MiM rules
            other_layer=(46, 0),  # Metal4 -- the "other" side of the separation check
            check="separation",
            threshold_dbu=1200,  # 1.2 um
            derived_layer=DerivedLayer(
                base=(75, 0),  # FuseTop, sized (oversized) below
                sized_by_um=1.06,
                intersect_with=(46, 0),  # Metal4
            ),
            # DRM 10.4.2 MIM Option B, rule "MIMTM.1": "Minimum MiM bottom plate
            # spacing to the bottom plate metal (whether adjacent MiM or routing
            # metal)" -> 1.2um, per the DRM's own note scoped to the "virtual
            # bottom plate" (FuseTop sized by 1.06um AND Metal4 restricted to
            # wherever it already overlaps FuseTop) rather than raw Metal4 -- see
            # `DerivedLayer`'s docstring and :mod:`.gf180mcu`'s own
            # `mim.space.1` note (issue #1033, mirroring `mim.enclosing.via4.1`'s
            # #345 fix for the sibling rule) for why an unscoped check here used
            # to over-flag: a blanket "Metal4-to-Metal4 spacing" check trips on
            # any ordinary Metal4 routing/PDN geometry spaced tighter than 1.2um,
            # regardless of whether a MiM capacitor is anywhere on the layout.
            # The dispatch excludes whole plate-bearing polygons from the other
            # side (#1033). It measures them separately against one another and
            # checks each against its own virtual bottom plate (#10759).
            scope=_SCOPE,  # DRM section this rule is transcribed from (#566)
            provenance=provenance(_SCOPE, "MIMTM.1"),
        ),
        DrcRule(
            id="mim.enclosing.fusetop.1",
            description=(
                "minimum MiM bottom plate (metal4) overlap of top plate (fusetop)"
            ),
            layer=(46, 0),  # Metal4
            other_layer=(75, 0),  # FuseTop
            check="enclosing",
            threshold_dbu=600,  # 0.6 um
            # DRM 10.4.2 MIM Option B, rule "MIMTM.3": "Minimum MiM bottom plate
            # overlap of Top plate" -> 0.6um.
            scope=_SCOPE,  # DRM section this rule is transcribed from (#566)
            provenance=provenance(_SCOPE, "MIMTM.3"),
        ),
        DrcRule(
            id="mim.enclosing.via4.1",
            description=(
                "minimum MiM bottom plate (raw metal4) overlap of the via4 within "
                "1.06um of fusetop (scoped to genuine MiM structures)"
            ),
            layer=(46, 0),  # Metal4 -- the bottom plate, measured as drawn
            other_layer=(41, 0),  # Via4 -- only polygons overlapping the zone below
            check="enclosing",
            threshold_dbu=400,  # 0.4 um
            derived_layer=DerivedLayer(
                base=(75, 0),  # FuseTop, sized (oversized) below
                sized_by_um=1.06,
                intersect_with=(46, 0),  # Metal4
                mode="scope_other",
            ),
            # DRM 10.4.2 MIM Option B, rule "MIMTM.2": "Minimum MiM bottom plate
            # overlap of Via4" -> 0.4um, "applicable for Vian-1 within 1.06um
            # oversize of FuseTop layer (referenced to virtual bottom plate)".
            # Transcribed as `rule_decks/mim_b.rb` reads it: the plate is a zone,
            # `top_via.overlapping(mimtm_virtual)` picks the vias (one only
            # touching its boundary is not checked) and `enclosed(topmin1_metal,
            # 0.4.um)` measures raw Metal4. The zone encloses nothing itself
            # (issue #11285) but still scopes the rule to genuine MiM structures;
            # see :mod:`.gf180mcu`'s MIMTM.2 note on why that scope matters.
            scope=_SCOPE,  # DRM section this rule is transcribed from (#566)
            provenance=provenance(_SCOPE, "MIMTM.2"),
        ),
        DrcRule(
            id="mim.no_overlap.via3.1",
            description=(
                "no via3 on the MiM virtual bottom plate (fusetop-sized metal4, "
                "scoped to genuine MiM structures)"
            ),
            layer=_VIA3,  # the reported shape: the offending cut itself
            other_layer=_VIA3,  # the layer forbidden on the plate below
            check="no_overlap",
            threshold_dbu=0,  # unused by "no_overlap" -- a boolean rule
            derived_layer=DerivedLayer(
                base=_FUSETOP,  # sized (oversized) below
                sized_by_um=1.06,
                intersect_with=_METAL4,
            ),
            # DRM 10.4.2 MIM Option B, rule "MIMTM.10": "(a) There cannot be any
            # Vian-2 touching MIM bottom plate Metaln-1 (b) MIM bottom plate
            # Metaln-1 can only be connected through the higher Via (Vian-1)".
            # Scoped to the virtual bottom plate, the same zone as the three
            # rules above -- see the module docstring for the two scope
            # decisions against the foundry deck (issue #11665).
            scope=_SCOPE,  # DRM section this rule is transcribed from (#566)
            provenance=provenance(_SCOPE, "MIMTM.10"),
        ),
    ]
