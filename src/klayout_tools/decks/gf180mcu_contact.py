"""gf180mcu's ``CO.7``: the COMP contact to gate Poly2 spacing (issue #11308).

``rule_decks/contact.rb`` checks, at 0.15 um,

    contact.and(comp).not(otp_mk).separation(tgate.not(otp_mk), 0.15.um,
    euclidian)

with ``tgate = poly2_drawn.and(comp).not(res_mk)`` from
``generic_layers.rb``. Every MOS source/drain contact is placed against this
rule, and until issue #11308 the curated deck ran ``CO.1``-``CO.4``/``CO.6``
but listed ``CO.7`` in ``coverage.unmodeled_rules``, so a clean curated run
passed a contact 0.14 um from its own gate.

Both operands are boolean combinations of drawn layers, which is why the
rule uses a :class:`~klayout_tools.decks.DerivedLayer` on each side:
``derived_layer`` for the contact (``"sized_intersection"`` with no sizing
is ``contact.and(comp)``) and :attr:`~klayout_tools.decks.DrcRule.
other_derived_layer` for the gate. Measuring against drawn ``poly2 -
res_mk`` instead would also reach field poly. ``subtract`` keeps the
``otp_mk`` exclusion on both operands; ``O.CO.7`` (``otp_mk.rb``) is a
separate rule and stays unmodeled. Unlike ``CO.3``/``CO.4``, ``CO.7`` has no
``SramCore`` exclusion.

Like :mod:`.gf180mcu_sab`, :mod:`.gf180mcu` calls :func:`contact_rules` with
its own provenance builder, so this module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rule built here stays inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from . import DerivedLayer, DrcRule, RuleProvenance

_COMP, _POLY2, _CONTACT = (22, 0), (30, 0), (33, 0)
_RES_MK, _OTP_MK = (110, 5), (173, 5)
_SCOPE = "7.12 Contact"


def contact_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """``CO.7`` as ``contact.separation.poly2.1``."""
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
        )
    ]
