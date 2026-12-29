"""Read ngspice's DC operating-point stepping narration."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

from .sim_step_evidence import _STEP_MARKER_RE

DC_HOMOTOPY_RECOVERY_CODE = "dc_homotopy_recovery"
TRANSIENT_OP_RECOVERY_CODE = "transient_op_recovery"

_TRANSIENT_OP = r"(?:Note:[ \t]*)?Transient op finished successfully"
_TRANSIENT_OP_RE = re.compile(rf"^[ \t]*{_TRANSIENT_OP}[ \t]*\r?$", re.M | re.I)
_METHOD = r"(dynamic gmin|true gmin|spice3 gmin|source) stepping"
_EVENTS = re.compile(
    rf"^[ \t]*(?:Note: Starting {_METHOD}|Warning: {_METHOD} failed|"
    rf"Note: {_METHOD} completed|{_TRANSIENT_OP})[ \t]*\r?$",
    re.MULTILINE | re.IGNORECASE,
)


def homotopy_recovery_diagnostic(log_text: str) -> dict[str, str] | None:
    """Describe the last completed homotopy and attempts leading up to it."""
    attempts: dict[str, str] = {}
    result = None
    for event in _EVENTS.finditer(log_text):
        started, failed, completed = event.groups()
        if started:
            attempts[started.lower()] = "attempted"
        elif failed:
            attempts[failed.lower()] = "failed"
        elif completed:
            method = completed.lower()
            attempts.pop(method, None)
            message = f"DC operating point recovered via {method} stepping"
            if attempts:
                message += " after " + ", ".join(
                    f"{name} stepping {outcome}" for name, outcome in attempts.items()
                )
            result = {
                "severity": "info",
                "code": DC_HOMOTOPY_RECOVERY_CODE,
                "recovered_via": method.replace(" ", "_") + "_stepping",
                "message": message,
            }
            attempts.clear()
        else:
            # A transient op completed this solve before any later stepping.
            attempts.clear()
    return result


def transient_op_diagnostic(log_text: str) -> dict[str, str] | None:
    """One successful transient operating-point fallback in this solve region."""
    if not _TRANSIENT_OP_RE.search(log_text):
        return None
    return {
        "severity": "info",
        "code": TRANSIENT_OP_RECOVERY_CODE,
        "recovered_via": "transient_op",
        "message": "ngspice reported a successful transient operating-point fallback",
    }


def _solve_regions(
    log_text: str, steps: Sequence[dict[str, Any]]
) -> Iterator[tuple[str | None, str]]:
    """Only the text between begin and end belongs to a named step."""
    step = None
    start = 0
    if steps:
        for marker in _STEP_MARKER_RE.finditer(log_text):
            yield step, log_text[start : marker.start()]
            index = int(marker[2])
            step = (
                steps[index]["name"]
                if marker[1] == "begin" and index < len(steps)
                else None
            )
            start = marker.end()
    yield step, log_text[start:]


def recovery_diagnostics(
    engine: str, log_text: str, steps: Sequence[dict[str, Any]] = ()
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return transient-op recoveries and the last post-grade stepping note."""
    fallbacks = []
    stepping = []
    if engine == "ngspice":
        for step, region in _solve_regions(log_text, steps):
            fields = {"step": step} if step is not None else {}
            if fallback := transient_op_diagnostic(region):
                fallbacks.append(fallback | fields)
            if diagnostic := homotopy_recovery_diagnostic(region):
                stepping = [diagnostic | fields]
    return fallbacks, stepping
