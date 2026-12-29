"""Read the deck report and runner identity from a collected batch job.

The job-command marker records whether an older runner received the
implicit thread pin, even when it left no usable deck report.
"""

from __future__ import annotations

import json
import os
from typing import Any

from . import sim_batch, sim_decks
from .sim_decks_thread_pin import FEATURE, MARKER_FILENAME, REMEDIES

_STATUSES = ("forwarded", "unpinned", "refused")


def read_deck_report(local_dir: str) -> dict[str, Any]:
    """Read a collected ``report.json`` and require it to be a deck-list
    report (a corner report in this slot would mean the runner ran
    something else entirely -- refuse rather than misreport)."""
    report = sim_batch.read_collected_report(local_dir)
    if report.get("mode") != sim_decks.DECK_MODE or not isinstance(
        report.get("units"), list
    ):
        raise sim_batch.BatchError(
            f"collected {sim_batch.BATCH_REPORT_FILENAME} is not a deck-list "
            "report -- is the fleet runner's klt new enough to know "
            "deck-list requests?"
        )
    return report


def _read_marker(local_dir: str) -> dict[str, Any] | None:
    """The job step's outcome, or ``None``. The file is untrusted input, so
    only known values are passed on."""
    try:
        with open(os.path.join(local_dir, MARKER_FILENAME), "rb") as handle:
            document = json.loads(handle.read(1024))
        status, reason = document["status"], document["reason"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if status not in _STATUSES:
        return None
    known = (*REMEDIES, "pin_step_failed")
    return {"status": status, "reason": reason if reason in known else None}


def _record_unpinned(identity: dict[str, Any], marker: dict[str, Any]) -> None:
    """Name :data:`FEATURE` as missing wherever the runner-identity fields
    report a predated request feature."""
    report = identity.get("runner_request_features") or {}
    missing = [*(report.get("missing") or ()), FEATURE]
    identity["runner_request_features"] = {
        "required": [*(report.get("required") or ()), FEATURE],
        "missing": missing,
        "status": "unsupported",
    }
    runner = str(identity.get("runner_klt_version") or "<unknown>")
    outcome = (
        "the request was not run"
        if marker["status"] == "refused"
        else "the job-wide pin was not supplied, and a unit without its own "
        "num_threads setting can run on ngspice's default thread team"
    )
    remedy = REMEDIES.get(marker["reason"] or "", "the pin step on the runner failed")
    message = (
        f"the fleet runner (klt {runner}) predates the {FEATURE} and klt could "
        f"not forward it, so {outcome}: {remedy}"
    )
    diagnostic = sim_batch._feature_diagnostic(
        missing, runner, identity.get("client_klt_version"), "runner"
    )
    found = identity.get("request_feature_diagnostic")
    diagnostic["message"] = f"{found['message']}; {message}" if found else message
    identity["request_feature_diagnostic"] = diagnostic
    warning = identity.get("runner_compatibility_warning")
    identity["runner_compatibility_warning"] = (
        f"{warning}; {message}" if warning else message
    )


def read_job_identity(
    local_dir: str,
    request: dict[str, Any],
    *,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """:func:`sim_batch._read_job_identity` of a deck job plus, when the job
    step ran, ``deck_thread_pin``: ``{status, reason}``."""
    identity = sim_batch._read_job_identity(local_dir, request, report=report)
    marker = _read_marker(local_dir)
    if marker is not None:
        identity["deck_thread_pin"] = marker
        if marker["status"] != "forwarded":
            _record_unpinned(identity, marker)
    return identity
