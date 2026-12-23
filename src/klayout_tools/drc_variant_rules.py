"""Per-PDK-variant rule binding for the curated DRC engine (issue #10758).

A curated deck is a static rule table, but a rule can depend on which PDK
variant was built. gf180mcu's ``MT.1``/``MT.2a`` govern the stack's top metal,
which the 5LM variants ``gf180mcuC``/``gf180mcuD`` draw on Metal5 ``(81, 0)``
at the 9K/11K thickness, while the static deck carries both on MetalTop
``(53, 0)`` at 6K: a 0.28 um Metal5 route read ``clean`` and both rules were
listed as ordinary inapplicable work. A deck module opts in by defining
``deck_for_variant(deck, variant)``
(:mod:`~klayout_tools.decks.gf180mcu_metaltop`), which
:func:`~klayout_tools.decks.get_deck` applies when given a variant.

:func:`bind_deck_variant` is the one call ``drc._prepare_drc`` makes once the
run's PDK is resolved, and :func:`variant_rule_coverage` reports what was
rebound as ``coverage.variant_rules``: one record per rule that differs from
the static deck, naming the layer and threshold the run used and the official
rule id the deck cites for it. The records are emitted whether or not the
rule's layer was drawn -- they describe the deck, not the stream -- and exist
because ``provenance.deck.content_hash`` is computed from the deck's source
files and so is the same for every variant.
They never change ``status``, the violations or the exit code. No resolved
PDK, or a variant the deck does not key on, rebinds nothing, and the report
carries no ``variant_rules`` key.
"""

from __future__ import annotations

from typing import Any

from .decks import DrcRule, get_deck
from .drc_check_kinds import rule_threshold_fields


def bind_deck_variant(
    deck_name: str, deck: list[DrcRule], pdk_info: dict[str, Any] | None
) -> tuple[list[DrcRule], frozenset[str]]:
    """Return ``deck`` rebound to the PDK variant ``pdk_info`` resolved, with
    the ids of the rules that differ from ``deck``; ``(deck, frozenset())``
    when no PDK was resolved."""
    if pdk_info is None:
        return deck, frozenset()
    rebound = get_deck(deck_name, pdk_variant=pdk_info["variant"])
    static = {rule.id: rule for rule in deck}
    return rebound, frozenset(
        rule.id for rule in rebound if rule != static.get(rule.id)
    )


def variant_rule_coverage(setup: Any) -> dict[str, Any]:
    """``{"variant_rules": [...]}`` for the rules ``setup``'s run rebound
    (``drc._DrcSetup``), sorted by rule id; ``{}`` when it used the static
    deck, so every other report's ``coverage`` block is unchanged."""
    bound = setup.variant_bound_ids
    if not bound:
        return {}
    records = []
    for rule in sorted(setup.deck, key=lambda rule: rule.id):
        if rule.id not in bound:
            continue
        threshold = {
            key: value
            for key, value in rule_threshold_fields(rule, setup.nominal_dbu_um).items()
            if value is not None
        }
        records.append(
            {
                "rule": rule.id,
                "layer": f"{rule.layer[0]}/{rule.layer[1]}",
                **threshold,
                "source_rule": rule.provenance.rule_id if rule.provenance else None,
            }
        )
    return {"variant_rules": records}
