"""Run a caller-supplied PEX measurement command for a single netlist."""

from __future__ import annotations

import io
import json
import math
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any, BinaryIO, TextIO

from . import output_lock
from ._jsonnum import is_number
from .pex_errors import PexError

_MEASUREMENT_STATUSES = ("pass", "fail", "error")

#: Where a measure command's stderr is kept, inside its ``$KLT_PEX_ARTIFACTS_DIR``
#: (issue #10124).
STDERR_LOG_NAME = "stderr.log"


def _measurement_number(raw: Any) -> float | None:
    """Return a finite float or JSON null, rejecting booleans."""
    if raw is None:
        return None
    if not is_number(raw):
        raise ValueError("must be a number or null")
    if not math.isfinite(value := float(raw)):
        raise ValueError("must be a finite number (not NaN or Infinity)")
    return value


def _normalize_measurement_document(
    document: Any, *, side: str, command_label: str
) -> dict[str, Any]:
    """Validate one side's stdout and collect the corners and measurement names.

    The field table in ``docs/cli/pex.md`` documents required fields,
    status defaults and optional measurement messages."""

    def fail(detail: str) -> PexError:
        return PexError(
            f"--measure-command `{command_label}` ({side} side): its stdout "
            f"is not a valid measurement document -- {detail}. See "
            'docs/cli/pex.md\'s "Measuring with a caller-supplied command" '
            "section for the required shape"
        )

    if not isinstance(document, dict):
        raise fail("the document must be a JSON object")
    corners = document.get("corners")
    if not isinstance(corners, list) or not corners:
        raise fail("`corners` must be a non-empty list")

    normalized: list[dict[str, Any]] = []
    seen_corners: set[str] = set()
    measurement_names: list[str] = []
    for corner_index, corner in enumerate(corners):
        corner_id, rows = _normalize_measurement_corner(
            corner, where=f"corners[{corner_index}]", fail=fail
        )
        if corner_id in seen_corners:
            raise fail(
                f"corners[{corner_index}].corner_id {corner_id!r} is declared twice"
            )
        seen_corners.add(corner_id)
        for row in rows:
            if row["name"] not in measurement_names:
                measurement_names.append(row["name"])
        normalized.append({"corner_id": corner_id, "measurements": rows})

    return {
        "corners": normalized,
        "corner_count": len(normalized),
        "measurement_names": measurement_names,
    }


def _normalize_measurement_corner(
    corner: Any, *, where: str, fail: Any
) -> tuple[str, list[dict[str, Any]]]:
    """Validate one corner and return its ID and normalized measurement rows."""
    if not isinstance(corner, dict):
        raise fail(f"{where} must be an object")
    corner_id = corner.get("corner_id")
    if not isinstance(corner_id, str) or not corner_id.strip():
        raise fail(f"{where}.corner_id must be a non-empty string")

    measurements = corner.get("measurements")
    if not isinstance(measurements, list) or not measurements:
        raise fail(f"{where}.measurements must be a non-empty list")

    rows: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for row_index, row in enumerate(measurements):
        normalized_row = _normalize_measurement_row(
            row, where=f"{where}.measurements[{row_index}]", fail=fail
        )
        name = normalized_row["name"]
        if name in seen_names:
            raise fail(
                f"{where}.measurements[{row_index}].name {name!r} is "
                f"declared twice in {corner_id}"
            )
        seen_names.add(name)
        rows.append(normalized_row)
    return corner_id, rows


def _normalize_measurement_row(row: Any, *, where: str, fail: Any) -> dict[str, Any]:
    """Validate one measurement and keep its optional diagnostic message."""
    if not isinstance(row, dict):
        raise fail(f"{where} must be an object")
    name = row.get("name")
    if not isinstance(name, str) or not name.strip():
        raise fail(f"{where}.name must be a non-empty string")

    try:
        value = _measurement_number(row.get("value"))
    except ValueError as exc:
        raise fail(f"{where}.value {exc}") from exc

    status = row.get("status")
    if status is None:
        status = "error" if value is None else "pass"
    elif status not in _MEASUREMENT_STATUSES:
        raise fail(
            f"{where}.status must be one of "
            f"{', '.join(_MEASUREMENT_STATUSES)} (got {status!r})"
        )
    normalized = {"name": name, "value": value, "status": status}
    if "message" in row:
        # Issue #4555: optional free-text reason a harness gives for a
        # value-less measurement; surfaced only via ``delta[].error``.
        message = row["message"]
        if not isinstance(message, str) or not message.strip():
            raise fail(f"{where}.message must be a non-empty string")
        normalized["message"] = message
    return normalized


def run_measure_command(
    command: Sequence[str],
    *,
    side: str,
    netlist_path: str,
    artifacts_dir: str,
    timeout_s: float,
    backend: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Run one netlist and return its normalized measurements and exit status.

    The command's stderr reaches this process's own stderr as it is written,
    one ``[<side>] <line>`` per line, and is kept in full as
    ``<artifacts_dir>/stderr.log``; only a tail of it goes into an error
    message (issue #10124).
    """
    argv = [*command, netlist_path]
    command_label = shlex.join(command)
    os.makedirs(artifacts_dir, exist_ok=True)
    env = dict(os.environ)
    env["KLT_PEX_SIDE"] = side
    env["KLT_PEX_NETLIST"] = netlist_path
    env["KLT_PEX_ARTIFACTS_DIR"] = artifacts_dir
    if backend is not None:
        env["KLT_PEX_BACKEND"] = backend
        env["KLT_SIM_BACKEND"] = backend
    # The parent holds the pex root locked while blocked here; let a nested
    # `klt sim` under that root (its default `.klt/sim` beside a request in
    # $KLT_PEX_ARTIFACTS_DIR) proceed instead of tripping outdir_locked (#3291).
    env[output_lock.INHERIT_ENV] = output_lock.canonical_dir(artifacts_dir)

    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
    except OSError as exc:
        raise PexError(
            f"--measure-command `{command_label}` ({side} side) could not be "
            f"executed: {exc}"
        ) from exc

    stdout: list[bytes] = []
    stderr_lines: list[str] = []
    readers = [
        threading.Thread(target=_read_all, args=(proc.stdout, stdout), daemon=True),
        threading.Thread(
            target=_tee_stderr,
            args=(
                proc.stderr,
                side,
                os.path.join(artifacts_dir, STDERR_LOG_NAME),
                stderr_lines,
            ),
            daemon=True,
        ),
    ]
    for reader in readers:
        reader.start()

    try:
        _wait_for(proc, readers, timeout_s=timeout_s)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait()
        raise PexError(
            f"--measure-command `{command_label}` ({side} side) did not "
            f"finish within {timeout_s:g}s -- raise the cap with "
            "`--measure-timeout-s` if the harness is genuinely this slow"
        ) from exc
    except BaseException:
        proc.kill()
        proc.wait()
        raise

    stderr = "".join(stderr_lines)
    if proc.returncode != 0:
        raise PexError(
            f"--measure-command `{command_label}` ({side} side) exited "
            f"{proc.returncode}{_stderr_tail(stderr)}"
        )

    try:
        document = json.loads(_as_text(b"".join(stdout)))
    except ValueError as exc:
        raise PexError(
            f"--measure-command `{command_label}` ({side} side) exited 0 but "
            f"its stdout is not valid JSON: {exc}"
            f"{_stderr_tail(stderr)}"
        ) from exc

    return (
        _normalize_measurement_document(
            document, side=side, command_label=command_label
        ),
        proc.returncode,
    )


def _wait_for(
    proc: subprocess.Popen[bytes],
    readers: list[threading.Thread],
    *,
    timeout_s: float,
) -> None:
    """Block until ``proc`` has exited and both of its pipes have closed.

    The pipes are drained by ``readers``, so neither stream can stall the
    child behind a full pipe buffer. As with ``subprocess.run``, the cap
    covers the pipes closing as well as the exit: a grandchild that keeps
    one open past ``timeout_s`` is a timeout too.
    """
    deadline = time.monotonic() + timeout_s
    proc.wait(timeout=timeout_s)
    for reader in readers:
        reader.join(timeout=max(0.0, deadline - time.monotonic()))
        if reader.is_alive():
            raise subprocess.TimeoutExpired(proc.args, timeout_s)


def _read_all(stream: BinaryIO, chunks: list[bytes]) -> None:
    """Collect the whole of ``stream`` (a reader thread's target)."""
    try:
        chunks.append(stream.read())
    finally:
        stream.close()


def _tee_stderr(stream: BinaryIO, side: str, log_path: str, lines: list[str]) -> None:
    """Forward the command's stderr as it arrives and keep a copy (a reader
    thread's target).

    Each line goes to :data:`sys.stderr` as ``[<side>] <line>`` and, as
    written, to ``log_path``. A failing sink is dropped rather than allowed
    to stop the draining, since a pipe nobody reads would block the command.
    """
    text = io.TextIOWrapper(stream, encoding="utf-8", errors="replace")
    try:
        log: TextIO | None = open(log_path, "w", encoding="utf-8")
    except OSError as exc:
        log = None
        _append(
            sys.stderr,
            f"[{side}] klt pex: could not save this command's stderr to "
            f"{log_path}: {exc}\n",
        )
    sink: TextIO | None = sys.stderr
    try:
        for line in text:
            lines.append(line)
            log = _append(log, line)
            sink = _append(
                sink,
                f"[{side}] {line}" if line.endswith("\n") else f"[{side}] {line}\n",
            )
    finally:
        text.close()
        if log is not None:
            log.close()


def _append(sink: TextIO | None, chunk: str) -> TextIO | None:
    """Write ``chunk`` straight through to ``sink``; ``None`` once it failed."""
    if sink is None:
        return None
    try:
        sink.write(chunk)
        sink.flush()
    except (OSError, ValueError):
        return None
    return sink


def _as_text(raw: bytes) -> str:
    """Decode the command's stdout as ``text=True`` would have."""
    return io.TextIOWrapper(io.BytesIO(raw)).read()


def _stderr_tail(stderr: str | None, *, lines: int = 10) -> str:
    """Format the last nonblank stderr lines for a command failure."""
    if not stderr:
        return ""
    tail = [line for line in stderr.splitlines() if line.strip()][-lines:]
    if not tail:
        return ""
    return " -- stderr tail:\n" + "\n".join(tail)
