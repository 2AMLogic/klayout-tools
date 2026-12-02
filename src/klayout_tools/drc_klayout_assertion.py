"""Caller-vouched rule-category coverage assertions for the klayout engine.

Split out of ``drc_klayout_engine`` (file-size ratchet, issue #8338).
"""

from __future__ import annotations

import json
from typing import Any

from .drc import DrcError

#: ``coverage_assertion.kind`` of the count assertion (issue #2697).
COVERAGE_ASSERTION_COUNT_KIND = "expected_rule_categories"
#: ``coverage_assertion.kind`` of the exact-set assertion (issue #2806).
COVERAGE_ASSERTION_NAMES_KIND = "expected_rule_category_names"


def _evaluate_category_assertion(
    expected: int | None,
    rule_categories: list[str],
    deck_errored: bool,
    expected_names: list[str] | None = None,
) -> dict[str, Any] | None:
    """Evaluate the opt-in ``expected_rule_categories`` assertion (issue
    #2697) -- or its exact-set sibling ``expected_rule_category_names``
    (issue #2806) -- against the deduplicated declared categories. ``None``
    when neither is requested; raises :class:`DrcError` on a mismatch of a
    run that did not tolerate deck errors; a tolerated-error run is never
    satisfied."""
    if expected_names is not None:
        return _evaluate_category_set_assertion(
            expected_names, rule_categories, deck_errored
        )
    if expected is None:
        return None
    observed = len(set(rule_categories))
    if observed != expected and not deck_errored:
        raise DrcError(
            "rule-category coverage assertion failed: expected "
            f"{expected} unique rule categories "
            f"(--expect-rule-categories) but the deck's report "
            f"declared {observed} -- the deck did not declare the "
            "rule set you vouched for (a gated-off rule group, a "
            "missing --deck-var, or a changed deck?). Fix the deck "
            "invocation or update the expected count."
        )
    return {
        "kind": COVERAGE_ASSERTION_COUNT_KIND,
        "expected": expected,
        "observed": observed,
        "satisfied": observed == expected and not deck_errored,
    }


def _evaluate_category_set_assertion(
    expected_names: list[str], rule_categories: list[str], deck_errored: bool
) -> dict[str, Any]:
    """The exact-set variant (issue #2806): the unique declared RDB category
    names must equal ``expected_names`` exactly (case-sensitive; order and
    duplicate declarations are irrelevant). A same-size swap fails just like
    a missing or extra category. Raises :class:`DrcError` listing the sorted
    missing and unexpected names unless the run tolerated deck errors, in
    which case the assertion is recorded unsatisfied instead."""
    expected_set = set(expected_names)
    observed_set = set(rule_categories)
    missing = sorted(expected_set - observed_set)
    unexpected = sorted(observed_set - expected_set)
    if (missing or unexpected) and not deck_errored:
        raise DrcError(
            "rule-category coverage assertion failed: the deck's report "
            "declared a different set of rule categories than the "
            "expected set (--expect-rule-categories-file) vouched for "
            f"(expected {len(expected_set)}, declared {len(observed_set)}). "
            f"missing (expected, not declared): {json.dumps(missing)}; "
            f"unexpected (declared, not expected): {json.dumps(unexpected)}"
            " -- a gated-off rule group, a missing --deck-var, a "
            "data-dependent declaration, or a changed deck? Fix the deck "
            "invocation or re-review the expected category list."
        )
    return {
        "kind": COVERAGE_ASSERTION_NAMES_KIND,
        "expected_names": sorted(expected_set),
        "observed_names": sorted(observed_set),
        "missing_names": missing,
        "unexpected_names": unexpected,
        "satisfied": not missing and not unexpected and not deck_errored,
    }


#: ``coverage_assertion.unsatisfied_reason`` when a narrowed native deck
#: selection could not be measured (issue #8338).
UNMEASURED_DECK_SELECTION = "unmeasured_deck_selection"


def gate_assertion_on_selection(
    assertion: dict[str, Any] | None, selection: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Issue #8338: a caller-vouched assertion on a narrowed GF180 selection
    (``decks=all,-<tag>``, or a selection whose scope is unknown) holds only
    when the selection is fully measured: the omitted decks are known and
    every selected deck started (``not_reached == []``). The omitted decks
    are recorded as ``omitted_decks`` so the partial verdict names what was
    excluded. A count or set mismatch has already raised by this point; this
    gate only withholds satisfaction, it never turns a match into an error.
    """
    if assertion is None or selection is None or selection["narrowed"] is False:
        return assertion
    gated = {**assertion, "omitted_decks": selection["omitted"]}
    measured = selection["omitted"] is not None and selection["not_reached"] == []
    if assertion["satisfied"] and not measured:
        gated["satisfied"] = False
        gated["unsatisfied_reason"] = UNMEASURED_DECK_SELECTION
    return gated


def evaluate_category_assertion(
    expected: int | None,
    rule_categories: list[str],
    deck_errored: bool,
    expected_names: list[str] | None,
    selection: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Evaluate the assertion, then gate it on the measured GF180 selection."""
    return gate_assertion_on_selection(
        _evaluate_category_assertion(
            expected, rule_categories, deck_errored, expected_names
        ),
        selection,
    )
