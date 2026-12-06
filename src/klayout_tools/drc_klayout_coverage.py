"""Coverage block and packaged ASAP7 gap tables for the ``klayout`` DRC
engine (issues #3807, #3812, #4029).

Split out of :mod:`klayout_tools.drc_klayout_engine` (file-size ratchet,
issue #8696). The internal helpers (:func:`_klayout_engine_coverage`,
:func:`_unmodeled_rules_for_deck`, ...) remain importable from
:mod:`klayout_tools.drc_klayout_engine`, which re-exports them.
"""

from __future__ import annotations

from typing import Any

from ._provenance import sha256_file
from .coverage import build_check_coverage, work_id
from .drc_klayout_assertion import COVERAGE_ASSERTION_PROVEN_KEY
from .drc_klayout_selection import selection_coverage


def _unmodeled_rules_for_deck(deck_file: str) -> list[str]:
    """Official rule ids the deck knowingly does not check (issue #3812).

    The engine runs an arbitrary deck script, so identity is by content: only
    a file byte-identical to the packaged ASAP7 deck gets that deck's gap
    list. An edited copy or any other deck gets ``[]``."""
    from .decks.asap7_rules import DECK_PATH, NOT_IMPLEMENTED

    try:
        if sha256_file(str(DECK_PATH)) != sha256_file(deck_file):
            return []
    except OSError:
        return []
    return sorted({gap.id for gap in NOT_IMPLEMENTED})


def _packaged_asap7_layer_rules(
    deck_file: str,
    layout: Any,
    areas: dict[str, tuple[int, int, str]],
    extra: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """``{rule, layer, description}`` entries for the ``areas`` table whose
    layer has shapes in ``layout``, for a run of the packaged ASAP7 deck. A
    different deck file yields none -- its content must match the packaged
    deck byte for byte."""
    from .decks import asap7_rules

    if sha256_file(deck_file) != sha256_file(str(asap7_rules.DECK_PATH)):
        return []
    present = {
        (info.layer, info.datatype)
        for index, info in zip(
            layout.layer_indexes(), layout.layer_infos(), strict=True
        )
        if any(not cell.shapes(index).is_empty() for cell in layout.each_cell())
    }
    return [
        {
            "rule": rule,
            "layer": f"{layer}/{datatype}",
            "description": description,
            **(extra or {}),
        }
        for rule, (layer, datatype, description) in sorted(areas.items())
        if (layer, datatype) in present
    ]


def _packaged_asap7_unchecked_rules(
    deck_file: str, layout: Any
) -> list[dict[str, str]]:
    """``coverage.unchecked_rules`` for a run of the packaged ASAP7 deck
    (issue #3807): areas the deck knowingly does not check (PAD), named only
    when the layout has shapes on the layer, like the curated engine's
    ``unchecked_rules``."""
    from .decks import asap7_rules

    return _packaged_asap7_layer_rules(deck_file, layout, asap7_rules.UNCHECKED_AREAS)


def _packaged_asap7_isolation_only_rules(
    deck_file: str, layout: Any
) -> list[dict[str, str]]:
    """``coverage.isolation_only_rules`` for a run of the packaged ASAP7 deck
    (issue #4029): rules whose verdict depends on the top cell being judged in
    free space, so a boundary artifact of a cell built to be abutted is not
    mistaken for a real violation. Informational; the marker describes the
    check, not its outcome."""
    from .decks import asap7_rules

    return _packaged_asap7_layer_rules(
        deck_file,
        layout,
        asap7_rules.ISOLATION_ONLY_RULES,
        {"reason": "isolation_only"},
    )


def _klayout_engine_coverage(
    rule_counts: dict[str, int],
    rule_categories: list[str],
    coverage_assertion: dict[str, Any] | None,
    unchecked_rules: list[dict[str, str]] | None = None,
    unmodeled_rules: list[str] | None = None,
    isolation_only_rules: list[dict[str, str]] | None = None,
    selection: dict | None = None,
) -> dict[str, Any]:
    """The klayout engine's ``coverage`` block. Categories are declarations,
    not execution instrumentation, unless the caller's satisfied
    ``expected_rule_categories`` assertion vouches for them (issue #2697);
    otherwise only finding-producing rules are checked and the
    ``unmeasured_rule_execution`` sentinel keeps coverage unknown. Under a
    satisfied set assertion the names its passed negative control proved
    (issue #8979) are checked work too; an unsatisfied one proves nothing."""
    asserted = bool(coverage_assertion and coverage_assertion["satisfied"])
    proven = (
        set(coverage_assertion.get(COVERAGE_ASSERTION_PROVEN_KEY) or [])
        if asserted and coverage_assertion is not None
        else set()
    )
    checked = (
        sorted(set(rule_counts) | set(rule_categories) | proven)
        if asserted
        else sorted(rule_counts)
    )
    unknown = (
        []
        if asserted
        else [
            {
                # `work_id` namespaces this sentinel so it cannot collide
                # with a real (caller-chosen) RDB category name.
                "id": work_id("engine_execution", "klayout"),
                "reason": "unmeasured_rule_execution",
            }
        ]
    )
    return {
        "deck_layers": [],
        "layers_checked": [],
        "rule_categories": rule_categories,
        "rules_checked": checked,
        "layers_in_stream_without_rules": [],
        "rules_skipped": [],
        "voltage_domain_warnings": [],
        "unchecked_rules": unchecked_rules or [],
        "deck_scope": [],
        "unmodeled_rules": unmodeled_rules or [],
        "isolation_only_rules": isolation_only_rules or [],
        **build_check_coverage(
            checked=checked,
            skipped=selection_coverage(selection, unknown),
            unknown=unknown,
        ),
    }
