"""Name why a batch job ended ``failed`` with a ``klt sim`` verdict exit
(issue #4964). Split out of ``sim_batch.py`` to keep it under its size ceiling."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from .sim_terminal_voltage import CHECK_KEY

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig

#: Errored/failed units named individually in ``exit_reason.units`` (bounded so a
#: 210-unit report cannot bloat the envelope).
MAX_NAMED_UNITS = 5


def status_exit_code(status: dict[str, Any]) -> int | None:
    """``status.json``'s ``exit_code`` as an int -- the harness writes it as
    a string (and as ``""`` when the job never ran)."""
    try:
        return int(str(status.get("exit_code", "")).strip())
    except (TypeError, ValueError):
        return None


def failed_job_detail(status: dict[str, Any]) -> str:
    """Keep harness detail and include the structured exit code when known."""
    detail = str(status.get("detail") or "").strip()
    exit_code = status_exit_code(status)
    if exit_code is None:
        return detail
    exit_detail = f"job command exited {exit_code}"
    if not detail or detail == exit_detail:
        return exit_detail
    return f"{detail}; {exit_detail}"


def _unit_summary(report: dict[str, Any]) -> dict[str, Any] | None:
    """Counts by unit status plus the first :data:`MAX_NAMED_UNITS` units that
    did not pass, with their first diagnostic ``code``/``message``. A deck-list
    report's units are its ``units[]``, each named by its ``id`` (issue #12541)."""
    corners, id_field = report.get("corners"), "corner_id"
    if report.get("mode") == "decks":
        corners, id_field = report.get("units"), "id"
    if not isinstance(corners, list) or not corners:
        return None
    by_status: dict[str, int] = {}
    named: list[dict[str, Any]] = []
    for corner in corners:
        if not isinstance(corner, dict):
            continue
        status = str(corner.get("status"))
        by_status[status] = by_status.get(status, 0) + 1
        if status == "pass" or len(named) >= MAX_NAMED_UNITS:
            continue
        diags = corner.get("diagnostics")
        first = diags[0] if isinstance(diags, list) and diags else {}
        first = first if isinstance(first, dict) else {}
        named.append(
            {
                id_field: corner.get(id_field),
                "status": status,
                "code": first.get("code"),
                "message": str(first.get("message") or "")[:300] or None,
            }
        )
    return {
        "total": sum(by_status.values()),
        "by_status": by_status,
        "first_not_passed": named,
    }


def exit_reason_env(status: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """``{"exit_reason": {...}}`` for ``environment.remote``, or ``{}``.

    A job that ended ``failed`` with a verdict exit (3/4) while its report was
    collected reads as the bare ``job command exited 4`` beside per-corner
    ``[pass]``. Name the reason from the collected report (aggregate ``status``
    and ``coverage``). Empty for any other exit code. Additive."""
    exit_code = status_exit_code(status)
    if exit_code not in (3, 4):
        return {}
    coverage = report.get("coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    report_status = report.get("status")
    if exit_code == 4:
        meaning = "klt sim exited 4 (errored / not_checked / inconclusive)"
    else:
        meaning = "klt sim exited 3 (a corner or measurement failed)"
    # A terminal-voltage check (issue #12146) needs no measurements.
    corners = report.get("corners") or []
    blocks = [corner[CHECK_KEY] for corner in corners if CHECK_KEY in corner]
    exceeded = sum(block.get("status") == "fail" for block in blocks)
    none_declared = coverage.get("measurements_declared") == 0 and not blocks
    if exceeded:
        detail = (
            f"terminal-voltage rating exceeded on {exceeded} corner(s); "
            f"aggregate status {report_status!r}"
        )
    elif coverage.get("nothing_checked") or none_declared:
        detail = "no measurements declared; nothing was checked"
    else:
        detail = f"aggregate status {report_status!r}"
    units = _unit_summary(report)
    reason = {
        "exit_reason": {
            "exit_code": exit_code,
            "report_status": report_status,
            "nothing_checked": coverage.get("nothing_checked"),
            "nothing_checked_reasons": list(
                coverage.get("nothing_checked_reasons") or []
            ),
            "message": (
                f"{meaning}: {detail}; the job state is failed because of this "
                "verdict exit code, not a runner crash and not the whole-job "
                "ceiling (a ceiling kill reports state timeout, exit 124)"
            ),
        }
    }
    if units is not None:
        reason["exit_reason"]["units"] = units
    return reason


def failed_job_exit_reason(
    config: BatchConfig,
    job_id: str,
    status: dict[str, Any],
    run: CommandRunner,
) -> dict[str, Any]:
    """``{"exit_reason": ...}`` for a terminal ``failed`` job with a verdict
    exit (3/4), from one bounded read of ``outputs/report.json``. Any read or
    parse failure yields ``{}`` -- never turns a good status read into an
    error (issue #5019)."""
    from .sim_batch import _aws_argv, job_uri  # it imports this module at load time

    if status_exit_code(status) not in (3, 4):
        return {}
    argv = _aws_argv(
        config, "s3", "cp", f"{job_uri(config, job_id)}/outputs/report.json", "-"
    )
    try:
        result = run(argv, 60.0)
        if result.returncode != 0:
            return {}
        report = json.loads(result.stdout or "")
    except Exception:  # - best-effort enrichment
        return {}
    return exit_reason_env(status, report) if isinstance(report, dict) else {}
