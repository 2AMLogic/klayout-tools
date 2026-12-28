"""Retained artifacts and measurement definitions in an offline simulation archive."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ._spice_text import circuit_lines, logical_lines
from .sim_errors import SimError


def artifact_paths(report: dict[str, Any]) -> Iterator[str]:
    """All file references in a scalar report, including plots and AC pass rawfiles."""
    for corner in report["corners"]:
        artifacts = corner.get("artifacts")
        if not isinstance(artifacts, dict):
            artifacts = {}
        yield from (value for value in artifacts.values() if isinstance(value, str))
        yield from (plot.get("path") for plot in artifacts.get("plots") or [])
        yield from (p.get("raw") for p in corner.get("passes") or [] if p.get("raw"))
    yield from (plot.get("path") for plot in report.get("plots") or [])
    yield from (m["plot"] for m in report["measurements"] if m.get("plot"))


def _read_artifact(path: str, root: str) -> str:
    with open(os.path.join(root, path), encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _card(text: str) -> str:
    """ngspice folds case and normalizes spacing in the failed card echo."""
    card = " ".join(text.lower().split())
    return (
        re.sub(r"\s*=\s*", "=", card).removeprefix(".measure ").removeprefix(".meas ")
    )


def _check_deck_cards(
    deck: str, expected: dict[str, str | None], corner_id: str
) -> None:
    observed: dict[str, list[str]] = {}
    for line in circuit_lines(logical_lines(deck)):
        tokens = line.lower().split()
        if len(tokens) >= 3 and tokens[0] in {".meas", ".measure"}:
            observed.setdefault(tokens[2], []).append(_card(line))
    for name, card in expected.items():
        if observed.get(name, []) != ([card] if card is not None else []):
            raise SimError(
                f"measurement {name!r}: the request card does not match "
                f"the retained deck for corner {corner_id!r}"
            )


def _check_failed_cards(
    log: str, expected: dict[str, str | None], corner_id: str, *, has_deck: bool
) -> set[str]:
    from . import sim

    unconfirmed: set[str] = set()
    for line in log.splitlines():
        match = sim._MEAS_FAILED_RE.match(line.strip())
        if not match:
            continue
        name = match[1].lower()
        if name not in expected:
            continue
        card = expected[name]
        if _card(line.strip()[: -len("failed!")]) == card:
            continue
        # ngspice substitutes parameter values and par() expressions before
        # echoing the card. Only its retained declaration can attest the source
        # expression when the echo no longer contains it.
        if card and any(marker in card for marker in ("{", "'", "par(")):
            if not has_deck:
                unconfirmed.add(name)
            continue
        raise SimError(
            f"measurement {name!r}: the request card does not match "
            f"the failed card echoed for corner {corner_id!r}"
        )
    return unconfirmed


def declared_cards(specs: list[dict[str, Any]]) -> dict[str, str | None]:
    """Normalized declarations shared by the corners of this request."""
    cards = {}
    for spec in specs:
        spice = spec.get("spice")
        cards[spec["name"].lower()] = (
            _card(" ".join(logical_lines(spice))) if spice else None
        )
    return cards


@dataclass(frozen=True)
class CornerEvidence:
    log: str
    log_problem: str | None
    unreached_names: set[str]
    unconfirmed_cards: set[str]


def corner_evidence(
    corner: dict[str, Any], cards: dict[str, str | None], root: str
) -> CornerEvidence:
    """Bind the live eligibility evidence to this corner and its declarations."""
    from . import sim

    artifacts = corner.get("artifacts")
    if not isinstance(artifacts, dict):
        artifacts = {}
    deck = None
    if isinstance(artifacts.get("deck"), str):
        try:
            deck = _read_artifact(artifacts["deck"], root)
        except OSError:
            pass  # A moved archive may have only its log.
    path = artifacts.get("log")
    log = ""
    problem = None
    if isinstance(path, str) and path:
        try:
            log = _read_artifact(path, root)
            if not log.strip():
                problem = f"the retained ngspice log '{path}' is empty"
        except OSError as exc:
            problem = (
                f"the retained ngspice log '{path}' cannot be read ({exc.strerror})"
            )
    else:
        problem = (
            "the archive retains no ngspice log for this corner "
            "(corners[].artifacts.log is null): a run with options.keep_artifacts "
            "keeps it, and the report's diagnostic text alone is not evidence"
        )
    if deck is not None:
        _check_deck_cards(deck, cards, corner["corner_id"])
    unconfirmed = _check_failed_cards(
        log, cards, corner["corner_id"], has_deck=deck is not None
    )
    return CornerEvidence(
        log, problem, sim._parse_meas_unreached_names(log), unconfirmed
    )
