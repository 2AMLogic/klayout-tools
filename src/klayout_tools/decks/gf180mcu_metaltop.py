"""gf180mcu's MetalTop width and spacing, bound to the built stack's top metal
per PDK variant (issue #10758).

``MT.1``/``MT.2a`` govern *MetalTop* -- the top metal of whichever stack was
built, not one fixed drawing layer -- and each publishes two values selected
by the MetalTop thickness option (``google/gf180mcu-pdk`` ``de3240d``,
``docs/physical_verification/design_manual/tables_clear/24_MetalTop_61.csv``:
``MT.1`` Width ``0.36/0.44*``, ``MT.2a`` Space ``0.38/0.46*``). The PDK's own
KLayout deck binds both at run time: ``klayout/drc/options.rb``'s variant
table gives ``gf180mcuC`` ``metal_top: '9K', metal_level: '5LM'`` and
``gf180mcuD`` ``metal_top: '11K', metal_level: '5LM'``,
``generic_layers.rb``'s ``METAL_STACK_MAP`` makes ``top_metal`` ``metal5``
for ``5LM``, and ``rule_decks/metaltop.rb``'s ``'9K', '11K'`` branch measures
``top_metal.width(0.44.um)`` and ``top_metal.space(0.46.um)`` (the deck files
as carried by ``fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pv``
``main`` and the CSV at ``de3240d``, all re-verified 2026-12-23; ``open_pdks``
``gf180mcu/Makefile.in`` builds the same two variants with
``THICKMET0P9``/``THICKMET1P1``).

:mod:`.gf180mcu`'s own ``metaltop.width.1``/``metaltop.space.1`` carry the 6K
column on the MetalTop drawing layer ``(53, 0)``, which a 5LM layout never
draws. Metal5 was therefore left to ``metal5.width.1``/``metal5.space.1``
(0.28 um): a 0.28 um top-metal route passed here and failed the foundry
deck, with both ``MT.*`` rules reading as ordinary inapplicable work.
:func:`deck_for_variant` rebinds the two rule ids to the variant's top metal
at the 9K/11K column when a run's resolved PDK variant is a 5LM one. The
ids, scopes and ``MT.1``/``MT.2a`` provenance stay as they are, so ``--rules``
selectors, waivers and the native crosscheck keep naming the same rules;
``klt drc`` reports the rebind in ``coverage.variant_rules``. Any other
variant, and no variant at all, leaves the deck untouched. ``MT.2b``/
``MT.3``/``MT.4`` and the 30K option stay unmodeled, as before.

This module never imports :mod:`.gf180mcu` back: ``decks.get_deck`` finds
:func:`deck_for_variant` on it by name.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rebind stays inside the deck identity (#6741);
``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

import dataclasses

from . import DrcRule

#: Each 5-metal variant -> its top-metal plane and the MetalTop thickness
#: option the build selects. Keyed by the exact variant name, like the
#: generator's own ``pdk_top_metal_floors`` tables. gf180mcuA/B (3LM/4LM) are
#: absent: Metal5 is not their top metal, and #10758 scopes this rebind to
#: the two 5LM variants.
FIVE_METAL_TOP: dict[str, tuple[tuple[int, int], str]] = {
    "gf180mcuC": ((81, 0), "9K"),
    "gf180mcuD": ((81, 0), "11K"),
}

#: The rule ids rebound, each with the measurement its description names and
#: its ``'9K'``/``'11K'`` threshold in the deck's nominal dbu
#: (``gf180mcu.NOMINAL_DBU_UM``), which ``run_drc`` rescales against the
#: layout's own dbu like every other threshold.
_TOP_METAL_RULES: dict[str, tuple[str, int]] = {
    "metaltop.width.1": ("width", 440),  # MT.1, 0.44 um
    "metaltop.space.1": ("spacing", 460),  # MT.2a, 0.46 um
}


def deck_for_variant(deck: list[DrcRule], variant: str) -> list[DrcRule]:
    """Return ``deck`` with the MetalTop rules bound to ``variant``'s top
    metal, or ``deck`` itself for a variant with no entry in
    :data:`FIVE_METAL_TOP`.

    Deck order and length are preserved and every other rule object is
    passed through unchanged, so a rebound deck stands in for the base one
    wherever rule order or identity matters.
    """
    top = FIVE_METAL_TOP.get(variant)
    if top is None:
        return deck
    layer, thickness = top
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
                    f"minimum metaltop {measurement} (Metal5 top metal, "
                    f"{thickness} angstrom thickness)"
                ),
                layer=layer,
                threshold_dbu=threshold_dbu,
            )
        )
    return rebound
