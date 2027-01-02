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

from typing import Any

from . import (
    sim_cause,
    sim_convergence_retry,
    sim_homotopy,
    sim_noise_spectrum,
    sim_on_absent,
    sim_stepping_narration,
    sim_terminal_voltage,
    sim_values_artifact,
    sim_waveform_artifact,
)
from .sim_errors import SimError
from .sim_measurement_grading import _ABSENT_STATUS, NOT_REACHED_STATUS
from .sim_measurement_results import not_reached_diagnostic
from .sim_reassess_evidence import CornerEvidence
from .sim_stepping_narration import blocks_not_reached

#: Outcome tokens of a candidate (``corners[].measurements[]`` entry the
#: request selected and the archive graded ``error`` or ``absent`` with no value).
REGRADED = "regraded"
RETAINED = "retained"

#: Why a candidate kept its archived grade (``reason`` of a ``retained`` row).
LOG_NOT_RETAINED = "log_not_retained"
NOT_A_WINDOW_MISS = "not_a_window_miss"
BLOCKED_BY_ENGINE_ERROR = "blocked_by_engine_error"
DIAGNOSTIC_MISSING = "measurement_diagnostic_missing"
OBSERVATION_MISMATCH = "archive_observation_mismatch"

MEASUREMENT_CODE = "measurement"
_FALLBACK_PREFIX = "ngspice reported .meas errors not matched to a missing measurement"


def _corner_measurements(
    corner: dict[str, Any], specs: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Require one archived result per request measurement before reusing its grade."""
    entries: dict[str, dict[str, Any]] = {}
    for entry in corner.get("measurements") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise SimError(f"corner {corner['corner_id']!r} has an unnamed measurement")
        name = entry["name"]
        if name in entries:
            raise SimError(
                f"corner {corner['corner_id']!r} repeats {name!r}: "
                "ambiguous measurement identity"
            )
        entries[name] = entry
    if entries.keys() != {spec["name"] for spec in specs}:
        raise SimError(
            f"corner {corner['corner_id']!r}: archived measurement names "
            "differ from the request"
        )
    return entries


def is_candidate(entry: dict[str, Any]) -> bool:
    """The null policy precedes both the error and optional-absent fallbacks."""
    return (
        entry.get("status") in {"error", _ABSENT_STATUS} and entry.get("value") is None
    )


def regrade_corner(
    corner: dict[str, Any],
    specs: list[dict[str, Any]],
    selected: list[str],
    *,
    analysis_kind: str,
    lint: list[dict[str, str]],
    evidence: CornerEvidence,
    fail_on_diagnostic: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Re-grade ``corner`` in place under the policy; one row per candidate.

    Each row carries the candidate's outcome and, once every candidate of the
    corner is settled, the corner's status before and after. A verified log
    can also supply a missing recovery diagnostic for any corner."""
    entries = _corner_measurements(corner, specs)
    _check_unselected_policy(entries, specs, selected)
    names = [n for n in selected if is_candidate(entries[n])]
    before = corner.get("status")
    window, post = _split_post_grade(corner.get("diagnostics") or [], lint)
    engine = [d for d in window if d.get("code") != MEASUREMENT_CODE]
    rows = []
    for name in names:
        spec = next(s for s in specs if s["name"] == name)
        entry = entries[name]
        original = entry["status"]
        if original == _ABSENT_STATUS and not spec.get("optional"):
            raise SimError(
                f"measurement {name!r} was archived as optional but the request is not"
            )
        row = _regrade_measurement(entry, spec, window, evidence, engine)
        rows.append(
            {
                "corner_id": corner.get("corner_id"),
                "measurement": name,
                "measurement_status": {"from": original, "to": entry["status"]},
                **row,
            }
        )
    needs_grading = any(row["outcome"] == REGRADED for row in rows)
    # A matching digest binds the log even when every selected card has a value.
    # Without a digest, a confirmed miss still corroborates the legacy log.
    if (evidence.log.verified or needs_grading) and not any(
        d.get("code") == sim_homotopy.TRANSIENT_OP_RECOVERY_CODE for d in window
    ):
        if fallback := sim_homotopy.transient_op_diagnostic(evidence.log.text):
            window.append(fallback)
            needs_grading = True
    if needs_grading:
        _settle(
            corner,
            window,
            post,
            specs,
            evidence.log.text,
            analysis_kind,
            fail_on_diagnostic,
        )
    for row in rows:
        row["corner_status"] = {"from": before, "to": corner.get("status")}
    return rows


def _check_unselected_policy(
    entries: dict[str, dict[str, Any]],
    specs: list[dict[str, Any]],
    selected: list[str],
) -> None:
    """Only a selected card's policy may change. An unselected sibling's
    archived status says which policy passed it, so the request must still
    declare that one: its grade is reused as it stands."""
    for spec in specs:
        name = spec["name"]
        if name in selected:
            continue
        status = entries[name].get("status")
        if status == NOT_REACHED_STATUS and spec.get("on_unreached") != "null":
            field = 'on_unreached: "null"'
        elif status == _ABSENT_STATUS and not spec.get("optional"):
            field = "optional: true"
        else:
            continue
        raise SimError(
            f"measurement {name!r} was archived as {status!r} but the request "
            f"does not declare {field}: only the policy of a card named by "
            "--on-unreached-null may change"
        )


def _split_post_grade(
    diagnostics: list[dict[str, Any]],
    lint: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Recover the inputs to _grade_corner before inserting a new verdict.

    DC lint is computed from the request by the live producer. Its code
    overlaps genuine measurement failures, so match its entire diagnostic.
    The grading markers -- the old inconclusive one, and the unevaluated
    one an opted-in absent measurement earned (issue #11903) -- are themselves
    outputs of grading, dropped here so _settle recomputes them.
    """
    from . import sim

    post_codes = {
        sim_homotopy.DC_HOMOTOPY_RECOVERY_CODE,
        *sim_waveform_artifact.POST_GRADING_CODES,
        sim_waveform_artifact.TOO_LARGE_CODE,
        sim_values_artifact.WRITE_FAILED_CODE,
        sim.CONVERGENCE_RETRY_DIAGNOSTIC_CODE,
        "engine_log_not_retained",
        "artifact_not_retained",
        *sim_terminal_voltage.DIAGNOSTIC_CODES,
    }
    markers = {
        sim.INCONCLUSIVE_DIAGNOSTIC_CODE,
        sim_on_absent.UNEVALUATED_DIAGNOSTIC_CODE,
    }
    for index, diag in enumerate(diagnostics):
        code = diag.get("code")
        if code in markers:
            # The markers are adjacent at the window's end, in grading order.
            return diagnostics[:index], _after_markers(diagnostics[index:], markers)
        if code in post_codes or diag in lint or _artifact_warning(diag):
            return diagnostics[:index], diagnostics[index:]
    return diagnostics[:], []


def _after_markers(
    diagnostics: list[dict[str, Any]], markers: set[str]
) -> list[dict[str, Any]]:
    for index, diag in enumerate(diagnostics):
        if diag.get("code") not in markers:
            return diagnostics[index:]
    return []


def _artifact_warning(diag: dict[str, Any]) -> bool:
    # These artifact writers share the selectable "unknown" code with
    # engine diagnostics, but run only after the corner has been graded.
    return (
        diag.get("code") == "unknown"
        and diag.get("severity") == "warning"
        and str(diag.get("message", "")).startswith(
            (
                "could not parse waveform rawfile:",
                "options.portable_artifacts: could not rewrite the persisted deck/log",
                f"{sim_noise_spectrum.RAW_NAME} was not written,",
                f"could not parse {sim_noise_spectrum.RAW_NAME}:",
            )
        )
    )


def _regrade_measurement(
    entry: dict[str, Any],
    spec: dict[str, Any],
    window: list[dict[str, Any]],
    evidence: CornerEvidence,
    engine: list[dict[str, Any]],
) -> dict[str, Any]:
    """One candidate's verdict, in the runtime's own order: the engine, then
    the evidence, then the diagnostic the re-grade replaces."""

    codes = sorted({str(d.get("code")) for d in engine if d.get("severity") == "error"})
    if any(code not in sim_stepping_narration.STEPPING_CODES for code in codes):
        return _retained(BLOCKED_BY_ENGINE_ERROR, _blocking(codes))
    if evidence.log.problem is not None:
        return _retained(LOG_NOT_RETAINED, evidence.log.problem)
    if evidence.log.changed:
        return _retained(
            OBSERVATION_MISMATCH,
            "the retained log's digest differs from the archived log",
        )
    name = spec["name"].lower()
    if name not in evidence.unreached_names:
        return _retained(
            NOT_A_WINDOW_MISS,
            "the retained log does not pair ngspice's `out of interval` reason "
            "with a `failed!` line for this card, so the miss is not confirmed",
        )
    if name in evidence.unconfirmed_cards:
        return _retained(
            "card_identity_unconfirmed",
            "the failed card echo contains a substituted expression and the "
            "original deck is unavailable to verify its definition",
        )
    if evidence.unattested:
        return _retained(
            "definition_unconfirmed",
            "the report records no request identity and the retained evidence "
            "cannot confirm the definition of: " + ", ".join(evidence.unattested),
        )
    if blocks_not_reached(engine, evidence.log.text):
        return _retained(BLOCKED_BY_ENGINE_ERROR, _blocking(codes))
    index = _no_value_index(window, spec, entry["status"])
    if index is None:
        return _retained(
            DIAGNOSTIC_MISSING,
            "the archived corner has no unique no-value diagnostic for this "
            "card, so its original grade cannot be attributed to the miss",
        )
    if _contradicts_window_miss(window[index]["message"]):
        return _retained(
            OBSERVATION_MISMATCH,
            "the archived measurement diagnostic reports a different engine failure",
        )
    _apply(entry, spec, window, index)
    return {"outcome": REGRADED}


def _blocking(codes: list[str]) -> str:
    return "an error-severity engine diagnostic remains effective: " + ", ".join(codes)


def _retained(reason: str, detail: str) -> dict[str, Any]:
    return {
        "outcome": RETAINED,
        "reason": reason,
        "detail": detail,
    }


def _no_value_index(
    window: list[dict[str, Any]], spec: dict[str, Any], original: str
) -> int | None:
    """Locate the live grader's diagnostic for this particular missing value."""
    from . import sim

    if original == _ABSENT_STATUS:
        _, absent = sim._absent_measurement(spec)
        hits = [i for i, d in enumerate(window) if d == absent]
    else:
        prefix = f"measurement '{spec['name']}' produced no value"
        hits = [
            i
            for i, d in enumerate(window)
            if d.get("code") == MEASUREMENT_CODE
            and d.get("severity") == "error"
            and str(d.get("message", "")).startswith(prefix)
        ]
    return hits[0] if len(hits) == 1 else None


def _contradicts_window_miss(message: str) -> bool:
    """Legacy reports may name an engine failure even when a log was replaced."""
    return (
        sim_cause._REPORTED_CAUSE_PREFIX in message
        and not sim_cause.reports_window_miss(message)
    )


def _apply(
    entry: dict[str, Any],
    spec: dict[str, Any],
    window: list[dict[str, Any]],
    index: int,
) -> None:
    """Turn the archived miss into the ``not_reached`` entry the live grader
    writes, in place: the result, its diagnostic (replaced where the error
    stood) and the corner-level unattributed-errors warning that the live run
    only emits while some measurement error remains."""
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
    absent = sim_on_absent.unevaluated(specs, results)
    corner["status"] = sim._grade_corner(window, results, disqualifying, absent)
    corner["diagnostics"] = window
    for diagnostic in post:
        if (
            diagnostic["code"] == sim.CONVERGENCE_RETRY_DIAGNOSTIC_CODE
            and diagnostic["severity"] == "info"
        ):
            # A skipped retry explains the error grade. Actual retries remain
            # part of the history of how the archived observations were made.
            sim_convergence_retry.note_not_retried(corner)
        else:
            window.append(diagnostic)
    sim_terminal_voltage.reapply(corner)  # issue #12146


def legacy_diagnostic_policy(
    report: dict[str, Any], request: dict[str, Any]
) -> tuple[str, ...]:
    """The codes a report without ``corners[].fail_on_diagnostic`` was graded
    under, as far as the request and its diagnostics attest them."""
    from . import sim

    codes = set(
        sim._validate_fail_on_diagnostic(
            (request.get("options") or {}).get("fail_on_diagnostic")
        )
    )
    # Old reports only attest the effective codes that actually disqualified
    # a corner. Carry them forward even when they came from a CLI override.
    prefix = sim.INCONCLUSIVE_DIAGNOSTIC_PREFIX
    for corner in report["corners"]:
        if "fail_on_diagnostic" in corner:
            continue
        for diagnostic in corner.get("diagnostics") or []:
            message = diagnostic.get("message", "")
            if diagnostic.get("code") == sim.INCONCLUSIVE_DIAGNOSTIC_CODE and (
                message.startswith(prefix)
            ):
                codes.update(message.removeprefix(prefix).split(", "))
    return tuple(sorted(codes))


def corner_diagnostic_policy(
    corner: dict[str, Any], legacy_policy: tuple[str, ...]
) -> tuple[str, ...]:
    from . import sim

    if "fail_on_diagnostic" in corner:
        return sim._validate_fail_on_diagnostic(corner["fail_on_diagnostic"])
    return legacy_policy
