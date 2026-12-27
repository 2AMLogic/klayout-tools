"""Verify and replay file decks using the provenance recorded in their reports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._digest import content_hash
from ._report_verify import get_path, hash_check, resolve_committed_path
from .decks.user_deck import DeckChanged, DeckPin
from .evidence_canonicalize import rerun_not_run_result

_DECK_HASH_FIELD = "provenance.deck.content_hash"


def check_file_deck(
    committed: Mapping[str, Any], *, report_path: str | None
) -> dict[str, Any]:
    """Hash the recorded deck file without importing it, even without a name."""
    path = resolve_committed_path(committed["deck_file"], report_path=report_path)
    try:
        actual = content_hash(path)
    except OSError:
        actual = None
    return hash_check(
        _DECK_HASH_FIELD,
        get_path(committed, ("provenance", "deck", "content_hash")),
        actual,
    )


def replay_deck_file(
    committed: Mapping[str, Any], report_path: str | None, error_cls: type[Exception]
) -> str | None:
    deck_file = committed.get("deck_file")
    if deck_file is None or committed.get("engine") == "klayout-runset":
        return None
    resolved = resolve_committed_path(deck_file, report_path=report_path)
    if resolved is None:
        raise error_cls(f"--deck-file not found: {deck_file}")
    return resolved


def recorded_deck_pin(committed: Mapping[str, Any]) -> DeckPin:
    return DeckPin(
        get_path(committed, ("provenance", "deck", "name")),
        get_path(committed, ("provenance", "deck", "content_hash")),
    )


def deck_drift_result(report_path: str, exc: DeckChanged) -> dict[str, Any]:
    return rerun_not_run_result(
        report_path,
        field=_DECK_HASH_FIELD,
        committed=exc.pin.content_hash,
        fresh=exc.actual,
        reason=f"the deck module {exc.pin.name!r} no longer hashes to the "
        f"recorded {_DECK_HASH_FIELD}, so it was not imported",
    )
