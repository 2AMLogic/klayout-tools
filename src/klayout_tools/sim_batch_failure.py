"""Structured batch job errors and failure evidence when status is unreadable."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import remote_transport, sim_batch_receipt
from .sim_batch_contract import (
    _BATCH_PREFLIGHT_REJECT_EXIT,
    _BATCH_STDERR_TAIL_BYTES,
    BATCH_REPORT_FILENAME,
    BATCH_RUNNER_FEATURE_CODE,
    BATCH_RUNNER_MISMATCH_CODE,
    BATCH_RUNNER_UNKNOWN_CODE,
    BATCH_STDERR_FILENAME,
    BatchError,
    BatchJobInterrupted,
    BatchPollTimeout,
)
from .sim_batch_features import annotate_gap, annotate_unrecovered_failure, gap_note
from .sim_batch_observer import current_job_observer
from .sim_batch_transport import (
    _TRANSIENT_CREDENTIAL_REASONS,
    BATCH_OUTPUTS_MISSING_CODE,
    CREDENTIAL_RETRY_DELAYS,
    BatchCredentialError,
    _classify_credential_reason,
)
from .sim_exit_reason import status_exit_code

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_corner_point import CornerPoint


BATCH_JOB_FAILED_CODE = "batch_job_failed"
BATCH_REPORT_INVALID_CODE = "batch_report_invalid"

#: Failures that say a ``done`` job's outputs cannot be used, so a re-attach
#: or a ``--resume`` harvest may submit another job in their place. Every
#: other collection failure -- a download that was throttled, denied, timed
#: out or could not be spawned -- says nothing about the outputs, which may
#: still be there: those hold the job's units back for a later ``--resume``
#: instead of paying for them twice (#11010).
UNUSABLE_OUTPUT_CODES = frozenset(
    {BATCH_OUTPUTS_MISSING_CODE, BATCH_REPORT_INVALID_CODE}
)
_FAILURE_PROBE_INTERVAL_S = 120.0
#: What ``klt sim`` writes as a corner's ``status`` and a measurement's.
_CORNER_VERDICTS = ("pass", "fail", "error", "inconclusive")
_MEASUREMENT_VERDICTS = (*_CORNER_VERDICTS, "not_reached", "absent")


def read_collected_report(local_dir: str) -> dict[str, Any]:
    """Read the JSON object the job wrote to ``$EDA_OUTPUT_DIR/report.json``."""
    path = os.path.join(local_dir, BATCH_REPORT_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
    except FileNotFoundError as exc:
        raise BatchError(
            f"collected outputs hold no {BATCH_REPORT_FILENAME} ({path})",
            code=BATCH_OUTPUTS_MISSING_CODE,
        ) from exc
    except OSError as exc:
        raise BatchError(f"could not read collected report {path}: {exc}") from exc
    except ValueError as exc:
        raise BatchError(
            f"collected {BATCH_REPORT_FILENAME} is not valid JSON: {exc}",
            code=BATCH_REPORT_INVALID_CODE,
        ) from exc
    if not isinstance(report, dict):
        raise BatchError(
            f"collected {BATCH_REPORT_FILENAME} is not a JSON object",
            code=BATCH_REPORT_INVALID_CODE,
        )
    return report


def _gradable_measurement(entry: Any) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
        return False
    status = entry.get("status")
    if status not in _MEASUREMENT_VERDICTS:
        return False
    return status == "absent" or {"value", "margin"} <= entry.keys()


def _gradable_corner(corner: dict[str, Any]) -> bool:
    """Whether grading can read this row. An unknown verdict would count as
    neither a failure nor an error, so the sweep could pass over it."""
    measurements = corner.get("measurements")
    diagnostics = corner.get("diagnostics")
    return (
        corner.get("status") in _CORNER_VERDICTS
        and isinstance(measurements, list)
        and all(map(_gradable_measurement, measurements))
        and isinstance(diagnostics, list)
        and all(
            isinstance(item, dict) and {"code", "severity"} <= item.keys()
            for item in diagnostics
        )
    )


def check_matched_units(report: dict[str, Any], expected: list[CornerPoint]) -> None:
    """Require exact unit IDs and gradable rows before normal collection fills or
    reorders a report."""
    if classify_collected_report(report)[0] != "report":
        return  # The collector handles worker error envelopes and unusable reports.
    corners = report["corners"]
    actual = {c["corner_id"] for c in corners if isinstance(c.get("corner_id"), str)}
    if len(corners) != len(expected) or actual != {p.corner_id for p in expected}:
        raise BatchError(
            "report does not contain exactly the matched job's units",
            code=BATCH_REPORT_INVALID_CODE,
        )
    unusable = sorted(c["corner_id"] for c in corners if not _gradable_corner(c))
    if unusable:
        raise BatchError(
            "report has missing fields or an unrecognised verdict for unit(s) "
            f"{', '.join(unusable)}",
            code=BATCH_REPORT_INVALID_CODE,
        )


def classify_collected_report(
    report: Any,
) -> tuple[str, dict[str, Any] | None]:
    """Classify one collected ``report.json`` object.

    Returns ``("report", None)`` for an ordinary ``klt sim`` report (a
    non-empty ``corners`` list of objects), ``("error", error)`` for a klt
    error envelope (``{"schema_version", "error": {"command", "message"[,
    "code"]}}`` -- docs/json-contract.md "Error shape"), and
    ``("unusable", None)`` for anything else. Truthiness of ``corners`` is
    deliberately not used to detect success."""
    if not isinstance(report, dict):
        return "unusable", None
    corners = report.get("corners")
    if (
        isinstance(corners, list)
        and corners
        and all(isinstance(item, dict) for item in corners)
    ):
        return "report", None
    error = report.get("error")
    if (
        "corners" not in report
        and isinstance(error, dict)
        and isinstance(error.get("message"), str)
        and error["message"].strip()
    ):
        recovered: dict[str, Any] = {"message": error["message"].strip()}
        if isinstance(error.get("code"), str):
            recovered["code"] = error["code"]
        return "error", recovered
    return "unusable", None


def read_stderr_envelope(local_dir: str) -> tuple[dict[str, Any] | None, str]:
    """Recover the klt error envelope from the collected stderr file.

    ``emit_error`` writes ``json.dump(indent=2)`` plus a newline as the last
    thing on stderr, possibly after warning/progress lines, so the envelope
    is the trailing JSON object that starts at column 0. Only the file's
    last :data:`_BATCH_STDERR_TAIL_BYTES` are read, candidates are tried from
    the last ``{`` line backwards, and each is run through
    :func:`classify_collected_report`. Returns ``(error, "")`` on success or
    ``(None, note)`` -- the note never contains raw stderr text."""
    path = os.path.join(local_dir, BATCH_STDERR_FILENAME)
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _BATCH_STDERR_TAIL_BYTES))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return None, f"collected outputs hold no {BATCH_STDERR_FILENAME}"
    decoder = json.JSONDecoder()
    starts = [0] if text.startswith("{") else []
    starts += [m.start() + 1 for m in re.finditer(r"\n\{", text)]
    for start in reversed(starts):
        try:
            payload, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        kind, error = classify_collected_report(payload)
        if kind == "error":
            return error, ""
    return None, f"{BATCH_STDERR_FILENAME} holds no klt error envelope"


def _fetch_failure_output(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    path: str,
    byte_range: str,
) -> bool:
    """A bounded, best-effort read while the set is still polling."""
    from .sim_batch import _aws_argv

    argv = _aws_argv(
        config,
        "s3api",
        "get-object",
        "--bucket",
        config.bucket,
        "--key",
        f"{config.jobs_prefix}/{job_id}/outputs/{os.path.basename(path)}",
        "--range",
        byte_range,
        path,
    )
    try:
        return run(argv, 5.0).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def poll_source(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    failed_receipt_path: str | None,
    monotonic: Callable[[], float],
) -> tuple[tuple[str, ...], Callable[[], dict[str, Any] | None]]:
    """The readable waiting states and status reader for one polling session."""
    from .sim_batch_unstarted import _poll_waiting_states

    if getattr(config, "reuse_matching", False):
        from .sim_batch_contract import BATCH_WAITING_STATES

        return (*BATCH_WAITING_STATES, "pending"), _bounded_status_reader(
            config, job_id, run, monotonic
        )
    return _poll_waiting_states(), _poll_status_reader(
        config, job_id, run, failed_receipt_path, monotonic
    )


def _bounded_status_reader(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    monotonic: Callable[[], float],
) -> Callable[[], dict[str, Any] | None]:
    """A strict status read whose store calls and credential retries share what
    is left of the poll budget. ``None`` once that runs out, so the polling loop
    reports its own timeout; any other failed read raises."""
    from .sim_batch_find_completed import read_document

    deadline = monotonic() + config.poll_timeout_s

    def read_status() -> dict[str, Any] | None:
        spent = False

        def bounded(argv: list[str], timeout_s: float) -> Any:
            nonlocal spent
            left = deadline - monotonic()
            if left > 0:
                result = run(argv, min(timeout_s, left))
                left = deadline - monotonic()
                # A retry backoff must not sleep past the deadline either.
                retry_overruns = (
                    result.returncode != 0
                    and left <= max(CREDENTIAL_RETRY_DELAYS)
                    and _classify_credential_reason(result.stderr or "")
                    in _TRANSIENT_CREDENTIAL_REASONS
                )
                if left > 0 and not retry_overruns:
                    return result
            spent = True
            raise subprocess.TimeoutExpired(argv, timeout_s)

        try:
            return read_document(config, job_id, "status.json", bounded)
        except BatchError:
            if spent or monotonic() >= deadline:
                return None
            raise

    return read_status


def _poll_status_reader(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    failed_receipt_path: str | None,
    monotonic: Callable[[], float],
) -> Callable[[], dict[str, Any] | None]:
    """Build one job's reader. Only reads of remote failure outputs are throttled."""
    from .sim_batch import _read_status

    def read_status() -> dict[str, Any] | None:
        try:
            return _read_status(config, job_id, run)
        except BatchCredentialError:
            # The existing polling clock owns the wait and interruption budget.
            return None

    if failed_receipt_path is None:
        return read_status

    # Leave time for another probe even when the set abandons pending shards
    # before their worker's poll timeout expires.
    budget = config.poll_timeout_s
    observer = current_job_observer()
    if observer is not None and observer.launch_budget_s is not None:
        budget = min(budget, observer.launch_budget_s)
    if config.unstarted_limit_s is not None:
        budget = min(budget, config.unstarted_limit_s)
    interval = min(_FAILURE_PROBE_INTERVAL_S, budget / 2)
    last_probe: float | None = None

    def read_with_failure_evidence() -> dict[str, Any] | None:
        nonlocal last_probe
        status = read_status()
        if status is not None:
            return status
        if sim_batch_receipt.receipt_records_failure(failed_receipt_path, job_id):
            return {"state": "failed"}
        now = monotonic()
        if last_probe is not None and now - last_probe < interval:
            return None
        last_probe = now
        return _read_failure_outputs(config, job_id, run)

    return read_with_failure_evidence


def _read_failure_outputs(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
) -> dict[str, Any] | None:
    # A structured runner error establishes failure while the status is absent.
    with tempfile.TemporaryDirectory(prefix="klt-batch-failure-") as directory:
        report = os.path.join(directory, BATCH_REPORT_FILENAME)
        if _fetch_failure_output(
            config, job_id, run, report, f"bytes=0-{_BATCH_STDERR_TAIL_BYTES - 1}"
        ):
            with contextlib.suppress(BatchError):
                report_data = read_collected_report(directory)
                _, runner_error = classify_collected_report(report_data)
                if runner_error is not None:
                    return {"state": "failed", "runner_error": runner_error}
        stderr = os.path.join(directory, BATCH_STDERR_FILENAME)
        if _fetch_failure_output(
            config, job_id, run, stderr, f"bytes=-{_BATCH_STDERR_TAIL_BYTES}"
        ):
            runner_error, _ = read_stderr_envelope(directory)
            if runner_error is not None:
                return {"state": "failed", "runner_error": runner_error}
    return None


def _annotate_preflight_rejection(
    corners: list[dict[str, Any]],
    runner_error: dict[str, Any] | None,
    identity: dict[str, Any],
) -> None:
    """When the runner preflight rejected the job before ``klt sim`` ran
    (a version mismatch/unknown ``runner_error``), carry the two ``klt``
    identities on each matching diagnostic so the cause is machine-readable.
    A no-op for any other failure."""
    if runner_error is None or runner_error.get("code") not in (
        BATCH_RUNNER_MISMATCH_CODE,
        BATCH_RUNNER_UNKNOWN_CODE,
        BATCH_RUNNER_FEATURE_CODE,
    ):
        return
    for corner in corners:
        for diagnostic in corner.get("diagnostics") or []:
            if diagnostic.get("runner_code") == runner_error["code"]:
                annotate_gap(diagnostic, identity, versions=True)


def _annotate_unrecovered_preflight_reject(
    corners: list[dict[str, Any]],
    status: dict[str, Any],
    identity: dict[str, Any],
) -> None:
    """Issue #4161: a job that exited :data:`_BATCH_PREFLIGHT_REJECT_EXIT` but whose
    klt error envelope could not be recovered (no ``report.json``, no ``stderr.log``)
    would otherwise read as the bare ``job command exited 87``. Say what the exit means
    and, when the post-run runner identity shows a major.minor mismatch, classify the
    failure as a version mismatch (``runner_code`` :data:`BATCH_RUNNER_MISMATCH_CODE`
    plus both klt identities). Any other non-zero exit code gets the generic
    :func:`.sim_batch_features.annotate_unrecovered_failure` wording (issue #4217)."""
    exit_code = status_exit_code(status)
    if exit_code is None or exit_code == 0:
        return
    if exit_code != _BATCH_PREFLIGHT_REJECT_EXIT:
        annotate_unrecovered_failure(corners, exit_code)
        return
    note = (
        f"exit {_BATCH_PREFLIGHT_REJECT_EXIT} is the runner preflight reject "
        "(the fleet runner's klt version/feature gate refused the request "
        "before klt sim ran); the runner's error envelope was not recovered"
    )
    mismatch = identity.get("runner_compatibility") == "mismatch"
    if mismatch:
        note += (
            f"; the runner ran klt {identity.get('runner_klt_version')} but the "
            f"client is {identity.get('client_klt_version')} -- update the "
            "runner image, use a compatible client, or set "
            'request.batch.runner_version_check to "warn" to submit anyway'
        )
    note += gap_note(identity)
    for corner in corners:
        for diagnostic in corner.get("diagnostics") or []:
            if diagnostic.get("code") != "batch_job_failed":
                continue
            diagnostic["message"] = f"{diagnostic['message']} [{note}]"
            annotate_gap(diagnostic, identity, versions=mismatch)
            if mismatch:
                diagnostic["runner_code"] = BATCH_RUNNER_MISMATCH_CODE


def _poll_timeout_corners(
    corner_points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    exc: BatchPollTimeout,
) -> list[dict[str, Any]]:
    """Every unit of a job whose wall-clock poll budget elapsed, reported
    through the shared unrun-corner shape (``batch_poll_timeout``, or
    ``batch_job_interrupted`` for :class:`BatchJobInterrupted`). The job
    may well still be running on the fleet -- which is exactly why this is
    not a ``SimError``: the sweep reports what it knows instead of claiming
    the run failed."""
    from .sim_remote import _unrun_corner_report

    return [
        _unrun_corner_report(
            point,
            measurements_spec,
            "batch_job_interrupted"
            if isinstance(exc, BatchJobInterrupted)
            else "batch_poll_timeout",
            message=str(exc),
        )
        for point in corner_points
    ]
