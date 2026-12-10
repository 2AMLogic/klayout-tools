"""Report-only deck drift for DRC, LVS and ERC citations (#9550, #9650).

The comparison reuses the resolver and hashers behind each verb's
``--check`` row for ``provenance.deck.content_hash``. DRC resolves and hashes
each engine's deck individually. LVS and ERC hash the installed deck named
in provenance. LVS runsets have a separate input hash check and supply no
deck comparison.

A citation is ``stale`` when both deck hashes are available and differ. An
item's grade depends on its cited evidence as usual, independently of the
deck shipped by the grading build.
"""

from __future__ import annotations

from typing import Any

from ._deck_hash import source_file_hash
from ._provenance import content_hash
from ._report_verify import get_path
from .decks import deck_content_hash
from .drc_report_check import resolve_report_deck
from .signoff_drc_crosscheck import crosscheck_native_report
from .signoff_runset import is_runset_report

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


def _running_drc_deck_hash(report: dict[str, Any]) -> str | None:
    """The hash ``klt drc --check`` re-derives for ``report``'s deck
    (``drc_report_check._report_hash_checks``): the installed bytes'
    :func:`content_hash` for a ``klayout``-engine report, the curated rule
    sources' :func:`source_file_hash` for a curated one -- ``None`` when no
    deck resolved. An unreadable deck is ``None`` too: a disclosure must not
    turn a graded item into an error."""
    # The resolver needs the string in the report's top-level deck field.
    if not isinstance(report.get("deck"), str):
        return None
    resolved, _ = resolve_report_deck(report)
    if resolved is None:
        return None
    try:
        if report.get("engine") == "klayout":
            return content_hash(resolved)
        return source_file_hash(resolved)
    except OSError:
        return None


def _running_deck_hash(kind: str, report: dict[str, Any]) -> str | None:
    if kind == "drc":
        return _running_drc_deck_hash(report)
    if kind == "lvs" and is_runset_report(report):
        return None
    name = _recorded_string(report, "provenance", "deck", "name")
    if name is None:
        return None
    try:
        return deck_content_hash(name)
    except OSError:
        return None


def _report_deck_drift(kind: str, report: dict[str, Any]) -> dict[str, Any]:
    """One single-engine report's ``deck_drift`` entry: its recorded deck
    hash against the one this install would record, and the klt build that
    recorded it."""
    cited = _recorded_string(report, "provenance", "deck", "content_hash")
    running = _running_deck_hash(kind, report) if cited is not None else None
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
    """Return ``{"deck_drift": {...}}`` for ``drc``, ``lvs`` and ``erc`` citations.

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

    A DRC cross-check (``--engine both``) citation carries the same four fields
    for the side that determined ``state`` (the curated side when the sides
    agree or tie), plus ``engines`` -- ``{"curated": <entry>, "native":
    <entry>}``, one such entry per side, because each side's deck is its own
    and ``klt drc --check`` compares both. The curated side is read off the
    projection itself, which is that report verbatim. A projection whose
    native side is absent (``reports.native: null``) reads as a single-engine
    citation: there is no second deck to compare.
    """
    if kind not in {"drc", "lvs", "erc"}:
        return {}
    primary = _report_deck_drift(kind, envelope)
    if kind != "drc":
        return {"deck_drift": primary}
    native_report = crosscheck_native_report(envelope)
    if native_report is None:
        return {"deck_drift": primary}
    native = _report_deck_drift(kind, native_report)
    deciding = max((primary, native), key=lambda side: _STATE_RANK[side["state"]])
    return {
        "deck_drift": {
            **deciding,
            "engines": {"curated": primary, "native": native},
        }
    }
