"""The report-level timeout hints of ``klt sim``: ``environment.
timeout_budget_hint`` (issue #2894) and ``environment.job_diagnostic``'s
``all_units_at_timeout`` (issue #2970).

Moved verbatim out of :mod:`klayout_tools.sim` (issue #10314, as that file's
size-ratchet pay-down): both are pure functions of the finished ``corners[]``
list and ``options.timeout_s`` that :func:`klayout_tools.sim._run_sim_corners`
attaches to its ``environment`` after the rollup. ``sim`` re-exports the two
hint builders and the diagnostic code self-aliased, so every
``klayout_tools.sim.<name>`` caller keeps working.
"""

from __future__ import annotations

import math
from typing import Any

#: Fraction of ``options.timeout_s`` at which a unit's runtime is reported as
#: a near-miss budget (issue #2894).
_TIMEOUT_HINT_FRACTION = 0.8


def _timeout_budget_hint(
    corners: list[dict[str, Any]], timeout_s: float
) -> dict[str, Any] | None:
    """Report-level hint that a failure is a per-unit time budget, not a
    netlist problem (issue #2894): present when any unit carries a
    ``timeout`` diagnostic or ran for >= 80% of ``options.timeout_s``."""
    runtimes = [
        float(c["runtime_s"])
        for c in corners
        if isinstance(c.get("runtime_s"), (int, float))
    ]
    timed_out = [
        c.get("corner_id")
        for c in corners
        if any(d.get("code") == "timeout" for d in c.get("diagnostics") or [])
    ]
    max_runtime = max(runtimes, default=0.0)
    if not timed_out and not (
        timeout_s > 0 and max_runtime >= _TIMEOUT_HINT_FRACTION * timeout_s
    ):
        return None
    suggested = math.ceil(max(max_runtime, timeout_s) * 2 / 60) * 60
    return {
        "max_unit_runtime_s": round(max_runtime, 3),
        "timeout_s": timeout_s,
        "suggested_timeout_s": suggested,
        "units_timed_out": len(timed_out),
        "message": (
            f"The longest unit ran {max_runtime:g}s against "
            f"options.timeout_s={timeout_s:g}s"
            + (f"; {len(timed_out)} unit(s) timed out" if timed_out else "")
            + ". This is a per-unit time budget, not a netlist problem: "
            f"raise options.timeout_s (for example to {suggested}s) and re-run."
        ),
    }


#: Code of the report-level diagnostic :func:`_job_timeout_diagnostic` emits
#: (issue #2970); listed in ``sim.DIAGNOSTIC_CODES``, but it never appears on
#: a corner, so selecting it in ``options.fail_on_diagnostic`` has no effect.
ALL_UNITS_AT_TIMEOUT_CODE = "all_units_at_timeout"

#: Relative tolerance for "this unit's ``runtime_s`` equals the timeout".
_AT_TIMEOUT_TOLERANCE = 0.02


def _job_timeout_diagnostic(
    corners: list[dict[str, Any]], timeout_s: float
) -> dict[str, Any] | None:
    """One job-level diagnostic when *every* unit hit the time budget
    (issue #2970): each unit carries a ``timeout``/``batch_job_timeout``
    diagnostic, or ran for exactly ``options.timeout_s``. N identical
    per-unit timeouts plus M "produced no value" measurement errors read
    like N independent failures; this says they are one cause. Needs >= 2
    units (a lone timeout is already unambiguous)."""

    def _at_timeout(corner: dict[str, Any]) -> bool:
        codes = {d.get("code") for d in corner.get("diagnostics") or []}
        if codes & {"timeout", "batch_job_timeout"}:
            return True
        runtime = corner.get("runtime_s")
        return (
            isinstance(runtime, (int, float))
            and timeout_s > 0
            and abs(runtime - timeout_s) <= _AT_TIMEOUT_TOLERANCE * timeout_s
        )

    if len(corners) < 2 or not all(_at_timeout(c) for c in corners):
        return None
    return {
        "code": ALL_UNITS_AT_TIMEOUT_CODE,
        "severity": "error",
        "units": len(corners),
        "timeout_s": timeout_s,
        "message": (
            f"All {len(corners)} units hit the time budget "
            f"(options.timeout_s={timeout_s:g}s). The per-unit runtime_s is "
            "the timeout, not a measured cost, and the job's elapsed time is "
            "far below units x timeout. Concurrent workers oversubscribing "
            "the host's cores is a common cause: check "
            "environment.threads_per_worker, or set "
            "options.threads_per_worker=1 and split the request."
        ),
    }


def _attach_timeout_budget_hint(
    environment: dict[str, Any], corners: list[dict[str, Any]], timeout_s: float
) -> None:
    """Add ``environment["timeout_budget_hint"]`` when
    :func:`_timeout_budget_hint` reports one (issue #2894). Additive/optional:
    absent unless a unit timed out or came within 80% of ``options.timeout_s``.
    Kept out of ``_run_sim_corners`` to hold its C901 complexity ratchet."""
    hint = _timeout_budget_hint(corners, timeout_s)
    if hint is not None:
        environment["timeout_budget_hint"] = hint
    job_diagnostic = _job_timeout_diagnostic(corners, timeout_s)
    if job_diagnostic is not None:
        environment["job_diagnostic"] = job_diagnostic
