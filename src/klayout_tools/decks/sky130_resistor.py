"""sky130 poly-resistor rules: ``rpm.3`` / ``rpm.7`` (issue #10367), the
marked-body and slot rules of issue #11358, and ``licon.15`` (issue #11397).

Kept out of :mod:`.sky130` (per-file size ratchet); that module applies
:func:`apply` to ``DECK`` with a single line. The provenance builder is
passed in, so this module never imports :mod:`.sky130` back. It is listed in
``sky130.DRC_RULE_SOURCES``, so the rules are inside the deck identity (see
:mod:`.sky130_offgrid` for that contract).

Source: open-pdks ``f6eeac7d`` (the deck's own pin), the installed
``sky130A/libs.tech/klayout/drc/sky130A.lydrc`` lines 309-314 (``rpm``) and
364-366 (``licon``). Every rule is in the legacy deck's disabled
``FEOL`` block; the published tables are google/skywater-pdk ``7198cf64711``
``docs/rules/periphery/p029-rpm_dotdash.csv`` and ``p034-licon_dotdash.csv``.

The rules added for #11358 read an operand that is a boolean clip of two or
three layers, through the ``region_spec`` check kinds of
:mod:`klayout_tools.drc_operand`:

- ``rpm.4`` / ``rpm.5`` measure ``psdm`` (0.11um) and ``npc`` (0.095um)
  around ``poly & poly_rs & rpm``, the legacy operand. The published
  ``prec_resistor`` is ``rpm AND (poly overlapping poly.rs) AND psdm``: with
  the ``psdm`` term, ``rpm.4`` would ask ``psdm`` to enclose part of itself,
  and a resistor drawn without ``psdm`` would leave nothing to check, so the
  published operand cannot be the measured one for ``rpm.4``. This deck
  follows the legacy clip and reports a missing ``psdm`` or ``npc`` as the
  escape it is (declared ``source_operand`` in
  ``coverage.approximated_rules``). A head only partly under ``rpm`` is
  measured under ``rpm`` only, as in the source.
- ``rpm.8`` is ``rpm.and(poly).edges.not(poly.edges)``: an edge of the clip
  that is not an edge of the drawn ``poly`` is where ``poly`` crosses the
  ``rpm`` boundary. ``poly`` inside ``rpm``, flush with it, or disjoint from
  it leaves no such edge.
- ``licon.2b`` / ``.2c`` / ``.2d`` take the legacy resistor licon,
  ``licon & poly.interacting(poly_rs) & rpm``. Its slots are the contacts
  with a 2.0um edge, the legacy slot selector
  (``licon.interacting(<2.0um edges>)``); the 0.19um width of the published
  ``slotted_licon`` is ``licon.1b``'s to check, so an off-width slot is
  still spaced. The 0.19um edges keep 0.35um from each other (``licon.2b``).
  Those edges are selected on every resistor licon, whatever its length, so
  ``.2b`` also spaces 0.19um contacts that are no published ``slotted_licon``
  (declared ``source_operand``).
  The legacy ``licon.2c`` separates the slots from every resistor licon,
  squares included, with no exemption for the pair of 0.19um edges. That
  second operand holds the slots themselves, so under KLayout's default edge
  shielding the pinned predicate can report nothing for two slots side by
  side, or a slot beside a square, 0.505um apart inside the marked poly. The
  published rules are "min spacing between two slotted_licon, except for
  rule licon.2b" (``.2c``) and "between a slotted_licon and 0.17um square
  licon" (``.2d``). This deck follows the published split, declared
  ``published_semantics``: ``.2c`` spaces slot from slot (0.51um on every
  edge pair but the two 0.19um edges), and ``.2d`` is the legacy line plus
  the slot-to-non-slot pairs inside the marked poly. ``sky130A_mr.drc``'s
  ``prec_resistor`` (line 748) adds ``urpm`` and ``psdm`` to the exemption
  operand; the ``licon.2*`` lines do not, and neither does this deck.
- ``licon.15`` measures ``npc`` 0.1um around ``licon & poly``, the legacy
  operand, a missing ``npc`` included. The published ``poly_licon`` also
  drops a licon on ``diff`` or ``tap``; ``licon.14``/``licon.17`` keep those
  off ``poly`` (declared ``source_operand``). ``klt gen`` draws the ``npc``
  itself: every generator that lands a licon on poly caps it (``mos_array``,
  ``diff_pair``, ``esd_device``, ``res_array`` in every flavour), and a
  contact some other party lands on a bare-poly gate port is that party's to
  cap (issue #11397).

Not transcribed, and staying in ``UNMODELED_RULES``: the ``urpm`` forms of
``rpm.3`` / ``rpm.7`` (no published rule or runset id names them: the
published table scopes both to ``rpm``, and ``sky130A_mr.drc`` line 748 only
uses ``urpm`` to exempt a licon), ``rpm.1h`` / ``rpm.1i`` (one licon per
``xhrpoly_0p69`` terminal, two per ``xhrpoly_1p41``: the limit needs the
device's width class, a per-device classification no ``DrcRule`` primitive
makes, and neither pinned runset checks it) and ``licon.18`` (the published
"Npc must enclose poly_licon" is the zero-margin form of ``licon.15``; the
legacy line 397 instead reports every ``npc`` polygon that touches no
``licon & poly`` -- every transistor gate -- which contradicts the text).

The following three legacy FEOL checks stay in ``UNMODELED_RULES``, each for
a capability this engine lacks. Measured 2026-12-22 against the pinned
``sky130A.lydrc`` with KLayout 0.30.12:

- ``poly.9``, ``poly.and(rpm.or(urpm).or(poly_rs)).separation(poly.or(difftap),
  0.48)``: the checked operand is an AND with a three-layer union and the
  other operand a three-layer union. ``DerivedLayer`` derives the checked
  side from two inputs and ``other_layer_subtract`` only carves layers out.
  The expression also reports nothing on its textbook violation: the clipped
  fragment's edges coincide with its parent poly's, and KLayout's default
  edge shielding suppresses every pair (``tests/
  test_drc_sky130_resistor_rules.py`` pins it).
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

from ..drc_check_kinds import (
    EDGE_LENGTH_SPACE,
    EDGE_STRADDLE,
    OPERAND_ENCLOSED,
    OPERAND_SEPARATION,
)
from ..drc_operand_spec import OperandSpec
from . import DerivedLayer, DrcRule, RuleProvenance

RPM, URPM, POLY, POLY_RS, PSDM = (86, 20), (79, 20), (66, 20), (66, 13), (94, 20)
NPC, LICON = (95, 20), (66, 44)

_LYDRC = "sky130/klayout/sky130.lydrc"

#: ``poly & poly_rs & rpm``: the resistor body under its marker, the operand
#: ``sky130A.lydrc`` lines 310-311 measure for ``rpm.4`` / ``rpm.5``.
_MARKED_BODY = OperandSpec(clip=(POLY, POLY_RS, RPM))

#: ``licon & poly.interacting(poly_rs) & rpm``: a precision-resistor licon,
#: the operand of lines 364-366 (``licon.2b`` / ``.2c`` / ``.2d``). A slot
#: is one with a 2.0um edge (``licon.1c``), which ``licon.2d`` also spaces
#: from the resistor licon that are no slot.
_RESISTOR_LICON = OperandSpec(
    clip=(LICON, POLY, RPM), select=(POLY, POLY_RS), slot_length_um=2.0
)

#: The same licon with the slot's short edge (``licon.1b``: 0.19um) named,
#: which ``licon.2b`` selects.
_RESISTOR_SHORT_EDGE = OperandSpec(
    clip=(LICON, POLY, RPM), select=(POLY, POLY_RS), edge_length_um=0.19
)

#: The slots alone, less their pairs of 0.19um edges (``licon.2c``).
_RESISTOR_SLOT = OperandSpec(
    clip=(LICON, POLY, RPM),
    select=(POLY, POLY_RS),
    edge_length_um=0.19,
    slot_length_um=2.0,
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


def marked_body_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """``rpm.4``, ``rpm.5`` and ``rpm.8``: psdm and npc around the marked
    body, and poly not straddling the marker."""
    source_operand = {
        "class": "source_operand",
        "description": (
            "the published prec_resistor also intersects psdm and selects "
            "whole poly polygons overlapping poly.rs; this deck measures the "
            "legacy clip poly & poly_rs & rpm. Stricter: a resistor drawn "
            "without psdm or npc is reported. Looser: where poly_rs or rpm "
            "covers only part of a resistor, the rest is not measured, so a "
            "clean report can hide a published enclosure failure there"
        ),
    }
    enclosed = [
        DrcRule(
            id=f"poly_rs.enclosed.{name}.1",
            description=(
                f"minimum {name} enclosure of a marked poly resistor body "
                "(poly & poly_rs & rpm)"
            ),
            layer=POLY_RS,  # poly.res (reporting identity; the region is derived)
            check=OPERAND_ENCLOSED,
            threshold_dbu=threshold,
            other_layer=cover,
            # sky130A.lydrc rule "rpm.4":
            #   psdm.enclosing(poly.and(poly_rs).and(rpm), 0.11, euclidian)
            # -> "rpm.4 : min. psdm enclosure of poly resistor : 0.11um"
            # and rule "rpm.5":
            #   npc.enclosing(poly.and(poly_rs).and(rpm), 0.095, euclidian)
            # -> "rpm.5 : min. npc enclosure of poly resistor : 0.095um"
            # Unlike an "enclosed" rule, a cover absent from the stream is
            # an empty region here and every body polygon is reported.
            region_spec=_MARKED_BODY,
            approximations=[source_operand],
            scope="rpm",  # sky130.lydrc "rpm.*" rule-id family (#566)
            provenance=provenance(_LYDRC, rule_id),
        )
        for name, cover, threshold, rule_id in (
            ("psdm", PSDM, 110, "rpm.4"),  # 0.11 um
            ("npc", NPC, 95, "rpm.5"),  # 0.095 um
        )
    ]
    straddle = DrcRule(
        id="rpm.straddle.poly.1",
        description="poly must not straddle rpm (the poly-resistor implant marker)",
        layer=RPM,  # rpm.drawing
        check=EDGE_STRADDLE,
        other_layer=POLY,  # poly.drawing
        threshold_dbu=0,  # unused: an edge difference, not a distance
        # sky130A.lydrc rule "rpm.8": rpm.and(poly).edges.not(poly.edges)
        # -> "rpm.8 : poly must not straddle rpm"
        scope="rpm",  # sky130.lydrc "rpm.*" rule-id family (#566)
        provenance=provenance(_LYDRC, "rpm.8"),
    )
    return [*enclosed, straddle]


def slot_rules(provenance: Callable[[str, str], RuleProvenance]) -> list[DrcRule]:
    """``licon.2b`` / ``licon.2c`` / ``licon.2d``: the spacing of a
    precision-resistor slot. Each reports on ``licon1.drawing`` (the
    reporting identity; the region is the derived slot) in the ``licon``
    rule-id family."""
    short_edges = DrcRule(
        id="licon.slot_edge.space.1",
        description=(
            "minimum spacing between the 0.19um edges of precision-resistor licon"
        ),
        layer=LICON,
        check=EDGE_LENGTH_SPACE,
        threshold_dbu=350,  # 0.35 um
        region_spec=_RESISTOR_SHORT_EDGE,
        approximations=[
            {
                "class": "source_operand",
                "description": (
                    "the published rule spaces two slotted_licon (0.19um by "
                    "2.0um); this deck, like the legacy line, selects every "
                    "0.19um edge of a resistor licon whatever the contact's "
                    "length, so it also reports contacts that are no "
                    "slotted_licon, such as two 0.19um by 1.0um ones (stricter)"
                ),
            }
        ],
        # sky130A.lydrc rule "licon.2b":
        #   licon.and(poly.interacting(poly_rs).and(rpm)).edges
        #     .with_length(0.19).space(0.35, euclidian)
        # -> "licon.2b : min. licon 0.19um edge on resistor spacing : 0.35um"
        scope="licon",  # sky130.lydrc "licon.*" rule-id family (#566)
        provenance=provenance(_LYDRC, "licon.2b"),
    )
    slots = DrcRule(
        id="licon.slot.separation.1",
        description=(
            "minimum spacing between precision-resistor licon slots except across "
            "their 0.19um edges"
        ),
        layer=LICON,
        check=OPERAND_SEPARATION,
        threshold_dbu=510,  # 0.51 um
        region_spec=_RESISTOR_SLOT,
        # sky130A.lydrc rule "licon.2c":
        #   licon.interacting(<resistor licon>.edges.with_length(2.0))
        #     .separation(<resistor licon>, 0.51, euclidian)
        # -> "licon.2c : min. licon 2.0um edge on resistor spacing : 0.51um"
        # Published: "Min spacing between two slotted_licon (except for rule
        # licon.2b), 0.510um". No other_layer: the slots against each other,
        # less the pairs of two 0.19um edges licon.2b allows.
        approximations=[
            {
                "class": "published_semantics",
                "description": (
                    "the legacy line separates every slot from every resistor "
                    "licon with no exemption for the pair of 0.19um edges, and "
                    "under KLayout's default edge shielding can miss pairs "
                    "inside the marked poly; this deck enforces the published "
                    "text, 0.51um between two slots (resistor licon with a "
                    "2.0um edge) on every edge pair but the two 0.19um edges "
                    "licon.2b allows at 0.35um; slot-to-square pairs are "
                    "licon.2d's"
                ),
            }
        ],
        scope="licon",  # sky130.lydrc "licon.*" rule-id family (#566)
        provenance=provenance(_LYDRC, "licon.2c"),
    )
    other_licon = DrcRule(
        id="licon.slot.separation.licon.1",
        description=(
            "minimum spacing between precision-resistor licon and other licon"
        ),
        layer=LICON,
        check=OPERAND_SEPARATION,
        threshold_dbu=510,  # 0.51 um
        other_layer=LICON,  # licon1.drawing, minus the slots themselves
        region_spec=_RESISTOR_LICON,
        # sky130A.lydrc rule "licon.2d":
        #   <resistor licon>.separation(licon.not(<resistor licon>), 0.51)
        # -> "licon.2d : min. licon on resistor spacing other licon : 0.51um"
        # Published: "Min spacing between a slotted_licon and 0.17um square
        # licon", wherever the square is: the spec's slot length adds the
        # squares inside the marked poly, which the legacy line leaves to
        # licon.2c, whose shielded separation can miss them.
        approximations=[
            {
                "class": "published_semantics",
                "description": (
                    "beside the legacy line (resistor licon against every "
                    "licon outside it), a slot is spaced from a non-slot "
                    "resistor licon, as the published slot-to-square rule "
                    "asks; the legacy deck leaves that pair to licon.2c, which "
                    "under KLayout's default edge shielding can miss it"
                ),
            }
        ],
        scope="licon",  # sky130.lydrc "licon.*" rule-id family (#566)
        provenance=provenance(_LYDRC, "licon.2d"),
    )
    return [short_edges, slots, other_licon]


def poly_licon_rule(provenance: Callable[[str, str], RuleProvenance]) -> DrcRule:
    """``licon.15``: npc encloses a poly licon by 0.1um."""
    return DrcRule(
        id="licon.enclosed.npc.1",
        description="minimum npc enclosure of poly licon (licon on poly)",
        layer=LICON,  # licon1.drawing (reporting identity; the region is derived)
        check=OPERAND_ENCLOSED,
        threshold_dbu=100,  # 0.1 um
        other_layer=NPC,  # npc.drawing
        # sky130A.lydrc rule "licon.15": npc.enclosing(licon.and(poly), 0.1, euclidian)
        # -> "licon.15 : min. npc enclosure of poly-licon : 0.1um"
        region_spec=OperandSpec(clip=(LICON, POLY)),
        approximations=[
            {
                "class": "source_operand",
                "description": (
                    "the published poly_licon also drops a licon on diff or "
                    "tap; this deck measures the legacy licon & poly, and a "
                    "poly licon with no npc at all is reported (strict)"
                ),
            }
        ],
        scope="licon",  # sky130.lydrc "licon.*" rule-id family (#566)
        provenance=provenance(_LYDRC, "licon.15"),
    )


def apply(
    deck: list[DrcRule], provenance: Callable[[str, str], RuleProvenance]
) -> None:
    """Insert the resistor rules after the rpm width check."""
    at = next(i for i, r in enumerate(deck) if r.id == "rpm.width.1")
    deck[at + 1 : at + 1] = [
        rpm_poly_rule(provenance),
        rpm_enclosure_rule(provenance),
        *marked_body_rules(provenance),
        *slot_rules(provenance),
        poly_licon_rule(provenance),
    ]
