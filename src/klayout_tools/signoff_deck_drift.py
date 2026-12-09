"""A ``drc`` citation's report-only ``deck_drift`` disclosure (issue #9550).

``klt signoff --manifest`` grades a ``drc`` citation on the cited report's
own ``status`` and verifies its *input* against the manifest pin (issue
#2196), but never compared the **deck** the report ran against with the one
the running klt ships. So a report produced before a pin bump that moved the
deck stayed ``met`` with ``input_verified: true`` while ``klt drc --check``
on the same file exited ``3`` on ``provenance.deck.content_hash`` -- and the
tier report gave no reader a way to see that the verdict came from another
build's deck.

:func:`deck_drift_disclosure` closes that as a disclosure only, exactly as
``citation.coverage`` (issue #2002) and ``checks[].build_drift`` (issue
#4223) are: no grading rule reads it, and an item's ``status``/``reason``
are unchanged whether the deck is ``current``, ``stale`` or ``unverifiable``.

The state agrees with ``klt drc --check`` by construction rather than by a
second implementation kept in step: the deck is placed with the resolver its
``provenance.deck.content_hash`` row uses
(:func:`klayout_tools.drc_report_check.resolve_report_deck`) and hashed the
way that row hashes it. So ``"stale"`` here is that row ``DRIFTED`` with
both hashes in hand. ``"unverifiable"`` is absence of evidence, never drift
-- the report records no deck hash, or no deck can be placed on this host
-- the cases that row reports with a ``null`` side, which ``--check`` cannot
confirm either.

Split out of :mod:`.signoff` (which is at its file-size ratchet ceiling) like
``signoff_coverage_disclosure``; the one cross-group call is the resolver
above, registered in ``import-boundaries.json``.
"""

from __future__ import annotations

from typing import Any

from ._deck_hash import source_file_hash
from ._provenance import content_hash
from ._report_verify import get_path
from .drc_report_check import resolve_report_deck
from .signoff_drc_crosscheck import crosscheck_native_report

#: ``deck_drift.state`` values (issue #9550) -- the vocabulary ``build_drift``
#: uses (issue #4223).
DECK_DRIFT_CURRENT = "current"
DECK_DRIFT_STALE = "stale"
DECK_DRIFT_UNVERIFIABLE = "unverifiable"

#: How far each state outranks the others when a cross-check's two sides
#: disagree: a side whose deck drifted decides the citation's own ``state``,
#: and only a citation no side can place reads ``unverifiable``.
_STATE_RANK = {
    DECK_DRIFT_CURRENT: 0,
    DECK_DRIFT_UNVERIFIABLE: 1,
    DECK_DRIFT_STALE: 2,
}


def _recorded_string(report: dict[str, Any], *path: str) -> str | None:
    """The string ``report`` records at ``path``, or ``None`` when it is
    absent, empty or not a string -- a malformed value is never echoed as
    evidence."""
    value = get_path(report, path)
    return value if isinstance(value, str) and value else None


def _running_deck_hash(report: dict[str, Any], resolved: str | None) -> str | None:
    """The hash ``klt drc --check`` re-derives for ``report``'s deck
    (``drc_report_check._report_hash_checks``): the installed bytes'
    :func:`content_hash` for a ``klayout``-engine report, the curated rule
    sources' :func:`source_file_hash` for a curated one -- ``None`` when no
    deck resolved. An unreadable deck is ``None`` too: a disclosure must not
    turn a graded item into an error."""
    if resolved is None:
        return None
    try:
        if report.get("engine") == "klayout":
            return content_hash(resolved)
        return source_file_hash(resolved)
    except OSError:
        return None


def _report_deck_drift(report: dict[str, Any]) -> dict[str, Any]:
    """One single-engine report's ``deck_drift`` entry: its recorded deck
    hash against the one this install would record, and the klt build that
    recorded it."""
    cited = _recorded_string(report, "provenance", "deck", "content_hash")
    deck = report.get("deck")
    # Nothing to place unless the report names its deck with a string -- the
    # resolver walks that value with ``os.path``, and a malformed report must
    # not turn a graded item into an error.
    resolved = (
        resolve_report_deck(report)[0] if cited and isinstance(deck, str) else None
    )
    running = _running_deck_hash(report, resolved)
    if cited is None or running is None:
        state = DECK_DRIFT_UNVERIFIABLE
    elif cited == running:
        state = DECK_DRIFT_CURRENT
    else:
        state = DECK_DRIFT_STALE
    return {
        "state": state,
        "cited_deck_content_hash": cited,
        "running_deck_content_hash": running,
        "cited_klt_version": _recorded_string(report, "provenance", "klt_version"),
    }


def deck_drift_disclosure(kind: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """``{"deck_drift": {...}}`` for a ``drc`` citation, ``{}`` for every
    other kind -- so a non-``drc`` citation is byte-for-byte unchanged.

    The entry is ``{"state", "cited_deck_content_hash",
    "running_deck_content_hash", "cited_klt_version"}``:

    - ``cited_deck_content_hash`` -- the report's own
      ``provenance.deck.content_hash`` (``None`` when it records none);
    - ``running_deck_content_hash`` -- what the running klt records for the
      deck the report names (``None`` when it cannot be placed here);
    - ``cited_klt_version`` -- the report's own ``provenance.klt_version``,
      echoed as the build that produced the verdict, never compared;
    - ``state`` -- ``current`` when the two hashes are equal, ``stale`` when
      both are in hand and differ, ``unverifiable`` when either is missing.

    A cross-check (``--engine both``) citation carries the same four fields
    for the side that determined ``state`` (the curated side when the sides
    agree or tie), plus ``engines`` -- ``{"curated": <entry>, "native":
    <entry>}``, one such entry per side, because each side's deck is its own
    and ``klt drc --check`` compares both. The curated side is read off the
    projection itself, which is that report verbatim. A projection whose
    native side is absent (``reports.native: null``) reads as a single-engine
    citation: there is no second deck to compare.
    """
    if kind != "drc":
        return {}
    curated = _report_deck_drift(envelope)
    native_report = crosscheck_native_report(envelope)
    if native_report is None:
        return {"deck_drift": curated}
    native = _report_deck_drift(native_report)
    deciding = max((curated, native), key=lambda side: _STATE_RANK[side["state"]])
    return {
        "deck_drift": {
            **deciding,
            "engines": {"curated": curated, "native": native},
        }
    }
