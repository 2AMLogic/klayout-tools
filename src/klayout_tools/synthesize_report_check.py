"""The comparison rows of ``klt synthesize --check`` and the fields a
``--rerun`` leaves out of its diff (issues #4313, #10945).

:func:`klayout_tools.synthesize.check_synthesize_report` and
:func:`~klayout_tools.synthesize.rerun_synthesize_report` stay in
``synthesize.py``, with the rows that resolve the request's own liberty and
sources. The rows built from values the caller already holds, and the
exclusions that depend on the pair of reports, live here under that file's
size ratchet (the ``synthesize_modules.py`` precedent); the three that moved
are re-exported there under the same names.

``synthesize.py`` imports this module; this one imports none of it.
"""

from __future__ import annotations

import os
from typing import Any

from ._provenance import sha256_file
from ._report_verify import (
    build_check_result,
    get_path,
    hash_check,
    resolve_committed_path,
)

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

_LATE_REPORT_FIELDS: frozenset[tuple[str, ...]] = frozenset(
    {_ORDERED_INPUT_HASH_PATH, ("sources_unused",)}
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
    was not compared (the order pin, the deck under ``--skip-deck``)."""
    skipped = [order_skip] if order_skip else []
    if skip_deck:
        checks = [c for c in checks if c["field"] != "provenance.deck.content_hash"]
        skipped.append(
            {
                "field": "provenance.deck.content_hash",
                "reason": "--skip-deck: liberty not resolved",
            }
        )
    return build_check_result(
        report_path=report_path, checks=checks, skipped=skipped or None
    )


def late_report_fields(
    committed: dict[str, Any],
) -> list[tuple[str, ...]]:
    """The additive fields a fresh report carries that ``committed`` does not:
    the request-order pin and the unused-source list (issue #10945).

    They are dropped from the *fresh* side of the rerun diff: a field the
    committed report never had is not a result that moved, so an older report
    is still compared on everything it does record. One it does carry stays
    in the diff -- a reordered request drifts on the pin, and an unused
    source that appears or disappears drifts on the list.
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


def _netlist_sha256_check(
    committed: dict[str, Any], report_path: str, netlist_override: str | None
) -> dict[str, Any]:
    """Cheap-mode ``netlist_sha256`` entry (issue #4313): does the committed
    gate-level netlist re-hash to the ``netlist_sha256`` the report recorded?

    The file is ``netlist_override`` when given (it always wins), otherwise
    the report's own ``netlist_path`` resolved from this checkout
    (``scope: "repo"`` only). A netlist that cannot be located here, or a file
    that does not exist, yields ``actual: null`` -- ``match: false``, never a
    silent skip. The hash is :func:`sha256_file` of the file as it sits on
    disk; the report hashed it after signed-qualifier stripping, which is what
    was written, so no re-stripping is applied.
    """
    path = resolve_committed_path(
        get_path(committed, ("netlist_path",)),
        report_path=report_path,
        override=netlist_override,
    )
    actual = sha256_file(path) if path and os.path.isfile(path) else None
    return hash_check(
        "netlist_sha256", get_path(committed, ("netlist_sha256",)), actual
    )
