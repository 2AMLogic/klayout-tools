"""Report-only deck drift for DRC, LVS and ERC citations (#9550, #9650).

The comparison reuses the resolver and hashers behind each verb's
``--check`` row for ``provenance.deck.content_hash``. DRC resolves and hashes
each engine's deck individually. LVS and ERC hash the installed deck named
in provenance. LVS runsets have a separate input hash check and supply no
deck comparison.

A citation is ``stale`` when both deck hashes are available and differ. An
item's grade depends on its cited evidence as usual, independently of the
deck shipped by the grading build.

An LVS report over a pre-extracted ``layout.netlist`` may record the deck
that extracted it under ``provenance.extraction_deck`` (issue #11045). That
deck is compared the same way and decides when no ``layout.deck`` is
recorded; when both are recorded the worse state decides. Each entry is
kept under ``deck_drift.decks``.

Under ``klt signoff --reproducible``
(:func:`~klayout_tools.signoff_runset.reproducible_rendering`, issue #11337)
every entry records ``not_recorded`` with no running hash: a ``klayout``
engine report's deck is a script path from the producing host, so whether
this host can read it -- with the cited bytes or others -- moved the bytes
of a committed record without the evidence changing. The disclosure is
report-only, so the mode skips the live comparison altogether; the cited
hash and klt version are echoed as without the flag, and ``klt drc
--check`` on the cited report remains where the live deck comparison lives.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._deck_hash import source_file_hash
from ._provenance import content_hash
from ._report_verify import get_path
from .decks import deck_content_hash
from .drc_report_check import resolve_report_deck
from .signoff_drc_crosscheck import crosscheck_native_report
from .signoff_runset import is_runset_report, reproducible_rendering_active

#: ``deck_drift.state`` values (issue #9550) -- the vocabulary ``build_drift``
#: uses (issue #4223).
DECK_DRIFT_CURRENT = "current"
DECK_DRIFT_STALE = "stale"
DECK_DRIFT_UNVERIFIABLE = "unverifiable"
#: ``deck_drift.state`` under ``--reproducible`` (issue #11337): the live
#: deck comparison is deliberately absent from the record.
DECK_DRIFT_NOT_RECORDED = "not_recorded"

#: How far each state outranks the others when a cross-check's two sides
#: disagree: a side whose deck drifted decides the citation's own ``state``,
#: and only a citation no side can place reads ``unverifiable``. Every side
#: shares ``not_recorded`` under ``--reproducible``, so the tie goes to the
#: first side as the states-equal case does.
_STATE_RANK = {
    DECK_DRIFT_NOT_RECORDED: 0,
    DECK_DRIFT_CURRENT: 0,
    DECK_DRIFT_UNVERIFIABLE: 1,
    DECK_DRIFT_STALE: 2,
}

_EXTRACTION_DECK = "extraction_deck"


def _recorded_string(report: Mapping[str, Any], *path: str) -> str | None:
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


def _installed_deck_hash(name: str | None) -> str | None:
    """What this install records for the built-in deck ``name`` -- ``None``
    when none is named or it cannot be hashed."""
    if name is None:
        return None
    try:
        return deck_content_hash(name)
    except OSError:
        return None


def _running_deck_hash(kind: str, report: dict[str, Any]) -> str | None:
    if kind == "drc":
        return _running_drc_deck_hash(report)
    if kind == "lvs" and is_runset_report(report):
        return None
    return _installed_deck_hash(_recorded_string(report, "provenance", "deck", "name"))


def _deck_drift_entry(
    cited: str | None, running: str | None, report: Mapping[str, Any]
) -> dict[str, Any]:
    """One deck's four-field entry: its recorded hash, the one this install
    records for the deck named beside it, and the klt build ``report`` says
    produced it. Under ``--reproducible`` the state is ``not_recorded`` and
    the running hash ``None`` whatever the live comparison would have said
    (issue #11337)."""
    if reproducible_rendering_active():
        state, running = DECK_DRIFT_NOT_RECORDED, None
    elif cited is None or running is None:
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


def _live_comparison_wanted(cited: str | None) -> bool:
    """Whether a cited hash is in hand and the record will state the live
    comparison against it: ``--reproducible`` skips hashing the deck."""
    return cited is not None and not reproducible_rendering_active()


def _report_deck_drift(kind: str, report: dict[str, Any]) -> dict[str, Any]:
    """One single-engine report's ``deck_drift`` entry: its recorded deck
    hash against the one this install would record, and the klt build that
    recorded it."""
    cited = _recorded_string(report, "provenance", "deck", "content_hash")
    running = (
        _running_deck_hash(kind, report) if _live_comparison_wanted(cited) else None
    )
    return _deck_drift_entry(cited, running, report)


def _extraction_deck_drift(report: dict[str, Any]) -> dict[str, Any] | None:
    """The entry for an LVS report's inherited ``provenance.extraction_deck``
    (issue #11045), or ``None`` when it records none: the hash the extract
    report recorded against the installed deck it names."""
    deck = get_path(report, ("provenance", _EXTRACTION_DECK))
    if not isinstance(deck, Mapping):
        return None
    cited = _recorded_string(report, "provenance", _EXTRACTION_DECK, "content_hash")
    name = _recorded_string(report, "provenance", _EXTRACTION_DECK, "name")
    running = _installed_deck_hash(name) if _live_comparison_wanted(cited) else None
    return _deck_drift_entry(cited, running, report)


def _extraction_deck_disclosure(
    report: dict[str, Any], lvs_deck: dict[str, Any]
) -> dict[str, Any] | None:
    """``deck_drift`` for an LVS report that records
    ``provenance.extraction_deck`` (issue #11045), or ``None`` when it
    records none. ``lvs_deck`` is the entry of ``provenance.deck``.

    Both decks are kept under ``decks`` -- ``lvs`` is ``None`` when the report
    records no ``layout.deck``, so "no LVS-time deck" stays tellable from
    "a deck this install cannot hash". The four fields are the deciding
    side's: the extraction deck alone when it is the only one recorded, else
    whichever state outranks the other, the extraction deck on a tie.
    """
    extraction = _extraction_deck_drift(report)
    if extraction is None:
        return None
    sides: dict[str, Any] = {"lvs": None, "extraction": extraction}
    deciding = extraction
    if _recorded_string(report, "provenance", "deck", "name") is not None:
        sides["lvs"] = lvs_deck
        deciding = max(
            (extraction, lvs_deck), key=lambda side: _STATE_RANK[side["state"]]
        )
    return {**deciding, "decks": sides}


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
      Under ``klt signoff --reproducible`` (issue #11337) every entry --
      each cross-check side and each ``decks`` member alike -- instead
      records ``not_recorded`` with ``running_deck_content_hash: None``,
      whether the deck would have compared current, stale or unverifiable
      here, so the render does not depend on the grading host.

    A DRC cross-check (``--engine both``) citation carries the same four fields
    for the side that determined ``state`` (the curated side when the sides
    agree or tie), plus ``engines`` -- ``{"curated": <entry>, "native":
    <entry>}``, one such entry per side, because each side's deck is its own
    and ``klt drc --check`` compares both. The curated side is read off the
    projection itself, which is that report verbatim. A projection whose
    native side is absent (``reports.native: null``) reads as a single-engine
    citation: there is no second deck to compare.

    An LVS report that records ``provenance.extraction_deck`` (issue #11045)
    carries the four fields of the deck that decides and ``decks`` --
    ``{"lvs": <entry> | None, "extraction": <entry>}`` -- see
    :func:`_extraction_deck_disclosure`.
    """
    if kind not in {"drc", "lvs", "erc"}:
        return {}
    primary = _report_deck_drift(kind, envelope)
    if kind == "lvs":
        inherited = _extraction_deck_disclosure(envelope, primary)
        if inherited is not None:
            return {"deck_drift": inherited}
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
