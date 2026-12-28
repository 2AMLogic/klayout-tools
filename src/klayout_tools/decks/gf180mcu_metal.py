"""gf180mcu's Metal1-Metal5 width and spacing rules -- DRM "7.13 Metaln".

A pure move out of :mod:`.gf180mcu` with no change to the rules, made when
issue #10348 added the via side-overlap rules beside a parent module at its
file-size ceiling. :mod:`.gf180mcu` calls :func:`metal_rules` with its own
provenance builder, so this module never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers it together with
``decks/gf180mcu.py`` and the rules built here stay inside the deck identity
(#6741); ``tests/test_deck_hash.py`` pins the listing.
"""

from __future__ import annotations

from collections.abc import Callable

from . import DrcRule, RuleProvenance


def metal_rules(provenance: Callable[[str, str], RuleProvenance]) -> list[DrcRule]:
    # DRM 7.13 Metaln gives the same minimum for width (Mn.1) and spacing (Mn.2a).
    scope = "7.13 Metaln"
    metals = (
        ("metal1", 34, 230),
        ("metal2", 36, 280),
        ("metal3", 42, 280),
        ("metal4", 46, 280),
        ("metal5", 81, 280),
    )
    return [
        DrcRule(
            id=f"{metal}.{check}.1",
            description=f"minimum {metal} {measurement}",
            layer=(gds_layer, 0),
            check=check,
            threshold_dbu=threshold_dbu,
            scope=scope,
            provenance=provenance(scope, rule_id),
        )
        for metal, gds_layer, threshold_dbu in metals
        for check, measurement, rule_id in (
            ("width", "width", "Mn.1"),
            ("space", "spacing", "Mn.2a"),
        )
    ]
