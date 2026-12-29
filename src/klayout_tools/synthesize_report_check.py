"""The comparison rows of ``klt synthesize --check`` and the fields a
``--rerun`` leaves out of its diff (issue #10945).

:func:`klayout_tools.synthesize.check_synthesize_report` and
:func:`~klayout_tools.synthesize.rerun_synthesize_report` stay in
``synthesize.py``, with the rows that resolve the request's own liberty and
sources. The rows built from values the caller already holds, and the
exclusions that depend on the pair of reports, live here under that file's
size ratchet (the ``synthesize_modules.py`` precedent); the two that moved
are re-exported there under the same names. The ``netlist_sha256`` row is
:mod:`klayout_tools.synthesize_netlist_check`'s.

``synthesize.py`` imports this module; this one imports none of it.
"""

from __future__ import annotations

from typing import Any

from ._report_verify import build_input_check_result, get_path, hash_check
from .synthesize_structural import OPEN_INPUT_FIELDS

ORDERED_INPUT_HASH_FIELD = "provenance.input.ordered_content_hash"
_ORDERED_INPUT_HASH_PATH: tuple[str, ...] = (
    "provenance",
    "input",
    "ordered_content_hash",
)
_ORDERED_PIN_UNRECORDED_REASON = (
    "report records no provenance.input.ordered_content_hash: source bytes "
    "were verified, their order was not (predates issue #10945); rerun klt "
    "synthesize and commit the new report to pin the order"
)

#: The additive fields a fresh report carries that a committed one may
#: predate: the request-order pin and the unused-source list (issue
#: #10945), and the ``structural`` open-input members (issue #11674).
_LATE_REPORT_FIELDS: frozenset[tuple[str, ...]] = frozenset(
    {_ORDERED_INPUT_HASH_PATH, ("sources_unused",), *OPEN_INPUT_FIELDS}
)


def compare_ordered_pin(
    committed: dict[str, Any],
    ordered_hash: str | None,
    checks: list[dict[str, Any]],
) -> dict[str, str] | None:
    """Append the request-order pin's row to ``checks``, or say why there was
    nothing to compare (issue #10945).

    ``None`` for a single-source request (nothing to compare) and after a
    compared row was appended. A committed report that records no pin
    predates it: the order is then unverifiable in cheap mode, so the row
    becomes the ``{"field", "reason"}`` entry ``skipped[]`` carries -- a
    ``match`` over the source bytes is never mistaken for a verified order.
    """
    if ordered_hash is None:
        return None
    recorded = get_path(committed, _ORDERED_INPUT_HASH_PATH)
    if recorded is None:
        return {
            "field": ORDERED_INPUT_HASH_FIELD,
            "reason": _ORDERED_PIN_UNRECORDED_REASON,
        }
    checks.append(hash_check(ORDERED_INPUT_HASH_FIELD, recorded, ordered_hash))
    return None


def check_result(
    report_path: str,
    checks: list[dict[str, Any]],
    order_skip: dict[str, str] | None,
    skip_deck: bool,
) -> dict[str, Any]:
    """The cheap-mode payload: ``checks``, plus ``skipped`` exactly when a row
    was not compared (the order pin, the deck under ``--skip-deck``).
    :func:`klayout_tools._report_verify.build_input_check_result` settles the
    verdict, ``unverifiable`` included (issue #10946)."""
    skipped = [order_skip] if order_skip else []
    if skip_deck:
        checks = [c for c in checks if c["field"] != "provenance.deck.content_hash"]
        skipped.append(
            {
                "field": "provenance.deck.content_hash",
                "reason": "--skip-deck: liberty not resolved",
            }
        )
    return build_input_check_result(
        report_path=report_path, checks=checks, skipped=skipped or None
    )


def late_report_fields(
    committed: dict[str, Any],
) -> list[tuple[str, ...]]:
    """The additive fields a fresh report carries that ``committed`` does not:
    the request-order pin and the unused-source list (issue #10945), and
    ``structural``'s open-input members (issue #11674).

    They are dropped from the *fresh* side of the rerun diff: a field the
    committed report never had is not a result that moved, so an older report
    is still compared on everything it does record. One it does carry stays
    in the diff -- a reordered request drifts on the pin, an unused source
    that appears or disappears drifts on the list, and an open input that
    appears or disappears drifts on the count.
    """
    return sorted(
        path for path in _LATE_REPORT_FIELDS if get_path(committed, path) is None
    )


def _parameters_check(recorded: Any, current: dict[str, int | str]) -> dict[str, Any]:
    """Cheap-mode comparison entry for the ``parameters`` override (issue
    #3466). A report that predates the field recorded no override, so an
    absent ``parameters`` counts as ``{}``."""
    expected = {} if recorded is None else recorded
    return {
        "field": "parameters",
        "expected": expected,
        "actual": current,
        "match": expected == current,
    }


def _defines_check(recorded: Any, current: dict[str, str | None]) -> dict[str, Any]:
    """Cheap-mode comparison entry for ``defines`` (issue #4196); an absent
    recorded ``defines`` counts as ``{}``."""
    expected = {} if recorded is None else recorded
    return {
        "field": "defines",
        "expected": expected,
        "actual": current,
        "match": expected == current,
    }
