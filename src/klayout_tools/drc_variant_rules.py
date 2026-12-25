"""Per-PDK-variant rule binding for the curated DRC engine (issues #10758,
#10794).

A curated deck is a static rule table, but a rule can depend on which PDK
variant was built. gf180mcu's ``MT.1``/``MT.2a`` govern the stack's top metal,
which is drawn on Metal4 ``(46, 0)``, Metal5 ``(81, 0)`` or MetalTop ``(53, 0)``
at the 9K/11K thickness depending on the variant, while the static deck
carries both on MetalTop at 6K: a 0.28 um Metal5 route read ``clean`` and
both rules were listed as ordinary inapplicable work. A deck module opts in
by defining ``deck_for_variant(deck, variant)``
(:mod:`~klayout_tools.decks.gf180mcu_metaltop`), which
:func:`~klayout_tools.decks.get_deck` applies when given a variant, and
``VARIANT_RULES`` (:class:`~klayout_tools.decks.variant_rules.VariantRules`,
found by :func:`~klayout_tools.decks.variant_rules.get_variant_rules`): the
ids that hook may rebind, and what is left unchecked when it rebinds none of
them.

:func:`bind_deck_variant` is the one call ``drc._prepare_drc`` makes once the
run's PDK is resolved, and :func:`variant_rule_coverage` accounts for every
variant rule in ``coverage``:

- ``variant_rules``: one record per rule that differs from the static deck,
  naming the layer and threshold the run used and the official rule id the
  deck cites for it.
- ``unbound_variant_rules``: the same record for the ones a run left alone,
  under a ``reason`` -- ``variant_unknown`` when no PDK was resolved, so the
  built variant and with it the layer and value each rule should have had are
  unknown; ``variant_unbound`` when the deck binds nothing for the resolved
  variant -- with the deck's own statement of what that leaves unchecked.

The records are emitted whether or not the rule's layer was drawn: they
describe the deck, not the stream, and exist because
``provenance.deck.content_hash`` is computed from the deck's source files and
so is the same for every variant. They never change ``status``, the
violations or the exit code. A deck without variant rules, here sky130,
emits neither key.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .decks import DrcRule, get_deck
from .decks.variant_rules import get_variant_rules
from .drc_check_kinds import rule_threshold_fields

REASON_VARIANT_UNKNOWN = "variant_unknown"
REASON_VARIANT_UNBOUND = "variant_unbound"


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
    """The variant-dependent part of ``coverage`` for ``setup``'s run
    (``drc._DrcSetup``): ``{"variant_rules": [...]}`` for the rules it
    rebound and ``{"unbound_variant_rules": [...]}`` for the ones it left at
    the static deck's values, each key absent when it has no record, so every
    other report's ``coverage`` block is unchanged."""
    bound = setup.variant_bound_ids
    variant_rules = get_variant_rules(setup.deck_name)
    coverage: dict[str, Any] = {}
    if bound:
        coverage["variant_rules"] = [
            _record(rule, setup.nominal_dbu_um) for rule in _rules(setup.deck, bound)
        ]
    if variant_rules is not None and (unbound := variant_rules.ids - bound):
        coverage["unbound_variant_rules"] = [
            _unbound_record(rule, setup, variant_rules.unbound_note)
            for rule in _rules(setup.deck, unbound)
        ]
    return coverage


def _rules(deck: list[DrcRule], ids: frozenset[str]) -> list[DrcRule]:
    return [rule for rule in sorted(deck, key=lambda rule: rule.id) if rule.id in ids]


def _record(rule: DrcRule, nominal_dbu_um: float) -> dict[str, Any]:
    """The layer, threshold and official rule id ``rule`` ran under."""
    threshold = {
        key: value
        for key, value in rule_threshold_fields(rule, nominal_dbu_um).items()
        if value is not None
    }
    return {
        "rule": rule.id,
        "layer": f"{rule.layer[0]}/{rule.layer[1]}",
        **threshold,
        "source_rule": rule.provenance.rule_id if rule.provenance else None,
    }


def _unbound_record(
    rule: DrcRule, setup: Any, unbound_note: Callable[[str | None], str]
) -> dict[str, Any]:
    """:func:`_record` for a rule the run left alone, with why."""
    variant = setup.pdk_info["variant"] if setup.pdk_info is not None else None
    return {
        **_record(rule, setup.nominal_dbu_um),
        "reason": (
            REASON_VARIANT_UNKNOWN if setup.pdk_info is None else REASON_VARIANT_UNBOUND
        ),
        "description": unbound_note(variant),
    }
