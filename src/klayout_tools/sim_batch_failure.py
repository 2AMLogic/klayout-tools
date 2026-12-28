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
    _BATCH_STDERR_TAIL_BYTES,
    BATCH_REPORT_FILENAME,
    BATCH_STDERR_FILENAME,
    BatchError,
)
from .sim_batch_observer import current_job_observer
from .sim_batch_transport import BATCH_OUTPUTS_MISSING_CODE, BatchCredentialError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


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
