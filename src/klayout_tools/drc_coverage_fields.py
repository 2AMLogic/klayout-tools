"""Curated-engine ``coverage`` fields derived from the deck's rules.

Each function returns a dict to splat into the coverage block. Kept out of
``drc.py``, which is at its file-size ceiling.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .decks import DrcRule


def drm_rule_id_coverage(
    deck: list[DrcRule], rules_checked: Iterable[str], rules_skipped: Iterable[str]
) -> dict[str, dict[str, str]]:
    """``coverage.drm_rule_ids`` (issue #11142): deck id -> upstream rule id.

    ``rules_checked``/``rules_skipped``/``inapplicable`` name rules by this
    repo's deck ids (``esd.width.1``), while ``unmodeled_rules`` names them as
    the foundry does (``ESD.3a``). This map puts the two in one report, so a
    consumer need not join it from ``klt deck rules`` ``provenance.rule_id``.

    Covers every id in ``rules_checked`` and ``rules_skipped``;
    ``coverage.inapplicable`` is drawn from the latter, so its ids are covered
    too. A rule with no ``provenance`` cites no upstream id and is omitted.
    Several deck ids may share one upstream id (``GR.2`` is one rule per
    layer). Keys are in sorted order.
    """
    reported = {*rules_checked, *rules_skipped}
    return {
        "drm_rule_ids": {
            rule.id: rule.provenance.rule_id
            for rule in sorted(deck, key=lambda rule: rule.id)
            if rule.id in reported and rule.provenance is not None
        }
    }


def approximated_rule_coverage(
    deck: list[DrcRule], checked_ids: set[str]
) -> dict[str, list[dict[str, Any]]]:
    """``coverage.approximated_rules`` (issue #5805): one entry per
    approximation a *checked* rule declares, sorted by rule id. Empty (no key
    at all) when no checked rule declares any."""
    approximated = [
        {"rule": rule.id, **note}
        for rule in sorted(deck, key=lambda rule: rule.id)
        if rule.id in checked_ids
        for note in (rule.approximations or ())
    ]
    return {"approximated_rules": approximated} if approximated else {}
