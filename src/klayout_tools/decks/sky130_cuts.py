"""Named ``DrcRule.layer_selection`` operands of the sky130 deck, and its
contact-level two-adjacent-edges enclosure rules.

The operands: the ordinary licon.1 and ct.1_a/b size checks of
sky130A_mr.drc, and (issue #10366) the ``areaid_en & uhvi`` split of the
diff/tap corner-angle rules x.2 / x.2c and licon.7's isolated tap.

The rules: li.5, licon.7 and m1.5 (:func:`adjacent_cut_rules`, issue #10366),
kept out of :mod:`.sky130` for its per-file size ratchet; that module applies
:func:`apply` to ``DECK`` with a single line. The provenance builder is
passed in, so this module never imports :mod:`.sky130` back. It is listed in
``sky130.DRC_RULE_SOURCES``, so the rules are inside the deck identity (see
:mod:`.sky130_offgrid` for that contract).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .._layout import region
from . import DrcRule, RuleProvenance

if TYPE_CHECKING:
    import klayout.db as kdb

RPM, URPM = (86, 20), (79, 20)
PSDM, POLY, POLY_RS = (94, 20), (66, 20), (66, 13)
AREAID_CE = (81, 2)
AREAID_EN, UHVI = (81, 57), (74, 22)
DIFF = (65, 20)

ORDINARY_LICON = "sky130_ordinary_licon"
ORDINARY_MCON = "sky130_ordinary_mcon"
OUTSIDE_EN_UHVI = "sky130_outside_en_uhvi"
INSIDE_EN_UHVI = "sky130_inside_en_uhvi"
ISOLATED_TAP = "sky130_isolated_tap"

CUT_SELECTION_LAYERS = {
    ORDINARY_LICON: (RPM, URPM, PSDM, POLY, POLY_RS),
    ORDINARY_MCON: (AREAID_CE,),
    OUTSIDE_EN_UHVI: (AREAID_EN, UHVI),
    INSIDE_EN_UHVI: (AREAID_EN, UHVI),
    ISOLATED_TAP: (DIFF,),
}


def ordinary_licon(cell: kdb.Cell, cuts: kdb.Region) -> kdb.Region:
    """Subtract the precision-resistor region, retaining unmasked cut fragments."""
    layout = cell.layout()
    markers = region(layout, cell, RPM) | region(layout, cell, URPM)
    if markers.is_empty():
        return cuts
    resistor_poly = region(layout, cell, POLY).interacting(
        region(layout, cell, POLY_RS)
    )
    return cuts - (markers & region(layout, cell, PSDM) & resistor_poly)


def ordinary_mcon(cell: kdb.Cell, cuts: kdb.Region) -> kdb.Region:
    """Select entire non-ring contacts outside areaid:ce, including edge touches."""
    non_ring = cuts.merged().with_holes(0, 1, False)
    return non_ring.outside(region(cell.layout(), cell, AREAID_CE))


def en_uhvi_scope(cell: kdb.Cell, shapes: kdb.Region, *, inside: bool) -> kdb.Region:
    """``shapes.and(areaid_en.and(uhvi))`` (``inside``) or its ``.not``.

    The two operands sky130A.lydrc / sky130A_mr.drc give ``diff`` and ``tap``
    in the OFFGRID block: x.2 (90 degrees) outside the marker intersection
    and x.2c (45 degrees) inside it. A geometric clip, as upstream, so a
    shape straddling the marker is split there (itself uhvi.1 / extd.1).
    An absent marker layer is an empty region: everything is outside.
    """
    layout = cell.layout()
    marker = region(layout, cell, AREAID_EN) & region(layout, cell, UHVI)
    return shapes & marker if inside else shapes - marker


def isolated_tap(cell: kdb.Cell, taps: kdb.Region) -> kdb.Region:
    """Whole tap polygons that neither abut nor overlap diffusion.

    licon.7 is published for "isolated tap" (SkyWater periphery rule table).
    sky130A.lydrc's expression measures every tap, and so flags a tap butted
    against its source diffusion, where Magic's ``surround`` counts that
    diffusion as enclosure.
    """
    return taps.merged().not_interacting(region(cell.layout(), cell, DIFF))


_MR_DRC = "checks/tech-files/sky130A_mr.drc"
_LYDRC = "sky130/klayout/sky130.lydrc"


def adjacent_cut_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[tuple[str, DrcRule]]:
    """``(containment sibling id, rule)`` for li.5, licon.7 and m1.5.

    Each flags a cut with two *adjacent* edges both enclosed by less than
    the margin, a flush (zero-margin) edge included; one short side or two
    opposite short sides are legal (``drc._run_enclosing_adjacent_check``).
    licon.7 takes that function's opposite-edge form, its own source's, which
    differs where a tap steps along a side of the cut.
    The sibling ``enclosing`` rule catches escapes. A partly escaping cut
    can trigger both rules if it also has two adjacent short edges.
    All three are periphery rules (flag P), so
    ``areaid:ce`` cuts are dropped; ring-shaped cuts are not excluded
    upstream, so they are not here.
    """
    return [
        (
            "met1.enclosing.mcon.1",
            DrcRule(
                id="met1.enclosing_adjacent.mcon.1",
                description=(
                    "minimum met1 enclosure of mcon on two adjacent edges (0.06 um)"
                ),
                layer=(68, 20),  # met1.drawing
                other_layer=(67, 44),  # mcon.drawing
                other_layer_subtract=(AREAID_CE,),  # `mcon.not(areaid_ce)`
                check="enclosing_adjacent",
                threshold_dbu=60,  # 0.06 um
                # sky130A_mr.drc rule "m1.5" (its `backend_flow = AL` branch),
                # on `mconnotace` -> "m1.5 : min. m1 enclosure of mcon of 2
                # adjacent edges : 0.06um".
                scope="m1",  # sky130A_mr.drc "m1.*" rule-id family (#566)
                provenance=provenance(_MR_DRC, "m1.5"),
            ),
        ),
        (
            "tap.enclosing.licon.1",
            DrcRule(
                id="tap.enclosing_adjacent.licon.1",
                description=(
                    "minimum isolated-tap enclosure of licon1 on one pair of "
                    "opposite edges (0.12 um)"
                ),
                layer=(65, 44),  # tap.drawing
                layer_selection=ISOLATED_TAP,  # tap polygons not abutting diff
                other_layer=(66, 44),  # licon1.drawing
                other_layer_subtract=(AREAID_CE,),  # periphery only
                check="enclosing_adjacent",
                opposite_pair_cut_dbu=170,  # licon.1's 0.17 um side
                threshold_dbu=120,  # 0.12 um
                # sky130.lydrc rule "licon.7":
                #   licon_edges_with_less_enclosure_tap =
                #     tap.enclosing(licon, 0.12, projection).second_edges
                #   opposite1 = (licon.edges - licon_edges_with_less_enclosure_tap)
                #     .width(0.17 + 1.dbu, projection).polygons
                #   licon.not_interacting(opposite1).output("licon.7", ...)
                # -> "licon.7 : min. tap enclosure of licon by one of 2
                #    opposite edges : 0.12um": a cut passes when one pair of
                # opposite edges is enclosed somewhere along a common span.
                # `opposite_pair_cut_dbu` selects that predicate. The short-
                # corner form sky130A_mr.drc gives li.5/m1.5 agrees only while
                # each side's margin is constant: it passes a stepped tap
                # short on part of every side, and flags one short on part of
                # two adjacent sides. sky130A_mr.drc has no licon.7 at all.
                #
                # Operands narrower than that expression, which sky130A.lydrc
                # keeps switched off (`FEOL = false`) and which flags the
                # PDK's own cells (8580 cuts in a sky130_sram_1kbyte macro,
                # 352 in 80 sky130_fd_pr__rf_* FETs, every one in a tap
                # butted against diff). The rule table publishes licon.7 for
                # "isolated tap", periphery only: `ISOLATED_TAP` keeps the
                # tap polygons that do not abut diff, and areaid:ce cuts are
                # dropped. Both libraries are clean on that scope. Not
                # checked: a butted tap's other sides, which Magic holds to
                # 0.12 um (its `surround` counts the butted diff as
                # enclosure).
                approximations=[
                    {
                        "class": "whole_polygon_selection",
                        "description": (
                            "licon.7 checks isolated tap only. If any part of a tap "
                            "touches diffusion, all contacts on that tap are excluded."
                        ),
                    }
                ],
                scope="licon",  # sky130.lydrc "licon.*" rule-id family (#566)
                provenance=provenance(_LYDRC, "licon.7"),
            ),
        ),
        (
            "li1.enclosing.licon1.1",
            DrcRule(
                id="li1.enclosing_adjacent.licon1.1",
                description=(
                    "minimum li1 enclosure of licon1 on two adjacent edges (0.08 um)"
                ),
                layer=(67, 20),  # li1.drawing
                other_layer=(66, 44),  # licon1.drawing
                other_layer_subtract=(AREAID_CE,),  # `licon.not(areaid_ce)`
                check="enclosing_adjacent",
                threshold_dbu=80,  # 0.08 um
                # sky130A_mr.drc rule "li.5":
                #   li.enclosing(licon_peri, 0.08, projection).second_edges
                #     -> .width(angle_limit(100.0), 1.dbu)
                #     -> licon_peri.interacting(...)
                # -> "li.5 : min. li enclosure of licon of 2 adjacent edges :
                #    0.08um". Zero findings on this repo's sky130 corpus,
                # where a plain 0.08 um check flags thousands (see
                # `li1.enclosing.licon1.1`).
                scope="li",  # sky130A_mr.drc "li.*" rule-id family (#566)
                provenance=provenance(_MR_DRC, "li.5"),
            ),
        ),
    ]


def apply(
    deck: list[DrcRule], provenance: Callable[[str, str], RuleProvenance]
) -> None:
    """Insert each rule right after its containment sibling."""
    for sibling, rule in adjacent_cut_rules(provenance):
        at = next(i for i, r in enumerate(deck) if r.id == sibling)
        deck.insert(at + 1, rule)
