"""gf180mcu's MetalTop width and spacing, bound to the built stack's top metal
per PDK variant (issues #10758, #10794).

``MT.1``/``MT.2a`` govern *MetalTop* -- the top metal of whichever stack was
built, not one fixed drawing layer -- and each publishes two values selected
by the MetalTop thickness option (``google/gf180mcu-pdk`` ``de3240d``,
``docs/physical_verification/design_manual/tables_clear/24_MetalTop_61.csv``:
``MT.1`` Width ``0.36/0.44*``, ``MT.2a`` Space ``0.38/0.46*``). The PDK's own
KLayout deck binds both at run time. ``klayout/drc/options.rb``'s variant
table selects the stack and the thickness:

===========  ===========  =============
Variant      metal_top    metal_level
===========  ===========  =============
gf180mcuA    30K          3LM
gf180mcuB    11K          4LM
gf180mcuC    9K           5LM
gf180mcuD    11K          5LM
gf180mcuE    9K           6LM
gf180mcuF    9K           6LM
===========  ===========  =============

``generic_layers.rb``'s ``METAL_STACK_MAP`` makes ``top_metal`` ``metal4`` for
``4LM``, ``metal5`` for ``5LM`` and ``metaltop`` for ``6LM``, and
``rule_decks/metaltop.rb``'s ``'9K', '11K'`` branch measures
``top_metal.width(0.44.um)`` and ``top_metal.space(0.46.um)``. ``metal.rb``
runs each numbered ``Mn.*`` deck only below the top metal, so on these
variants ``MT.1``/``MT.2a`` are the top metal's own width and spacing limits.
The ``'6K'`` branch belongs to no named variant, and the ``'30K'`` branch
defers to ``metaltop_30k.rb`` and its ``MT30.*`` rules (the CSV at ``de3240d``
as cited 2026-12-23; the variant table, the stack map and the three rule
decks re-read on the open_pdks ``f6eeac7d`` install, and the limits re-run
through ``klt drc --engine klayout`` on B, E and F, 2026-12-24).

:mod:`.gf180mcu`'s own ``metaltop.width.1``/``metaltop.space.1`` carry the 6K
column on the MetalTop drawing layer ``(53, 0)``, which only a 6LM layout
draws, at a value no variant selects. Metal4 and Metal5 were therefore left
to ``metal4.width.1``/``metal4.space.1`` and ``metal5.width.1``/
``metal5.space.1`` (0.28 um): a 0.28 um top-metal route passed here and
failed the foundry deck, with both ``MT.*`` rules reading as ordinary
inapplicable work; a 0.36 um MetalTop route passed where the foundry deck
measures 0.44 um. :func:`deck_for_variant` rebinds the two rule ids to the
variant's top metal at the 9K/11K column when a run's resolved PDK variant is
one of B to F. The ids, scopes and ``MT.1``/``MT.2a`` provenance stay as they
are, so ``--rules`` selectors, waivers and the native crosscheck keep naming
the same rules; ``klt drc`` reports the rebind in ``coverage.variant_rules``.

Any other variant, and no variant at all, leaves the deck untouched: with no
``--pdk``/``--pdk-root`` the built stack is unknown, and ``gf180mcuA``'s top
metal (Metal3 at 30K) is governed by ``MT30.*``, which stays unmodeled, as do
``MT.2b``/``MT.3``/``MT.4``. Such a run no longer reads as full coverage:
:data:`VARIANT_RULES` says what was not applied, and ``klt drc`` reports
it in ``coverage.unbound_variant_rules``.

This module never imports :mod:`.gf180mcu` back: ``decks.get_deck`` finds
:func:`deck_for_variant` on it by name, and
:mod:`~klayout_tools.decks.variant_rules` :data:`VARIANT_RULES`.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rebind stays inside the deck identity (#6741);
``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

import dataclasses
from typing import NamedTuple

from . import DrcRule
from .variant_rules import VariantRules


class _TopMetal(NamedTuple):
    """Where a variant draws its top metal, and at which thickness."""

    layer: tuple[int, int]
    name: str
    thickness: str


#: Each variant whose top metal ``MT.1``/``MT.2a`` bind at 9K/11K -> where it
#: is drawn. Keyed by the exact variant name, like the generator's own
#: ``pdk_top_metal_floors`` tables. gf180mcuA (3LM, 30K) is absent: its top
#: metal is governed by ``MT30.*``, not by these rules.
TOP_METAL: dict[str, _TopMetal] = {
    "gf180mcuB": _TopMetal((46, 0), "Metal4", "11K"),
    "gf180mcuC": _TopMetal((81, 0), "Metal5", "9K"),
    "gf180mcuD": _TopMetal((81, 0), "Metal5", "11K"),
    "gf180mcuE": _TopMetal((53, 0), "MetalTop", "9K"),
    "gf180mcuF": _TopMetal((53, 0), "MetalTop", "9K"),
}

#: The rule ids rebound, each with the measurement its description names and
#: its ``'9K'``/``'11K'`` threshold in the deck's nominal dbu
#: (``gf180mcu.NOMINAL_DBU_UM``), which ``run_drc`` rescales against the
#: layout's own dbu like every other threshold.
_TOP_METAL_RULES: dict[str, tuple[str, int]] = {
    "metaltop.width.1": ("width", 440),  # MT.1, 0.44 um
    "metaltop.space.1": ("spacing", 460),  # MT.2a, 0.46 um
}

_NO_PDK_NOTE = (
    "No PDK variant was resolved, so the top metal of the built stack is "
    "unknown: Metal3, Metal4 and Metal5 are not checked against MT.1/MT.2a, "
    "and a drawn MetalTop is checked at the static 6K values, which no "
    "gf180mcu variant selects."
)

_UNBOUND_NOTES = {
    "gf180mcuA": (
        "gf180mcuA is a 3LM stack at 30K: its top metal, Metal3 (42/0), is "
        "held by the foundry deck to the MT30.* rules, which this deck does "
        "not model, so MT.1/MT.2a do not apply to it."
    ),
}


def deck_for_variant(deck: list[DrcRule], variant: str) -> list[DrcRule]:
    """Return ``deck`` with the MetalTop rules bound to ``variant``'s top
    metal, or ``deck`` itself for a variant with no entry in :data:`TOP_METAL`.

    Deck order and length are preserved and every other rule object is
    passed through unchanged, so a rebound deck stands in for the base one
    wherever rule order or identity matters.
    """
    top = TOP_METAL.get(variant)
    if top is None:
        return deck
    rebound = []
    for rule in deck:
        bound = _TOP_METAL_RULES.get(rule.id)
        if bound is None:
            rebound.append(rule)
            continue
        measurement, threshold_dbu = bound
        rebound.append(
            dataclasses.replace(
                rule,
                description=(
                    f"minimum metaltop {measurement} (top metal {top.name}, "
                    f"{top.thickness} angstrom thickness)"
                ),
                layer=top.layer,
                threshold_dbu=threshold_dbu,
            )
        )
    return rebound


def _unbound_note(variant: str | None) -> str:
    if variant is None:
        return _NO_PDK_NOTE
    return _UNBOUND_NOTES.get(
        variant, f"The deck binds MT.1/MT.2a to no top metal of PDK variant {variant}."
    )


VARIANT_RULES = VariantRules(
    ids=frozenset(_TOP_METAL_RULES), unbound_note=_unbound_note
)
