"""Structured batch job errors and failure evidence when status is unreadable."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from typing import TYPE_CHECKING, Any

from . import remote_transport, sim_batch_receipt
from .sim_batch_contract import (
    _BATCH_STDERR_TAIL_BYTES,
    BATCH_REPORT_FILENAME,
    BATCH_STDERR_FILENAME,
    BatchError,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


BATCH_JOB_FAILED_CODE = "batch_job_failed"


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


def _read_poll_status(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    failed_receipt_path: str | None,
) -> dict[str, Any] | None:
    from .sim_batch import _read_status

    status = _read_status(config, job_id, run)
    if status is None and failed_receipt_path is not None:
        return _failure_without_status(config, job_id, run, failed_receipt_path)
    return status


def _failure_without_status(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    receipt_path: str,
) -> dict[str, Any] | None:
    from .sim_batch import read_collected_report

    if sim_batch_receipt.receipt_records_failure(receipt_path, job_id):
        return {"state": "failed"}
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
