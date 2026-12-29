"""gf180mcu's ``contact.rb`` rules beyond ``CO.1``-``CO.4``/``CO.6``: ``CO.7``
(issue #11308) and ``CO.5a``/``CO.5b``, ``CO.6a``/``CO.6b`` (issue #11309).

``CO.7`` is the COMP contact to gate Poly2 spacing. ``rule_decks/contact.rb``
checks, at 0.15 um,

    contact.and(comp).not(otp_mk).separation(tgate.not(otp_mk), 0.15.um,
    euclidian)

with ``tgate = poly2_drawn.and(comp).not(res_mk)`` from
``generic_layers.rb``. Every MOS source/drain contact is placed against this
rule, and until issue #11308 the curated deck listed ``CO.7`` in
``coverage.unmodeled_rules``, so a clean curated run passed a contact
0.14 um from its own gate.

Both operands are boolean combinations of drawn layers, which is why
``contact.separation.poly2.1`` uses a :class:`~klayout_tools.decks.DerivedLayer`
on each side: ``derived_layer`` for the contact (``"sized_intersection"`` with
no sizing is ``contact.and(comp)``) and
:attr:`~klayout_tools.decks.DrcRule.other_derived_layer` for the gate.
Measuring against drawn ``poly2 - res_mk`` instead would also reach field
poly. ``subtract`` keeps the ``otp_mk`` exclusion on both operands;
``O.CO.7`` (``otp_mk.rb``) is a separate rule and stays unmodeled. Unlike
``CO.3``/``CO.4``, ``CO.7`` has no ``SramCore`` exclusion.

The four rules of issue #11309 were disclosed the same way until a clean
curated run passed a contact 0.03 um from the end of a 0.30 um Metal1 line:

- ``CO.5a``/``CO.5b``: ``ncomp.interacting(pcomp).not_overlapping(pcomp)``,
  the N+ diffusion butted against P+ (and mirrored), must enclose every
  contact touching it by 0.10 um. Three layers make the enclosure, so
  ``check="butted_enclosed"`` with a ``ButtedDiffusionSpec`` resolves them
  itself (:mod:`klayout_tools.drc_butted_enclosed`). ``CO.9``, the contact
  straddling the butting edge, is a separate rule and stays unmodeled.
- ``CO.6a``: a Metal1 line at most 0.34 um wide (sides at least 0.24 um
  long) must extend 0.06 um past a contact at its end;
  ``check="eol_overlap"`` (:mod:`klayout_tools.drc_eol_overlap`). No
  ``SramCore`` exclusion.
- ``CO.6b``: a contact side Metal1 overlaps by under 0.04 um puts 0.06 um
  on the adjacent sides, the ``Vn.3d`` statement on a contact. It is the
  existing ``check="via_side_overlap"`` (:mod:`.gf180mcu_via_side_overlap`)
  with ``DrcRule.other_layer_subtract`` for ``contact.not(sramcore)`` and
  ``ViaSideOverlapSpec.marker_enlarge_um`` for the runset's
  ``.polygons(0.001.um)``, which joins a short adjacent side's strip to its
  cut where the via rules report two markers.

Like ``CO.6``, ``CO.6a``/``CO.6b`` read drawn Metal1 (34/0) alone; the
runset's ``metal1`` includes dummy Metal1 (34/4).

Like :mod:`.gf180mcu_sab`, :mod:`.gf180mcu` calls :func:`contact_rules` with
its own provenance builder, so this module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from ..drc_butted_enclosed_spec import ButtedDiffusionSpec
from ..drc_eol_overlap import EolOverlapSpec
from ..drc_via_side_overlap import ViaSideOverlapSpec
from . import DerivedLayer, DrcRule, RuleProvenance

_COMP, _POLY2, _CONTACT = (22, 0), (30, 0), (33, 0)
_METAL1, _NPLUS, _PPLUS = (34, 0), (32, 0), (31, 0)
_RES_MK, _OTP_MK, _SRAMCORE = (110, 5), (173, 5), (108, 5)
_SCOPE = "7.12 Contact"


def contact_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """``CO.7``, then ``CO.5a``/``CO.5b`` and ``CO.6a``/``CO.6b``."""
    return [
        DrcRule(
            id="contact.separation.poly2.1",
            description=(
                "minimum COMP contact spacing to the gate Poly2 crossing that COMP"
            ),
            layer=_CONTACT,  # the subject; reports as Contact
            check="separation",
            threshold_dbu=150,  # 0.15 um
            derived_layer=DerivedLayer(
                base=_COMP,
                sized_by_um=0.0,  # unsized: `contact.and(comp)`
                intersect_with=_CONTACT,
                subtract=(_OTP_MK,),  # `.not(otp_mk)`
            ),
            other_derived_layer=DerivedLayer(
                base=_POLY2,
                sized_by_um=0.0,  # unsized: `tgate = poly2_drawn.and(comp)`
                intersect_with=_COMP,
                subtract=(_RES_MK, _OTP_MK),  # `.not(res_mk)`, then `.not(otp_mk)`
            ),
            scope=_SCOPE,
            # contact.rb "CO.7": "Space from COMP contact to Poly2 on COMP
            # -> 0.15µm". No `SramCore` exclusion, unlike CO.3/CO.4.
            provenance=provenance("contact", "CO.7"),
        ),
        *(
            DrcRule(
                id=f"contact.butted_enclosed.{stem}.1",
                description=(
                    f"minimum {name} overlap of a contact on COMP butted N+/P+"
                ),
                layer=_CONTACT,  # the cut; reports as Contact
                check="butted_enclosed",
                threshold_dbu=100,  # 0.10 um
                # contact.rb "CO.5a"/"CO.5b": `ncomp.interacting(pcomp)
                # .not_overlapping(pcomp)` (mirrored) encloses each contact
                # touching it, euclidian.
                region_spec=ButtedDiffusionSpec(
                    diffusion=_COMP, implant=implant, other_implant=other
                ),
                scope=_SCOPE,
                provenance=provenance("contact", rule_id),
            )
            for rule_id, stem, name, implant, other in (
                ("CO.5a", "nplus", "Nplus", _NPLUS, _PPLUS),
                ("CO.5b", "pplus", "Pplus", _PPLUS, _NPLUS),
            )
        ),
        DrcRule(
            id="metal1.eol_overlap.contact.1",
            description=(
                "minimum metal1 overlap of a contact at the end of a metal1 line "
                "at most 0.34um wide"
            ),
            layer=_METAL1,  # the conductor; reports as Metal1
            other_layer=_CONTACT,  # Contact
            check="eol_overlap",
            threshold_dbu=60,  # 0.06 um past the line end
            # contact.rb "CO.6a": `metal1.width(0.34.um + 1.dbu)
            # .with_length(0.24.um, nil, both)` selects the line, its end
            # edges are `metal1.edges.with_length(nil, 0.34.um)` between the
            # two sides. No `SramCore` exclusion.
            eol_overlap_spec=EolOverlapSpec(
                narrow_width_dbu=340, side_length_dbu=240, eol_length_dbu=340
            ),
            scope=_SCOPE,
            provenance=provenance("contact", "CO.6a"),
        ),
        DrcRule(
            id="metal1.via_side_overlap.contact.1",
            description=(
                "minimum metal1 overlap of contact on the sides adjacent to a "
                "side under 0.04um"
            ),
            layer=_METAL1,  # the conductor; reports as Metal1
            other_layer=_CONTACT,  # Contact
            check="via_side_overlap",
            threshold_dbu=60,  # 0.06 um
            via_side_overlap_spec=ViaSideOverlapSpec(
                trigger_dbu=40, marker_enlarge_um=0.001
            ),
            # contact.rb "CO.6b" is via.rb's "Vn.3d" on `contact.not(sramcore)`,
            # its `.polygons(0.001.um)` a one-database-unit marker enlargement.
            other_layer_subtract=(_SRAMCORE,),
            scope=_SCOPE,
            provenance=provenance("contact", "CO.6b"),
        ),
    ]
