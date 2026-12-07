"""Identify which analysis failed during ngspice's operating-point fallback.

ngspice can try a transient operating-point solve during OP, AC, DC and
other analyses. Its ``Transient op failed`` line names that solver. The
request or the engine's own analysis trailer identifies the analysis.
"""

from __future__ import annotations

import re
from typing import Any

from .sim_step_evidence import _STEP_MARKER_RE

_OP_FAILED_RE = re.compile(r"(?:Error|Warning):\s*Transient op failed\b", re.I)
_SOURCE_STEPPING_FAILED_RE = re.compile(
    r"^[ \t]*(?:Error|Warning|Note):[ \t]*source stepping failed\b[^\r\n]*",
    re.I | re.M,
)

# Deck-card runs can share a temperature banner. A completed or failed OP
# solve also bounds the search, so its evidence cannot leak into the next one.
_BOUNDARY_RE = re.compile(
    r"^[ \t]*(?:Doing analysis at TEMP =|klt_step_(?:begin|end)\b"
    r"|Initial Transient Solution|Operating point simulation skipped"
    r"|Note:[ \t]*Transient op finished successfully"
    r"|(?:Error|Warning):[ \t]*Transient op failed\b)",
    re.I | re.M,
)
_ANALYSIS_TRAILER_RE = re.compile(
    r"^[ \t]*(?:doAnalyses:[ \t]*(\w+):|(\w+) simulation\(s\) aborted"
    r"|(DC) solution failed -)",
    re.I | re.M,
)


def _analysis_kind(
    log: str, offset: int, analysis: dict[str, Any] | None
) -> str | None:
    """Use the engine trailer or, for a partial log, the active command."""
    boundary = _BOUNDARY_RE.search(log, offset)
    end = boundary.start() if boundary else len(log)
    trailer = _ANALYSIS_TRAILER_RE.search(log, offset, end)
    if trailer:
        # ngspice calls a standalone OP a "DC solution". "run" executes
        # deck cards and by itself identifies no particular analysis.
        kind = (trailer[1] or trailer[2] or "op").lower()
        if kind != "run":
            return kind
    if analysis is None:
        return None
    if "steps" not in analysis:
        return analysis["kind"]
    active = None
    for marker in _STEP_MARKER_RE.finditer(log, 0, offset):
        active = int(marker[2]) if marker[1] == "begin" else None
    steps = analysis["steps"]
    if active is not None and active < len(steps):
        return steps[active]["kind"]
    return None


def _stepping_line(log: str, failure_start: int) -> str | None:
    start = 0
    for boundary in _BOUNDARY_RE.finditer(log, 0, failure_start):
        start = boundary.end()
    stepping = None
    for attempt in _SOURCE_STEPPING_FAILED_RE.finditer(log, start, failure_start):
        stepping = attempt[0].strip()
    return stepping


def _startup_message(kind: str | None, stepping: str, raw: str, detail: str) -> str:
    if kind == "tran":
        phase = (
            f"ngspice aborted the transient at startup: timestep too small{detail}; "
            "source stepping failed and the transient's initial operating point was "
            "not found, so the analysis produced no result past t = 0"
        )
    else:
        owner = f" for the {kind} analysis" if kind else ""
        phase = (
            f"ngspice could not find the initial operating point{owner} "
            "after source stepping failed"
        )
        if kind is None:
            phase += "; for a transient this means no result past t = 0"
    return (
        f"{phase} (engine log: {stepping}; {raw}). The log establishes the failure "
        "phase, not the fault: before changing the circuit, compare the "
        "engine build reported in `environment.engine_build` (version banner "
        "and binary hash) with a run of the same deck known to start."
    )


def abort_message(
    log_text: str,
    match: re.Match[str] | None,
    raw_line: str,
    *,
    where: str,
    culprit: str,
    hint: str,
    analysis: dict[str, Any] | None = None,
) -> str:
    """Describe the first timestep error, using evidence local to its solve."""
    raw = raw_line.strip()
    if match and _OP_FAILED_RE.match(raw):
        kind = _analysis_kind(log_text, match.end(), analysis)
        start = log_text.rfind("\n", 0, match.start()) + 1
        stepping = _stepping_line(log_text, start)
        if stepping:
            return _startup_message(kind, stepping, raw, where + culprit)
        if kind not in (None, "tran"):
            return (
                f"ngspice could not find the operating point for the {kind} analysis "
                f"(engine log: {raw})."
            )
    return (
        f"ngspice aborted the transient: timestep too small{where}{culprit}; "
        "no results exist past the abort, so measurements beyond it produce "
        f"no value (engine log: {raw}).{hint}"
    )
