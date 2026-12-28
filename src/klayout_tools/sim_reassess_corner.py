"""Per-corner re-grade of an archived ``klt sim`` corner under
``on_unreached: "null"`` (issue #11395).

:mod:`klayout_tools.sim_reassess` owns the request/report checks and the
report-level rollup; this module owns one corner. It replays exactly what
:func:`klayout_tools.sim._run_corner` does for a window miss the request
opted into, reading the evidence the archive retained instead of a live run:

- the corner's ``artifacts.log`` must pair ngspice's ``out of interval``
  reason with the card's ``failed!`` line (:func:`sim._parse_meas_unreached_names`,
  the runtime's own matcher) -- the report's ``measurement`` diagnostic
  carries only the reason and a hint, which never establish eligibility;
- no error-severity *engine* diagnostic may remain effective
  (:func:`sim_stepping_narration.blocks_not_reached`): a diverged solve, a
  timeout, or an abort trailer keeps the miss ``error`` exactly as at run
  time, while unaborted stepping narration does not block it (#7906).

A confirmed miss becomes the ``not_reached`` entry the live grader writes
(:func:`sim_measurement_results.not_reached_diagnostic`), the corner's
recovered-stepping downgrade, ``options.fail_on_diagnostic`` sampling and
aggregate grade are recomputed with the runtime's own functions, and a
candidate that cannot be confirmed keeps its archived grade with a reason.
"""

from __future__ import annotations

import os
from typing import Any

from . import (
    sim_homotopy,
    sim_stepping_narration,
    sim_values_artifact,
    sim_waveform_artifact,
)
from .sim_errors import SimError
from .sim_measurement_grading import NOT_REACHED_STATUS
from .sim_measurement_results import not_reached_diagnostic
from .sim_stepping_narration import blocks_not_reached

#: Outcome tokens of a candidate (``corners[].measurements[]`` entry the
#: request selected and the archive graded ``error`` with no value).
REGRADED = "regraded"
RETAINED = "retained"

#: Why a candidate kept its archived grade (``reason`` of a ``retained`` row).
LOG_NOT_RETAINED = "log_not_retained"
NOT_A_WINDOW_MISS = "not_a_window_miss"
BLOCKED_BY_ENGINE_ERROR = "blocked_by_engine_error"
DIAGNOSTIC_MISSING = "measurement_diagnostic_missing"

MEASUREMENT_CODE = "measurement"
_FALLBACK_PREFIX = "ngspice reported .meas errors not matched to a missing measurement"


def _post_grade_codes() -> frozenset[str]:
    """The diagnostic codes ``_run_corner`` appends after the corner was
    graded, so they trail the grading window in an archived corner. Split off
    before the re-grade so an ``inconclusive`` marker lands where the live run
    would have put it. Read at call time: this module imports
    :mod:`sim_errors`, so it must not load the ``sim`` orchestrator at import
    time."""
    from . import sim

    return frozenset(
        {
            sim_homotopy.DC_HOMOTOPY_RECOVERY_CODE,
            sim_waveform_artifact.VECTORS_MISSING_CODE,
            sim_values_artifact.WRITE_FAILED_CODE,
            sim.CONVERGENCE_RETRY_DIAGNOSTIC_CODE,
            "engine_log_not_retained",
        }
    )


def entry_of(corner: dict[str, Any], name: str) -> dict[str, Any]:
    """The corner's one ``measurements[]`` entry named ``name``."""
    entries = [m for m in corner.get("measurements") or [] if m.get("name") == name]
    if len(entries) != 1:
        raise SimError(
            f"corner '{corner.get('corner_id')}' reports measurement {name!r} "
            f"{len(entries)} time(s): ambiguous measurement identity"
        )
    return entries[0]


def is_candidate(entry: dict[str, Any]) -> bool:
    """A value-less ``error`` entry: the only grade ``on_unreached: "null"``
    can change (a reached target or an archived ``not_reached`` stands)."""
    return entry.get("status") == "error" and entry.get("value") is None


def regrade_corner(
    corner: dict[str, Any],
    specs: list[dict[str, Any]],
    selected: list[str],
    *,
    analysis_kind: str,
    fail_on_diagnostic: tuple[str, ...],
    log_root: str,
) -> list[dict[str, Any]]:
    """Re-grade ``corner`` in place under the policy; one row per candidate.

    Each row carries the candidate's outcome and, once every candidate of the
    corner is settled, the corner's status before and after. Nothing else in
    the corner changes."""
    names = [n for n in selected if is_candidate(entry_of(corner, n))]
    if not names:
        return []
    before = corner.get("status")
    window, post = _split_post_grade(corner.get("diagnostics") or [])
    log_text, log_problem = _read_log(corner, log_root)
    engine = [d for d in window if d.get("code") != MEASUREMENT_CODE]
    rows = []
    for name in names:
        spec = next(s for s in specs if s["name"] == name)
        row = _decide(name, spec, window, log_text, log_problem, engine)
        if row["outcome"] == REGRADED:
            _apply(corner, spec, window, row.pop("_index"))
        rows.append({"corner_id": corner.get("corner_id"), "measurement": name, **row})
    if any(row["outcome"] == REGRADED for row in rows):
        assert log_text is not None
        _settle(
            corner, window, post, specs, log_text, analysis_kind, fail_on_diagnostic
        )
    for row in rows:
        row["corner_status"] = {"from": before, "to": corner.get("status")}
    return rows


def _split_post_grade(
    diagnostics: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cut = len(diagnostics)
    post_grade = _post_grade_codes()
    while cut and str(diagnostics[cut - 1].get("code")) in post_grade:
        cut -= 1
    return [dict(d) for d in diagnostics[:cut]], [dict(d) for d in diagnostics[cut:]]


def _read_log(corner: dict[str, Any], log_root: str) -> tuple[str | None, str | None]:
    """``(text, problem)`` of the corner's retained ngspice log: exactly one
    of the two is set. A relative path resolves against the report's own
    directory."""
    artifacts = corner.get("artifacts")
    path = artifacts.get("log") if isinstance(artifacts, dict) else None
    if not isinstance(path, str) or not path:
        return None, (
            "the archive retains no ngspice log for this corner "
            "(corners[].artifacts.log is null): a run with options.keep_artifacts "
            "keeps it, and the report's diagnostic text alone is not evidence"
        )
    if not os.path.isabs(path):
        path = os.path.join(log_root, path)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        return (
            None,
            f"the retained ngspice log '{path}' cannot be read ({exc.strerror})",
        )
    if not text.strip():
        return None, f"the retained ngspice log '{path}' is empty"
    return text, None


def _decide(
    name: str,
    spec: dict[str, Any],
    window: list[dict[str, Any]],
    log_text: str | None,
    log_problem: str | None,
    engine: list[dict[str, Any]],
) -> dict[str, Any]:
    """One candidate's verdict, in the runtime's own order: the engine, then
    the evidence, then the diagnostic the re-grade replaces."""
    from . import sim

    codes = sorted({str(d.get("code")) for d in engine if d.get("severity") == "error"})
    if any(code not in sim_stepping_narration.STEPPING_CODES for code in codes):
        return _retained(BLOCKED_BY_ENGINE_ERROR, _blocking(codes))
    if log_problem is not None:
        return _retained(LOG_NOT_RETAINED, log_problem)
    assert log_text is not None
    if str(name).lower() not in sim._parse_meas_unreached_names(log_text):
        return _retained(
            NOT_A_WINDOW_MISS,
            "the retained log does not pair ngspice's `out of interval` reason "
            "with a `failed!` line for this card, so the miss is not confirmed",
        )
    if blocks_not_reached(engine, log_text):
        return _retained(BLOCKED_BY_ENGINE_ERROR, _blocking(codes))
    index = _no_value_index(window, name)
    if index is None:
        return _retained(
            DIAGNOSTIC_MISSING,
            "the archived corner carries no 'measurement' error diagnostic for "
            "this card, so its original grade cannot be attributed to the miss",
        )
    return {
        "outcome": REGRADED,
        "measurement_status": {"from": "error", "to": NOT_REACHED_STATUS},
        "_index": index,
    }


def _blocking(codes: list[str]) -> str:
    return "an error-severity engine diagnostic remains effective: " + ", ".join(codes)


def _retained(reason: str, detail: str) -> dict[str, Any]:
    return {
        "outcome": RETAINED,
        "reason": reason,
        "detail": detail,
        "measurement_status": {"from": "error", "to": "error"},
    }


def _no_value_index(window: list[dict[str, Any]], name: str) -> int | None:
    """Where the grading window holds this card's ``produced no value`` error
    (the message ``sim._no_value_message`` writes), or ``None``."""
    prefix = f"measurement '{name}' produced no value"
    hits = [
        i
        for i, d in enumerate(window)
        if d.get("code") == MEASUREMENT_CODE
        and d.get("severity") == "error"
        and str(d.get("message", "")).startswith(prefix)
    ]
    return hits[0] if len(hits) == 1 else None


def _apply(
    corner: dict[str, Any],
    spec: dict[str, Any],
    window: list[dict[str, Any]],
    index: int,
) -> None:
    """Turn the archived miss into the ``not_reached`` entry the live grader
    writes, in place: the result, its diagnostic (replaced where the error
    stood) and the corner-level unattributed-errors warning that the live run
    only emits while some measurement error remains."""
    entry = entry_of(corner, spec["name"])
    entry.update({"status": NOT_REACHED_STATUS, "value": None, "margin": None})
    window[index] = not_reached_diagnostic(spec)
    if not any(
        d.get("code") == MEASUREMENT_CODE and d.get("severity") == "error"
        for d in window
    ):
        window[:] = [d for d in window if not _is_fallback(d)]


def _is_fallback(diagnostic: dict[str, Any]) -> bool:
    return (
        diagnostic.get("code") == MEASUREMENT_CODE
        and diagnostic.get("severity") == "warning"
        and str(diagnostic.get("message", "")).startswith(_FALLBACK_PREFIX)
    )


def _settle(
    corner: dict[str, Any],
    window: list[dict[str, Any]],
    post: list[dict[str, Any]],
    specs: list[dict[str, Any]],
    log_text: str,
    analysis_kind: str,
    fail_on_diagnostic: tuple[str, ...],
) -> None:
    """The corner-level steps ``_run_corner`` takes after its measurements are
    graded: recovered-stepping downgrade, ``fail_on_diagnostic`` sampled before
    that downgrade, the aggregate grade, then the post-grade diagnostics."""
    from . import sim

    results = corner["measurements"]
    recovered = sim._recovered_from_stepping(specs, results, log_text)
    disqualifying = sorted(
        {d["code"] for d in window if d["code"] in fail_on_diagnostic}
    )
    if recovered:
        sim._downgrade_stepping_diagnostics(window, bool(specs), analysis_kind)
    corner["status"] = sim._grade_corner(window, results, disqualifying)
    corner["diagnostics"] = [*window, *post]
