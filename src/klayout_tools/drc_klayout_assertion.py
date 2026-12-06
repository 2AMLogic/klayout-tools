"""Caller-vouched rule-category coverage assertions for the klayout engine:
argument validation, the ``--expect-rule-categories-file`` manifest loader,
the evaluators, the negative-control check and the narrowed-selection gate.

Split out of ``drc_klayout_engine`` (file-size ratchet, issues #8338 and
#8696). The public :func:`load_rule_category_manifest` and the internal
:func:`_rerun_assertion_kwargs` remain importable from
:mod:`klayout_tools.drc_klayout_engine`, which re-exports them.
"""

from __future__ import annotations

import json
from typing import Any

from ._jsonnum import is_int
from .drc import DrcError

#: ``coverage_assertion.kind`` of the count assertion (issue #2697).
COVERAGE_ASSERTION_COUNT_KIND = "expected_rule_categories"
#: ``coverage_assertion.kind`` of the exact-set assertion (issue #2806).
COVERAGE_ASSERTION_NAMES_KIND = "expected_rule_category_names"
#: ``coverage_assertion`` key naming the expected categories a run did not
#: declare but its passed negative control fired (issue #8979).
COVERAGE_ASSERTION_PROVEN_KEY = "proven_by_negative_control"


def _evaluate_category_assertion(
    expected: int | None,
    rule_categories: list[str],
    deck_errored: bool,
    expected_names: list[str] | None = None,
    proven_by_control: list[str] | None = None,
) -> dict[str, Any] | None:
    """Evaluate the opt-in ``expected_rule_categories`` assertion (issue
    #2697) -- or its exact-set sibling ``expected_rule_category_names``
    (issue #2806) -- against the deduplicated declared categories. ``None``
    when neither is requested; raises :class:`DrcError` on a mismatch of a
    run that did not tolerate deck errors; a tolerated-error run is never
    satisfied. ``proven_by_control`` is the same run's passed negative
    control's ``rules_found`` (issue #8979); only the set assertion reads
    it, see :func:`_evaluate_category_set_assertion`."""
    if expected_names is not None:
        return _evaluate_category_set_assertion(
            expected_names, rule_categories, deck_errored, proven_by_control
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
    expected_names: list[str],
    rule_categories: list[str],
    deck_errored: bool,
    proven_by_control: list[str] | None = None,
) -> dict[str, Any]:
    """The exact-set variant (issue #2806): the unique declared RDB category
    names must equal ``expected_names`` exactly (case-sensitive; order and
    duplicate declarations are irrelevant). A same-size swap fails just like
    a missing or extra category. Raises :class:`DrcError` listing the sorted
    missing and unexpected names unless the run tolerated deck errors, in
    which case the assertion is recorded unsatisfied instead.

    A deck may declare a category only when it fires, so a layout that
    passes declares nothing (issue #8979). ``proven_by_control`` is the
    same run's passed negative control's ``rules_found`` -- the control ran
    the same deck with the same options, so a name it fired demonstrably
    executes. Such a name is dropped from ``missing`` and recorded under
    :data:`COVERAGE_ASSERTION_PROVEN_KEY` (only when non-empty, so every
    other report is unchanged). A missing name the control did not fire
    still fails, and so does every unexpected name."""
    expected_set = set(expected_names)
    observed_set = set(rule_categories)
    proven = sorted((expected_set - observed_set) & set(proven_by_control or []))
    missing = sorted(expected_set - observed_set - set(proven))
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
    assertion: dict[str, Any] = {
        "kind": COVERAGE_ASSERTION_NAMES_KIND,
        "expected_names": sorted(expected_set),
        "observed_names": sorted(observed_set),
        "missing_names": missing,
        "unexpected_names": unexpected,
        **({COVERAGE_ASSERTION_PROVEN_KEY: proven} if proven else {}),
        "satisfied": not missing and not unexpected and not deck_errored,
    }
    return assertion


def check_control_fired_names(
    expected_names: list[str] | None, control: dict[str, Any] | None
) -> None:
    """Issue #8982: fail closed on a rule category the run's passed negative
    control fired that the exact-set manifest does not name.

    ``expected_names`` is the validated manifest (``None`` without a set
    assertion, as for the count form or no assertion at all) and ``control``
    the ``negative_control`` block a passed control produced (``None``
    without one); without both this is a no-op. A deck can declare a
    category only when it fires, so a layout that passes that rule declares
    nothing for :func:`_evaluate_category_set_assertion` to compare with the
    manifest: a finding-only rule left out of the manifest is invisible on
    the clean run, which is then graded over a list that is not the deck's
    complete rule set. The control is the one place the omission shows, so
    every name in its ``rules_found`` that the manifest does not name raises
    :class:`DrcError` (exit 1, no ``code``) naming the sorted extras.

    Unlike the declared-set mismatch this is not waived by a run that
    tolerated deck errors: a partial report may under-declare, but a finding
    the control fired is a category the deck executes however the main run
    went.
    """
    if expected_names is None or control is None:
        return
    unvouched = sorted(set(control["rules_found"]) - set(expected_names))
    if unvouched:
        raise DrcError(
            "rule-category coverage assertion failed: the negative control "
            f"{control['file']!r} fired rule categories the expected set "
            "(--expect-rule-categories-file) does not name: "
            f"unvouched (control-fired, not expected): {json.dumps(unvouched)}"
            " -- the manifest is incomplete: a category the deck fires is "
            "missing from the vouched list, and one declared only when it "
            "fires is invisible on a layout that passes it (a category added "
            "to the deck, a changed --deck-var, or an unreviewed manifest?). "
            "Review the deck invocation and complete the expected category "
            "list."
        )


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
    proven_by_control: list[str] | None = None,
) -> dict[str, Any] | None:
    """Evaluate the assertion, then gate it on the measured GF180 selection.

    ``proven_by_control`` (issue #8979) is ``None`` without a passed
    negative control, so a run that does not use one is evaluated exactly as
    before."""
    return gate_assertion_on_selection(
        _evaluate_category_assertion(
            expected, rule_categories, deck_errored, expected_names, proven_by_control
        ),
        selection,
    )


def _validate_expected_rule_categories(value: Any) -> None:
    """Reject anything but ``None`` or a positive ``int`` (issue #2697)."""
    if value is None:
        return
    if not is_int(value) or value < 1:
        raise DrcError(
            "expected_rule_categories (--expect-rule-categories) must be a "
            f"positive integer (got {value!r})"
        )


def _validate_expected_rule_category_names(
    value: Any, expected_count: Any = None
) -> list[str] | None:
    """Normalize the exact-set assertion's ``expected_rule_category_names``
    (issue #2806) into a sorted, deduplicated list, or ``None`` when omitted.

    Accepts any list/tuple/set/frozenset of non-empty strings, compared
    exactly (case-sensitive, no stripping, no glob interpretation -- the
    manifest loader :func:`load_rule_category_manifest` has already trimmed
    its lines). A bare string, an empty collection, a non-string or a
    blank name raises :class:`DrcError`, as does combining it with the count
    assertion ``expected_count`` -- the two are mutually exclusive.
    """
    if value is None:
        return None
    if expected_count is not None:
        raise DrcError(
            "expected_rule_categories (--expect-rule-categories) and "
            "expected_rule_category_names (--expect-rule-categories-file) "
            "are mutually exclusive -- pass one rule-category assertion"
        )
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise DrcError(
            "expected_rule_category_names (--expect-rule-categories-file) "
            f"must be a list of rule category names (got {type(value).__name__})"
        )
    names: set[str] = set()
    for name in value:
        if not isinstance(name, str) or not name.strip():
            raise DrcError(
                "expected_rule_category_names (--expect-rule-categories-file) "
                f"must contain only non-empty strings (got {name!r})"
            )
        names.add(name)
    if not names:
        raise DrcError(
            "expected_rule_category_names (--expect-rule-categories-file) "
            "must name at least one rule category (got an empty set)"
        )
    return sorted(names)


def load_rule_category_manifest(path: str) -> list[str]:
    """Read an ``--expect-rule-categories-file`` manifest (issue #2806):
    UTF-8 text, one exact rule category name per line. Surrounding
    whitespace is trimmed, blank lines are ignored and duplicates are
    deduplicated; there is no comment syntax and no glob expansion, so a
    line ``# M1.a`` names the category ``# M1.a``. Returns the sorted,
    deduplicated names.

    Raises :class:`DrcError` for an unreadable file, invalid UTF-8, or a
    manifest that resolves to no names at all -- all before KLayout is
    ever launched.
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise DrcError(
            f"could not read rule-category manifest "
            f"(--expect-rule-categories-file) '{path}': {exc.strerror or exc}"
        ) from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DrcError(
            f"rule-category manifest (--expect-rule-categories-file) '{path}' "
            f"is not valid UTF-8: {exc}"
        ) from exc
    if text.startswith("﻿"):
        text = text[1:]
    names = {line.strip() for line in text.splitlines()}
    names.discard("")
    if not names:
        raise DrcError(
            f"rule-category manifest (--expect-rule-categories-file) '{path}' "
            "names no rule categories (empty or blank-only file)"
        )
    return sorted(names)


def _rerun_assertion_kwargs(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``run_drc_klayout_engine`` keyword reproducing a committed
    report's ``coverage_assertion`` on ``--rerun`` (issues #2697/#2806),
    dispatched on ``kind``. A set assertion replays its embedded
    ``expected_names`` -- the original manifest file is not needed. A
    malformed assertion raises :class:`DrcError` rather than leaking an
    array into the count path."""
    assertion = committed.get("coverage_assertion")
    if assertion is None:
        return {}
    if not isinstance(assertion, dict):
        raise DrcError(
            "committed report's 'coverage_assertion' is malformed (expected "
            f"an object, got {type(assertion).__name__})"
        )
    kind = assertion.get("kind", COVERAGE_ASSERTION_COUNT_KIND)
    if kind == COVERAGE_ASSERTION_COUNT_KIND:
        expected = assertion.get("expected")
        if not is_int(expected) or expected < 1:
            raise DrcError(
                "committed report's 'coverage_assertion.expected' is "
                f"malformed (expected a positive integer, got {expected!r})"
            )
        return {"expected_rule_categories": expected}
    if kind == COVERAGE_ASSERTION_NAMES_KIND:
        names = assertion.get("expected_names")
        if not isinstance(names, list):
            raise DrcError(
                "committed report's 'coverage_assertion.expected_names' is "
                f"malformed (expected a list of names, got {names!r})"
            )
        try:
            resolved = _validate_expected_rule_category_names(names)
        except DrcError as exc:
            raise DrcError(
                "committed report's 'coverage_assertion.expected_names' is "
                f"malformed: {exc}"
            ) from exc
        return {"expected_rule_category_names": resolved}
    raise DrcError(
        f"committed report's 'coverage_assertion.kind' {kind!r} is not "
        f"recognized (expected {COVERAGE_ASSERTION_COUNT_KIND!r} or "
        f"{COVERAGE_ASSERTION_NAMES_KIND!r})"
    )
