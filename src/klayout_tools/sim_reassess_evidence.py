"""Retained artifacts and measurement definitions in an offline simulation archive."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from . import sim_analysis_overrides, sim_passes, sim_plot, sim_twoport
from ._spice_text import circuit_lines, logical_lines
from .sim_corner_point import CornerPoint
from .sim_errors import SimError


def artifact_paths(report: dict[str, Any]) -> Iterator[str]:
    """All file references in a scalar report, including plots and AC pass rawfiles."""
    for corner in report.get("corners") or []:
        artifacts = corner.get("artifacts")
        if not isinstance(artifacts, dict):
            artifacts = {}
        yield from (value for value in artifacts.values() if isinstance(value, str))
        yield from (plot.get("path") for plot in artifacts.get("plots") or [])
        yield from (p.get("raw") for p in corner.get("passes") or [] if p.get("raw"))
    yield from (plot.get("path") for plot in report.get("plots") or [])
    yield from (m["plot"] for m in report.get("measurements") or [] if m.get("plot"))


def attach_plots(
    measurements: list[dict[str, Any]],
    corners: list[dict[str, Any]],
    specs: list[dict[str, Any]],
    plots: list[dict[str, str]],
) -> None:
    """Link the retained SVG for each measurement's derived worst-case corner."""
    signals_by_name, _ = sim_plot.prepare_annotations(specs)
    plots_by_corner: dict[str, list[dict[str, str]]] = {}
    for plot in plots:
        plots_by_corner.setdefault(plot["corner_id"], []).append(plot)
    for corner in corners:
        if corner_plots := (corner.get("artifacts") or {}).get("plots"):
            plots_by_corner[corner["corner_id"]] = corner_plots
    for entry in measurements:
        entry["plot"] = sim_plot.measurement_plot_path(
            entry, signals_by_name.get(entry["name"]), plots_by_corner
        )


def _read_artifact(path: str, root: str) -> str:
    with open(os.path.join(root, path), encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _card(text: str) -> str:
    """ngspice folds case and normalizes spacing in the failed card echo."""
    card = " ".join(text.lower().split())
    return (
        re.sub(r"\s*=\s*", "=", card).removeprefix(".measure ").removeprefix(".meas ")
    )


_SOLVER_COMMANDS = frozenset("ac dc disto noise op pz sens sp tf tran".split())
_SUBSTITUTED_VALUE = re.compile(
    r"\{[^{}]+\}|'[^']+'|\bpar\((?:[^()]|\([^()]*\))*\)"
    r"|(?<==)(?!last\b)[a-z_][a-z0-9_]*(?=\s|$)"
)
_EVALUATED_VALUE = r"(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?|pa_\d+)"


def _solver_commands(lines: list[str]) -> list[str]:
    return [
        line for line in lines if line and line.split()[0].lower() in _SOLVER_COMMANDS
    ]


def _check_deck_analysis(
    control: list[str],
    analysis: dict[str, Any],
    point: CornerPoint,
    specs: list[dict[str, Any]],
) -> None:
    """Compare the effective solver command, including corner overrides and UIC."""
    if sim_passes.is_passes_analysis(analysis):
        expected = _solver_commands(sim_passes.control_lines(analysis, ".", specs))
    elif sim_twoport.is_twoport(analysis):
        expected = _solver_commands(sim_twoport.control_lines(analysis, "."))
    else:
        kind = analysis["kind"]
        expected = [f"{kind} {sim_analysis_overrides.deck_args(point, analysis)}"]
    observed = _solver_commands(control)
    # The scalar deck may run additional searches after its main analysis.
    if observed[: len(expected)] != [_card(line) for line in expected] or (
        ("linearize" in control) != (analysis.get("linearize") is True)
    ):
        raise SimError(
            f"the request analysis does not match the retained deck "
            f"for corner {point.corner_id!r}"
        )


def _check_deck(
    deck: str,
    cards: dict[str, str | None],
    specs: list[dict[str, Any]],
    analysis: dict[str, Any],
    point: CornerPoint,
) -> None:
    lines = logical_lines(deck)
    observed: dict[str, list[str]] = {}
    for line in circuit_lines(lines):
        tokens = line.lower().split()
        if len(tokens) >= 3 and tokens[0] in {".meas", ".measure"}:
            observed.setdefault(tokens[2], []).append(_card(line))
    for name, card in cards.items():
        if observed.get(name, []) != ([card] if card is not None else []):
            raise SimError(
                f"measurement {name!r}: the request card does not match "
                f"the retained deck for corner {point.corner_id!r}"
            )

    normalized = [_card(line) for line in lines]
    try:
        start = normalized.index(".control")
        end = normalized.index(".endc", start + 1)
    except ValueError:
        raise SimError(
            f"retained deck for corner {point.corner_id!r} has no control block"
        ) from None
    control = normalized[start + 1 : end]
    _check_deck_analysis(control, analysis, point, specs)
    _check_deck_expressions(control, specs, point.corner_id)


def _check_deck_expressions(
    control: list[str], specs: list[dict[str, Any]], corner_id: str
) -> None:
    # The producer marks the assignment for each declared scalar expression.
    # Use its let line as well so decks predating the markers can be checked.
    assignments = {
        name: line
        for line in control
        if line.startswith("let ") and (name := line[4:].partition("=")[0])
    }
    for spec in specs:
        name = spec["name"].lower()
        expr = spec.get("expr")
        if assignments.get(name) != (_card(f"let {name} = {expr}") if expr else None):
            raise SimError(
                f"measurement {name!r}: the request expression does not match "
                f"the retained deck for corner {corner_id!r}"
            )


def _matches_substituted_card(card: str, echo: str) -> bool:
    """Permit substitution in value positions and require the rest of the echo."""
    pieces: list[str] = []
    start = 0
    for value in _SUBSTITUTED_VALUE.finditer(card):
        pieces.extend((re.escape(card[start : value.start()]), _EVALUATED_VALUE))
        start = value.end()
    return (
        bool(pieces)
        and re.fullmatch("".join(pieces) + re.escape(card[start:]), echo) is not None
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
        echo = _card(line.strip()[: -len("failed!")])
        if echo == card:
            continue
        # ngspice substitutes parameter values and par() expressions before
        # echoing the card. Only its retained declaration can attest the source
        # expression when the echo no longer contains it.
        if card and _matches_substituted_card(card, echo):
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
    log_changed: bool
    unreached_names: set[str]
    unconfirmed_cards: set[str]


def corner_evidence(
    corner: dict[str, Any],
    cards: dict[str, str | None],
    specs: list[dict[str, Any]],
    analysis: dict[str, Any],
    point: CornerPoint,
    root: str,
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
    log_changed = False
    if isinstance(path, str) and path:
        try:
            with open(os.path.join(root, path), "rb") as handle:
                raw = handle.read()
            log = raw.decode("utf-8", errors="replace")
            archived_digest = corner.get("log_sha256")
            log_changed = archived_digest is not None and (
                hashlib.sha256(raw).hexdigest() != archived_digest
            )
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
        _check_deck(deck, cards, specs, analysis, point)
    if log_changed:
        return CornerEvidence(log, problem, True, set(), set())
    unconfirmed = _check_failed_cards(
        log, cards, corner["corner_id"], has_deck=deck is not None
    )
    return CornerEvidence(
        log, problem, False, sim._parse_meas_unreached_names(log), unconfirmed
    )
