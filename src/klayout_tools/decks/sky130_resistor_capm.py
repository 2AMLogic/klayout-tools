"""sky130 ``capm.8`` and poly-resistor ``rpm.3`` / ``rpm.7`` rules (issue #10367).

Kept out of :mod:`.sky130` (per-file size ratchet); that module applies
:func:`apply` to ``DECK`` with a single line. The provenance builder is
passed in, so this module never imports :mod:`.sky130` back. It is listed in
``sky130.DRC_RULE_SOURCES``, so the rules are inside the deck identity (see
:mod:`.sky130_offgrid` for that contract).

Source: open-pdks ``f6eeac7d`` (the deck's own pin), the installed
``sky130A/libs.tech/klayout/drc/sky130A.lydrc`` -- ``capm.8`` on line 427,
``rpm.3`` on 309 and ``rpm.7`` on 313, all three inside the deck's ``FEOL``
block, which ships ``false``, and none of them in ``sky130A_mr.drc``.

Three further ids from the same report stay in ``UNMODELED_RULES``, each for
a capability this engine lacks. Measured 2026-12-22 against the pinned
``sky130A.lydrc`` with KLayout 0.30.12:

- ``poly.9``, ``poly.and(rpm.or(urpm).or(poly_rs)).separation(poly.or(difftap),
  0.48)``: the checked operand is an AND with a three-layer union and the
  other operand a three-layer union. ``DerivedLayer`` derives the checked
  side from two inputs and ``other_layer_subtract`` only carves layers out.
  The expression also reports nothing on its textbook violation: the clipped
  fragment's edges coincide with its parent poly's, and KLayout's default
  edge shielding suppresses every pair (``tests/
  test_drc_sky130_resistor_capm_rules.py`` pins it).
- ``licon.1b/c``: the legacy predicate keeps a resistor licon that has an
  edge of exactly 0.19um or 2.0um; the DRM asks 0.19um by 2.0um. Either form
  needs a whole-polygon selection by the polygon's own edge lengths, and the
  DRM form two rectangular bounds; ``layer_selection`` offers ``squares`` and
  the cut exemptions, and ``width`` + ``threshold_max_dbu`` bound one
  facing-edge width and the larger bounding-box side.
- ``hvnwell.8``: "min space between HV_nwell and any nwell on different
  nets". ``net_space`` takes one drawn layer, not an hvi-scoped derived
  region, and a net-blind 2.0um rule would flag same-net wells that
  ``nwell.2a`` lets sit 1.27um apart. The legacy expression has no net filter
  and, shielded the same way as ``poly.9``, reports nothing.
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance

CAPM, VIA = (89, 44), (68, 44)
RPM, POLY, POLY_RS, PSDM = (86, 20), (66, 20), (66, 13), (94, 20)


def capm_via_rule(provenance: Callable[[str, str], RuleProvenance]) -> DrcRule:
    """``capm.separation.via.1``: capm keeps 0.14um from via (68/44)."""
    return DrcRule(
        id="capm.separation.via.1",
        description="minimum capm (met3 MiM-cap top plate) separation from via",
        layer=CAPM,  # capm.drawing
        other_layer=VIA,  # via.drawing (met1-met2)
        check="separation",
        threshold_dbu=140,  # 0.14 um
        # sky130.lydrc rule "capm.8":
        #   capm.separation(via, 0.14, euclidian).polygons.without_area(0)
        # -> "capm.8 : min. capm spacing to via : 0.14um"
        # The via is 68/44 (met1-met2), below the met3 the plate sits on; capm.5
        # (transcribed as capm.separation.via3.1) is the via3 that lands the
        # plate. A separation check pairs facing edges only, so a via the
        # plate covers is not reported, here or by the source rule (the DRM
        # words the rule "no overlap"). Not transcribed literally; the
        # difference is strict: the source's ``polygons.without_area(0)``
        # drops the zero-area pair of a via abutting the plate, which this
        # deck reports.
        scope="capm",  # sky130.lydrc "capm.*" rule-id family (#566)
        provenance=provenance("sky130/klayout/sky130.lydrc", "capm.8"),
    )


def rpm_poly_rule(provenance: Callable[[str, str], RuleProvenance]) -> DrcRule:
    """``rpm.separation.poly.1``: rpm keeps 0.2um from poly outside it."""
    return DrcRule(
        id="rpm.separation.poly.1",
        description="minimum rpm (poly-resistor implant marker) separation from poly",
        layer=RPM,  # rpm.drawing
        other_layer=POLY,  # poly.drawing
        check="separation",
        threshold_dbu=200,  # 0.2 um
        # sky130.lydrc rule "rpm.7": rpm.separation(poly, 0.2, euclidian)
        # -> "rpm.7 : min. rpm spacing poly: 0.2um"
        # The resistor body is drawn under rpm and rpm.3 asks 0.2um of that;
        # poly rpm covers, or shares an edge with, has no edge facing the
        # marker and is clean here and in the source rule. A poly that
        # crosses the rpm boundary is rpm.8's finding, which stays unmodelled.
        scope="rpm",  # sky130.lydrc "rpm.*" rule-id family (#566)
        provenance=provenance("sky130/klayout/sky130.lydrc", "rpm.7"),
    )


def rpm_enclosure_rule(provenance: Callable[[str, str], RuleProvenance]) -> DrcRule:
    """``poly_rs.enclosed.rpm.1``: rpm encloses the resistor body by 0.2um."""
    return DrcRule(
        id="poly_rs.enclosed.rpm.1",
        description=(
            "minimum rpm enclosure of a poly resistor body (poly_rs on poly, in psdm)"
        ),
        layer=POLY_RS,  # poly.res (reporting identity; the region is derived)
        other_layer=RPM,  # rpm.drawing
        check="enclosed",
        threshold_dbu=200,  # 0.2 um
        # sky130.lydrc rule "rpm.3":
        #   rpm.enclosing(poly.and(poly_rs).and(psdm), 0.2, euclidian)
        # -> "rpm.3 : min. rpm enclosure of poly resistor : 0.2um"
        # Written from the resistor's side (``DerivedLayer`` derives the
        # checked region, not ``other_layer``): the checked region is
        # poly_rs & psdm (``sized_intersection`` at zero sizing), kept whole
        # for the polygons that touch poly. Not transcribed literally; the
        # difference is strict: the source clips its operand to poly, this
        # deck measures a poly_rs shape reaching past its poly whole, so the
        # part beyond poly is held to the enclosure too. Equal wherever
        # poly_rs lies on poly, as every sky130_fd_io poly_rs shape does. The
        # psdm term matters: those n+ ESD resistors draw no psdm, so they are
        # outside the operand here and in the source; dropping it would hold
        # every one of them to an rpm enclosure they never had. The source
        # reads rpm only: an xhigh resistor under urpm (79/20) is not
        # checked. The engine's escape term (a body that leaves rpm) is
        # additive, as for every enclosing/enclosed rule.
        derived_layer=DerivedLayer(
            base=POLY_RS,
            sized_by_um=0.0,
            intersect_with=PSDM,
            mode="sized_intersection",
            context_layers=(POLY,),
            context_sized_by_um=0.0,
            context="near",
        ),
        approximations=[
            {
                "class": "whole_polygon_selection",
                "description": (
                    "the source operand is poly & poly_rs & psdm, a clip; this "
                    "deck measures the whole poly_rs & psdm polygons that "
                    "touch poly, so a poly_rs shape reaching past its poly is "
                    "held to the rpm enclosure there too (strict)"
                ),
            }
        ],
        scope="rpm",  # sky130.lydrc "rpm.*" rule-id family (#566)
        provenance=provenance("sky130/klayout/sky130.lydrc", "rpm.3"),
    )


def apply(
    deck: list[DrcRule], provenance: Callable[[str, str], RuleProvenance]
) -> None:
    """Insert ``capm.separation.via.1`` after ``capm.separation.via3.1`` and
    the two rpm rules after ``rpm.width.1``."""
    at = next(i for i, r in enumerate(deck) if r.id == "capm.separation.via3.1")
    deck.insert(at + 1, capm_via_rule(provenance))
    at = next(i for i, r in enumerate(deck) if r.id == "rpm.width.1")
    deck[at + 1 : at + 1] = [rpm_poly_rule(provenance), rpm_enclosure_rule(provenance)]
