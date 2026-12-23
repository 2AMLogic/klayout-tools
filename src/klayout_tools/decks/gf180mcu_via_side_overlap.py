"""gf180mcu's conditional via side-overlap rules -- ``rule_decks/via.rb``
``via_rule_3d``/``via_rule_4c`` (issue #10348).

``Vn.3d`` and ``Vn.4c`` are not end-of-line rules: at any metal width, a via
side that the metal below (``Vn.3d``) or above (``Vn.4c``) the cut overlaps by
under 0.04 um puts 0.06 um on the via's adjacent sides. The eight rules
built here are the first use of ``check="via_side_overlap"``, whose engine
(:mod:`klayout_tools.drc_via_side_overlap`) is those two runset methods.
They cover Via1-Via4 on both metals of this deck's fixed 5LM stack, the
levels the deck already checks for ``Vn.3a``/``Vn.3b``/``Vn.4a``; the 6LM
Via5 ids are not emitted for this stack.

Until issue #10348 the two ids were listed in ``coverage.unmodeled_rules``
as narrow-metal companions of ``Vn.3c``/``Vn.4b``, so a via landing with a
0.015 um side overlap read `clean` here while the foundry runset flagged it.
``Vn.3c``/``Vn.4b`` stay untranscribed: they do condition on a narrow-metal
end-of-line predicate.

Like :mod:`.gf180mcu_sab`, :mod:`.gf180mcu` calls
:func:`via_side_overlap_rules` with its own provenance builder, so this
module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from ..drc_via_side_overlap import ViaSideOverlapSpec
from . import DrcRule, RuleProvenance

_VIA_PROVENANCE_FILE = "via"
_SCOPE = "7.14 Vian"
#: (``via.rb`` rule suffix, which of the cut's two conductors), in the
#: runset's own order.
_SIDES = (("3d", "below"), ("4c", "above"))
#: (via, Via layer, metal below, its layer, metal above, its layer) -- the
#: ``METAL_MAP`` rows of ``via.rb`` for the 5LM stack.
_VIA_STACK = (
    ("via1", 35, "metal1", 34, "metal2", 36),
    ("via2", 38, "metal2", 36, "metal3", 42),
    ("via3", 40, "metal3", 42, "metal4", 46),
    ("via4", 41, "metal4", 46, "metal5", 81),
)


def via_side_overlap_rules(
    provenance: Callable[[str, str], RuleProvenance],
) -> list[DrcRule]:
    """The eight ``via.rb`` conditional side-overlap rules, by via level and
    with the metal below the cut before the metal above it."""
    rules: list[DrcRule] = []
    for level, (via, via_layer, lower, lower_layer, upper, upper_layer) in enumerate(
        _VIA_STACK, start=1
    ):
        conductors = ((lower, lower_layer), (upper, upper_layer))
        for (suffix, side), (metal, metal_layer) in zip(
            _SIDES, conductors, strict=True
        ):
            rules.append(
                DrcRule(
                    id=f"{metal}.via_side_overlap.{via}.1",
                    description=(
                        f"minimum {metal} overlap of {via} on the sides adjacent to "
                        f"a side under 0.04um (the conductor {side} the cut)"
                    ),
                    layer=(metal_layer, 0),
                    other_layer=(via_layer, 0),
                    check="via_side_overlap",
                    threshold_dbu=60,  # 0.06 um
                    via_side_overlap_spec=ViaSideOverlapSpec(trigger_dbu=40),
                    # via.rb "Vn.3d"/"Vn.4c": "If metalN overlap viaN by <
                    # 0.04um on one side, adjacent metalN edges overlap.:
                    # 0.06µm", with no metal-width condition.
                    scope=_SCOPE,
                    provenance=provenance(_VIA_PROVENANCE_FILE, f"V{level}.{suffix}"),
                )
            )
    return rules
