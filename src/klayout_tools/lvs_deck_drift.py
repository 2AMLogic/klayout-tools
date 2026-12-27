"""Curated-deck drift alone in a ``klt lvs --check`` result (issue #11456).

``klt lvs --check`` compares a committed report's recorded deck hash with
the hash this install derives for the deck it names, under
``provenance.deck.content_hash`` (a ``layout.deck`` run) and
``provenance.extraction_deck.content_hash`` (the deck that extracted a
pre-extracted ``layout.netlist``, issue #11045) --
:func:`~klayout_tools.lvs_extraction_deck.deck_hash_checks`. Those rows sit
beside the input rows (layout, reference, includes, pin-order libraries, a
``klayout-runset`` runset), so a deck revision alone rendered the same
``status: "drifted"`` and exit ``3`` as a changed layout, and a caller had
to filter ``checks[]`` by field name to tell "the deck moved" from "the
evidence moved".

:func:`mark_deck_only_drift` adds ``deck_only_drift: true`` to the result
when the deck rows are the only checks that did not match, and each is a
hash that moved. ``status`` and the exit code are unchanged. The key says
the inputs are as the report recorded them; it does not say the verdict
holds under the new deck -- ``--check --rerun`` re-compares under it.
"""

from __future__ import annotations

from typing import Any

#: The ``checks[]`` fields compared against an installed curated deck rather
#: than a file the report names. A ``klayout-runset`` report's
#: ``provenance.runset.content_hash`` is deliberately not among them: the
#: runset is an input (issues #2849/#6840), so its drift is input drift.
CURATED_DECK_CHECK_FIELDS = frozenset(
    {"provenance.deck.content_hash", "provenance.extraction_deck.content_hash"}
)


def _hash_moved(check: dict[str, Any]) -> bool:
    """Whether a curated deck check compared two known hashes that differ.
    A missing baseline (``expected``) or an installed hash this build could
    not derive (``actual``) compared nothing."""
    return (
        not check["match"]
        and check["expected"] is not None
        and check["actual"] is not None
    )


def mark_deck_only_drift(result: dict[str, Any]) -> dict[str, Any]:
    """``result``, a ``klt lvs --check`` payload, with ``deck_only_drift: true``
    set when its ``checks`` amount to curated-deck drift alone; the same
    object, with no key added, otherwise.

    Drift alone means every check naming a field outside
    :data:`CURATED_DECK_CHECK_FIELDS` matched, and at least one curated deck
    check is a hash that moved (:func:`_hash_moved`). A check waived into
    ``skipped`` is not in ``checks`` and does not count against the outcome,
    the same way it leaves ``status`` to the checks that ran.
    """
    deck_drifted = False
    for check in result["checks"]:
        if check["field"] not in CURATED_DECK_CHECK_FIELDS:
            if not check["match"]:
                return result
        elif _hash_moved(check):
            deck_drifted = True
    if deck_drifted:
        result["deck_only_drift"] = True
    return result
