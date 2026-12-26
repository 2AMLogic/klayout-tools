"""Replay a file deck under the name and content hash recorded in its report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._report_verify import get_path, resolve_committed_path
from .decks.user_deck import DeckChanged, DeckPin
from .evidence_canonicalize import rerun_not_run_result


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
    field = "provenance.deck.content_hash"
    return rerun_not_run_result(
        report_path,
        field=field,
        committed=exc.pin.content_hash,
        fresh=exc.actual,
        reason=f"the deck module {exc.pin.name!r} no longer hashes to the "
        f"recorded {field}, so it was not imported",
    )
