"""Read collected engine logs for bounded previews and fatal diagnostics."""

from __future__ import annotations

import mmap
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import sim_cause
from .sim_batch_contract import BATCH_ARTIFACTS_DIRNAME
from .sim_batch_hints import (
    _BATCH_ENGINE_LOG_HEAD_BYTES,
    _BATCH_ENGINE_LOG_NAMES,
    _find_engine_logs,
    attribute_modelname,
    engine_log_unavailable_note,
    hint_existing_fatal,
    with_runner_hints,
)
from .sim_diagnostic_patterns import _BIN_RANGE_SUPERSEDERS, _DIAGNOSTIC_PATTERNS

if TYPE_CHECKING:
    from .sim_corner_point import CornerPoint


def _late_evidence(log: mmap.mmap, limit: int) -> str:
    """Keep the first occurrence of each diagnostic marker beyond the preview.

    Use the shared patterns on a read-only mapping. A waveform table or a
    single very long line therefore never becomes a Python string in memory.
    """
    fatal_codes = sim_cause._NGSPICE_FATAL_CODES | _BIN_RANGE_SUPERSEDERS
    patterns = [
        pattern for code, pattern in _DIAGNOSTIC_PATTERNS if code in fatal_codes
    ]
    patterns.extend(
        (
            sim_cause._NETLIST_LINE_ERROR_RE,
            sim_cause._FATAL_ABORT_ALTERNATIVES_RE,
            sim_cause._ANALYSIS_STARTED_RE,
            sim_cause._RUN_FINISHED_RE,
        )
    )
    excerpts: dict[int, bytes] = {}
    for pattern in patterns:
        binary = re.compile(
            pattern.pattern.encode("ascii"), pattern.flags & ~re.UNICODE
        )
        match = binary.search(log)
        if match is None or match.end() <= limit:
            continue
        # Retain the marker's own line and its immediate cause line. Bound
        # both sides even if a corrupt or raw waveform row has no newline.
        end = match.end()
        earliest = max(0, end - 512)
        start = max(earliest, log.rfind(b"\n", earliest, end) + 1)
        excerpts[start] = b"\n".join(log[start : end + 512].splitlines()[:2])
    return "\n".join(
        excerpts[pos].decode("utf-8", "replace") for pos in sorted(excerpts)
    )


def read_collected_log(path: str, limit: int) -> tuple[str, str]:
    """Return the original bounded preview and text for the fatal classifier."""
    head = ""
    try:
        with open(path, "rb") as handle:
            head = handle.read(limit).decode("utf-8", "replace")
            if os.fstat(handle.fileno()).st_size <= limit:
                return head, head
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as log:
                return head, head + "\n" + _late_evidence(log, limit)
    except (OSError, ValueError):
        return head, head


#: Lines/chars kept in the failure tail of an engine log.
_BATCH_ENGINE_LOG_TAIL_LINES = 12
_BATCH_ENGINE_LOG_TAIL_CHARS = 1500


def _fatal_log_diagnostic(
    log_text: str, worker_environment: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Classify an ngspice deck abort and record whether analysis started.
    For a modelname abort, report the PDK stamp captured by the job's worker.
    Return None if the log contains no classified fatal diagnostic."""
    from .sim import (
        _NGSPICE_FATAL_CODES,
        _mark_analysis_not_started,
        classify_diagnostics,
    )

    for diagnostic in classify_diagnostics(log_text):
        if diagnostic.get("code") in _NGSPICE_FATAL_CODES:
            _mark_analysis_not_started([diagnostic], log_text)
            return with_runner_hints(
                attribute_modelname(diagnostic, log_text, worker_environment)
            )
    return None


def _job_logs(collected: str, reused: Mapping[Path, Path]) -> dict[str, str]:
    """Map the job's log locations in the collected tree to readable copies.

    Match and order by the original location even for logs kept in place.
    """
    logs = {
        os.path.join(collected, BATCH_ARTIFACTS_DIRNAME, rel): str(path)
        for rel, path in reused.items()
        if rel.name in _BATCH_ENGINE_LOG_NAMES
    }
    logs.update((p, p) for p in _find_engine_logs(collected))
    return logs


def _corner_log(
    corner: dict[str, Any], collected: str, reused: Mapping[Path, Path]
) -> str | None:
    """The readable copy of the log ``corner`` reports: the collected file, or
    the local one that was verified in place and so not collected."""
    marker = f"/{BATCH_ARTIFACTS_DIRNAME}/"
    remote = (corner.get("artifacts") or {}).get("log")
    if not isinstance(remote, str) or marker not in remote:
        return None
    name = remote[remote.index(marker) + len(marker) :]
    candidate = os.path.join(collected, BATCH_ARTIFACTS_DIRNAME, name)
    if os.path.isfile(candidate):
        return candidate
    local = reused.get(Path(name))
    return None if local is None else str(local)


def _surface_log_fatal(
    corners: list[dict[str, Any]],
    collected: str,
    worker_environment: dict[str, Any] | None = None,
    reused: Mapping[Path, Path] | None = None,
) -> None:
    """Add the ngspice deck-abort diagnostic (``missing_include``,
    ``netlist``, ``model_bin_range``, ``ngspice_fatal``) to every errored
    corner whose retrieved engine log shows ngspice failing while reading the
    deck but whose report (written by the runner's own, possibly older,
    ``klt``) carries no such code -- otherwise the caller sees only
    ``measurement ... produced no value``. Corners are matched to logs through
    ``artifacts.log`` (``<$EDA_OUTPUT_DIR>/artifacts/<rel>``); with exactly one
    log in the tree it applies to every such corner. A no-op when no log was
    collected. ``worker_environment`` (issue #5593) feeds the modelname
    attribution of :func:`_fatal_log_diagnostic`. ``reused`` maps the job's
    files that were verified in place and so left out of ``collected`` (issue
    #12551) to their local copies: they are the job's logs like any other, both
    for the match and for the count that decides whether there is exactly one."""
    kept = reused or {}
    logs = _job_logs(collected, kept)
    if not logs:
        return
    for corner in corners:
        if corner.get("status") != "error":
            continue
        diagnostics = corner.setdefault("diagnostics", [])
        if hint_existing_fatal(diagnostics):
            continue
        log_path = _corner_log(corner, collected, kept)
        if log_path is None and len(logs) == 1:
            log_path = next(iter(logs.values()))
        if log_path is None:
            continue
        _, evidence = read_collected_log(log_path, _BATCH_ENGINE_LOG_HEAD_BYTES)
        found = _fatal_log_diagnostic(evidence, worker_environment)
        if found is not None:
            diagnostics.append(found)


def timeout_log_dirs(
    collected: str, points: list[CornerPoint], recovered: dict[int, Any]
) -> set[str]:
    """Use only logs from expected unfinished units in the timeout diagnostic."""
    return {
        os.path.join(collected, BATCH_ARTIFACTS_DIRNAME, point.slug)
        for i, point in enumerate(points)
        if i not in recovered
    }


def _engine_log_note(
    collected: str,
    worker_environment: dict[str, Any] | None = None,
    unit_dirs: set[str] | None = None,
    reused: Mapping[Path, Path] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Return a readable engine-log tail and its worker-attributed fatal cause.
    A job without a collected log gets an explanation and no diagnostic."""
    found = _job_logs(collected, reused or {})
    logs = [
        path
        for name, path in sorted(found.items())
        if unit_dirs is None
        or (os.path.dirname(name) in unit_dirs and not os.path.islink(path))
    ]
    if not logs:
        return engine_log_unavailable_note(len(found)), None
    text, evidence = read_collected_log(logs[0], _BATCH_ENGINE_LOG_HEAD_BYTES)
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = "\n".join(lines[-_BATCH_ENGINE_LOG_TAIL_LINES:])
    tail = tail[-_BATCH_ENGINE_LOG_TAIL_CHARS:]
    diagnostic = _fatal_log_diagnostic(evidence, worker_environment)
    return f"{os.path.basename(logs[0])} tail: {tail}", diagnostic
