"""Retained artifacts and measurement definitions in an offline simulation archive."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from typing import Any

from . import (
    sim_analysis_overrides,
    sim_passes,
    sim_plot,
    sim_post_commands,
    sim_twoport,
)
from ._spice_text import circuit_lines, logical_lines
from .sim_artifact_paths import artifact_base
from .sim_corner_point import CornerPoint
from .sim_errors import SimError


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
    # A whole value after "=": a bare run, or brace/quote/nested-paren groups.
    r"(?<==)(?:[^\s(){}']|\{[^{}]*\}|'[^']*'"
    r"|\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))+"
    r"|\{[^{}]+\}|'[^']+'|\bpar\((?:[^()]|\([^()]*\))*\)"
)
#: A value ngspice echoes as written.
_LITERAL_VALUE = re.compile(r"last|[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?[a-z]*")
# ``par(...)`` echoes as the vector ngspice made for it: ``v(pa_00)``.
_EVALUATED_VALUE = r"(?:[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?|pa_\d+|v\(pa_\d+\))"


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
    transforms = ["linearize"] if analysis.get("linearize") is True else []
    transforms += sim_post_commands.control_lines(analysis)
    # The scalar deck may run additional searches after its main analysis.
    if observed[: len(expected)] != [_card(line) for line in expected] or (
        [
            line
            for line in control
            if line.split(" ")[0] in sim_post_commands.ALLOWED_COMMANDS
        ]
        != [_card(line) for line in transforms]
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
    save_lines: list[str],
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
    if [line for line in control if line.partition(" ")[0] == "save"] != save_lines:
        raise SimError(
            f"the request's saved vectors (options.save_mode or options.save_vectors) "
            f"do not match the retained deck for corner {point.corner_id!r}"
        )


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


@dataclass(frozen=True)
class SectionLibs:
    """The request's model libraries on this host: the one each corner's model
    sections read, in order, and the digest of every distinct path."""

    by_corner: dict[str, list[str | None]]
    digests: dict[str | None, str | None]


def _deck_libs(deck: str) -> list[tuple[str, str]]:
    """``(library path, section)`` of each ``.lib`` card, in deck order."""
    return [
        (" ".join(tokens[1:-1]).strip("'\""), tokens[-1].lower())
        for line in logical_lines(deck)
        if len(tokens := line.split()) >= 3 and tokens[0].lower() == ".lib"
    ]


def _pairing_unconfirmed(
    used: list[Any],
    expected: list[Any],
    known: set[Any],
    mismatch: SimError,
) -> bool:
    """``used`` and ``expected`` name the library of each section, by digest or
    path. Refuse a section paired with another of the request's libraries;
    ``True`` when an unfamiliar name (a runner's or a moved copy) leaves the
    pairing open because the request has several to choose from."""
    if any(u != e and u in known for u, e in zip(used, expected, strict=False)):
        raise mismatch
    return used != expected and len(known) > 1


def _sections_unconfirmed(
    corner: dict[str, Any],
    point: CornerPoint,
    deck: str | None,
    attested: bool,
    libs: SectionLibs,
) -> bool:
    """Refuse other model sections, or other section/library pairs, than the
    corner ran under the same process name. ``True`` when nothing retained says
    which those were."""
    mismatch = SimError(
        f"corner {point.corner_id!r}: request process sections differ from the archive"
    )
    recorded = corner.get("process_sections")
    if recorded is not None and recorded != point.process_sections:
        raise mismatch
    if point.process is None:
        return False
    paths = libs.by_corner[point.corner_id]
    known = set(libs.digests.values())
    used = corner.get("process_section_lib_sha256")
    if isinstance(used, list):
        expected = [libs.digests[path] for path in paths]
        return _pairing_unconfirmed(used, expected, known, mismatch)
    if deck is not None:
        cards = _deck_libs(deck)
        sections = point.process_sections or [point.process]
        if [section for _, section in cards] != [s.lower() for s in sections]:
            raise mismatch
        return _pairing_unconfirmed(
            [path for path, _ in cards], paths, set(libs.digests), mismatch
        )
    # A report with the request identity records every bundle's sections.
    if recorded is None:
        return not (attested and point.process_sections is None)
    return len(known) > 1


def _matches_substituted_card(card: str, echo: str) -> bool:
    """Permit substitution in value positions and require the rest of the echo."""
    pieces: list[str] = []
    start = 0
    for value in _SUBSTITUTED_VALUE.finditer(card):
        if _LITERAL_VALUE.fullmatch(value[0]):
            continue
        # A vector such as ``v(b)`` is echoed as written, an expression as
        # the number it evaluated to.
        either = f"(?:{re.escape(value[0])}|{_EVALUATED_VALUE})"
        pieces.extend((re.escape(card[start : value.start()]), either))
        start = value.end()
    return (
        bool(pieces)
        and re.fullmatch("".join(pieces) + re.escape(card[start:]), echo) is not None
    )


def _check_failed_cards(
    log: str, expected: dict[str, str | None], corner_id: str, *, has_deck: bool
) -> tuple[set[str], set[str]]:
    """``(unconfirmed, verbatim)``: cards only a missing deck could confirm,
    and cards the log echoes exactly as declared."""
    from . import sim

    unconfirmed: set[str] = set()
    verbatim: set[str] = set()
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
            verbatim.add(name)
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
    return unconfirmed, verbatim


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
    unattested: tuple[str, ...]


def _read_deck(path: Any, root: str) -> str | None:
    if isinstance(path, str):
        try:
            return _read_artifact(path, root)
        except OSError:
            pass  # A moved archive may have only its log.
    return None


@dataclass(frozen=True)
class _Log:
    text: str = ""
    problem: str | None = None
    changed: bool = False
    verified: bool = False


def _read_log(path: Any, archived_digest: str | None, root: str) -> _Log:
    """The retained log, and how it compares with the digest recorded for it."""
    if not isinstance(path, str) or not path:
        return _Log(
            problem="the archive retains no ngspice log for this corner "
            "(corners[].artifacts.log is null): a run with options.keep_artifacts "
            "keeps it, and the report's diagnostic text alone is not evidence"
        )
    try:
        with open(os.path.join(root, path), "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        return _Log(
            problem=f"the retained ngspice log '{path}' cannot be read ({exc.strerror})"
        )
    text = raw.decode("utf-8", errors="replace")
    matches = hashlib.sha256(raw).hexdigest() == archived_digest
    return _Log(
        text,
        None if text.strip() else f"the retained ngspice log '{path}' is empty",
        archived_digest is not None and not matches,
        matches,
    )


def _artifact_root(
    corner: dict[str, Any], outdir: Any, request_path: str, report_path: str
) -> str:
    """Where this corner's relative artifact paths resolve. A ``--portable-paths``
    report names that directory in ``outdir`` (on the corner after a merge of
    unlike bases); otherwise, or for one outside the checkout, it is the
    report's own directory."""
    report_dir = os.path.dirname(os.path.abspath(report_path))
    outdir = corner.get("outdir", outdir)
    if not isinstance(outdir, dict):
        return report_dir
    return artifact_base(outdir, request_path, report_dir) or report_dir


def corner_evidence(
    corner: dict[str, Any],
    cards: dict[str, str | None],
    specs: list[dict[str, Any]],
    analysis: dict[str, Any],
    point: CornerPoint,
    archive: tuple[Any, str, str],
    unattested: tuple[str, ...] | None,
    libs: SectionLibs,
    save_lines: list[str],
) -> CornerEvidence:
    """Bind the live eligibility evidence to this corner and its declarations.

    ``archive`` is the report's ``outdir``, the request path and the report path.
    ``unattested`` is ``None`` when the report records the request's identity,
    else what even a retained deck cannot confirm. The identity settles the
    declarations, so the deck is matched only without it, and the log's card
    echoes only without it or without a verified log digest."""
    from . import sim

    artifacts = corner.get("artifacts")
    if not isinstance(artifacts, dict):
        artifacts = {}
    root = _artifact_root(corner, *archive)
    deck = _read_deck(artifacts.get("deck"), root)
    log = _read_log(artifacts.get("log"), corner.get("log_sha256"), root)
    attested = unattested is None
    if deck is not None and not attested:
        _check_deck(deck, cards, specs, analysis, point, save_lines)
    sections = _sections_unconfirmed(corner, point, deck, attested, libs)
    if log.changed:
        return CornerEvidence(log.text, log.problem, True, set(), set(), ())
    unconfirmed: set[str] = set()
    definitions: tuple[str, ...] = ()
    if not (attested and log.verified):
        unconfirmed, verbatim = _check_failed_cards(
            log.text, cards, corner["corner_id"], has_deck=deck is not None
        )
        definitions = _unconfirmed_definitions(
            unattested, specs, deck is not None, verbatim
        )
    if sections:
        definitions += ("corners.process sections",)
    return CornerEvidence(
        log.text,
        log.problem,
        False,
        sim._parse_meas_unreached_names(log.text),
        unconfirmed,
        definitions,
    )


def _unconfirmed_definitions(
    unattested: tuple[str, ...] | None,
    specs: list[dict[str, Any]],
    has_deck: bool,
    verbatim: set[str],
) -> tuple[str, ...]:
    """What one corner cannot confirm: nothing once the request identity is
    recorded; without a deck, the saved vectors and everything the log does
    not echo as declared."""
    if unattested is None:
        return ()
    if has_deck:
        return unattested
    return (
        *(str(s["name"]) for s in specs if s["name"].lower() not in verbatim),
        "options.save_mode/save_vectors",
    )
