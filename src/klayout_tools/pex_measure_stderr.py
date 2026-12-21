"""Forward a measure command's stderr live and keep a verbatim copy (#10124).

Two copies of the command's stderr leave the reader thread:

- **The log** (:data:`STDERR_LOG_NAME` in the side's artifacts directory) is
  the record: the exact bytes the command wrote, in binary, with no decoding
  and no newline translation, so ``\\r`` progress lines and bytes that are not
  UTF-8 survive.
- **The forwarded copy** on this process's own stderr is a courtesy
  rendering: one ``[<side>] <line>`` per line, split on ``\\n``, ``\\r\\n`` or
  a lone ``\\r``, decoded as UTF-8 with undecodable bytes replaced. Every
  forwarded line therefore starts with ``[``, never with ``{``, so a
  ``--format json`` error envelope that follows them stays the one trailing
  JSON object that starts at column 0.

Forwarding is best effort: once a write to stderr fails, forwarding stops for
the rest of the command and the log carries on. A reader that went away
(``BrokenPipeError``) also gets stderr's descriptor pointed at the null
device, so data still buffered in :data:`sys.stderr` cannot fail the
interpreter's flush at exit and turn a successful run's exit ``0`` into
``120``.
"""

from __future__ import annotations

import io
import os
import re
import sys
from typing import BinaryIO, TextIO

#: The file a measure command's stderr is kept in, inside its
#: ``$KLT_PEX_ARTIFACTS_DIR``. klt reserves this name there and rewrites it on
#: every invocation (issue #10124).
STDERR_LOG_NAME = "klt-measure-stderr.log"

_READ_SIZE = 65536
_LINE_END = re.compile(rb"\r\n|\r|\n")


def tee_stderr(
    stream: io.BufferedIOBase, side: str, log_path: str, chunks: list[bytes]
) -> None:
    """Drain ``stream`` into ``chunks`` and the log, forwarding it as it arrives
    (a reader thread's target).

    A failing sink is dropped rather than allowed to stop the draining, since
    a pipe nobody reads would block the command.
    """
    log = _open_log(log_path, side)
    forward = _Forwarder(side)
    try:
        while chunk := stream.read1(_READ_SIZE):
            chunks.append(chunk)
            log = _write_log(log, chunk)
            forward.feed(chunk)
        forward.finish()
    finally:
        stream.close()
        if log is not None:
            log.close()


def _open_log(log_path: str, side: str) -> BinaryIO | None:
    try:
        return open(log_path, "wb")
    except OSError as exc:
        _Forwarder(side).say(
            f"klt pex: could not save this command's stderr to {log_path}: {exc}"
        )
        return None


def _write_log(log: BinaryIO | None, chunk: bytes) -> BinaryIO | None:
    """Append ``chunk`` verbatim; ``None`` once the log failed."""
    if log is None:
        return None
    try:
        log.write(chunk)
        log.flush()
    except (OSError, ValueError):
        return None
    return log


class _Forwarder:
    """Render the byte stream as ``[<side>] <line>`` lines on :data:`sys.stderr`."""

    def __init__(self, side: str) -> None:
        self._prefix = f"[{side}] "
        self._sink: TextIO | None = sys.stderr
        self._pending: list[bytes] = []
        self._after_cr = False

    def feed(self, chunk: bytes) -> None:
        # A lone ``\r`` ends a line as soon as it arrives, so ``\r`` progress
        # stays live; a ``\n`` that follows it in the next chunk is its pair.
        if self._after_cr and chunk[:1] == b"\n":
            chunk = chunk[1:]
        self._after_cr = chunk.endswith(b"\r")
        start = 0
        for match in _LINE_END.finditer(chunk):
            self._pending.append(chunk[start : match.start()])
            self._emit()
            start = match.end()
        if start < len(chunk):
            self._pending.append(chunk[start:])

    def finish(self) -> None:
        """Forward a final line the command left unterminated."""
        if self._pending:
            self._emit()

    def _emit(self) -> None:
        line = b"".join(self._pending).decode("utf-8", errors="replace")
        self._pending = []
        self.say(line)

    def say(self, line: str) -> None:
        if self._sink is None:
            return
        try:
            self._sink.write(f"{self._prefix}{line}\n")
            self._sink.flush()
        except BrokenPipeError:
            _silence(self._sink)
            self._sink = None
        except (OSError, ValueError):
            self._sink = None


def _silence(stream: TextIO) -> None:
    """Point a stream whose reader has gone at the null device, as the Python
    docs advise for ``SIGPIPE``, so its buffered remainder flushes harmlessly."""
    try:
        fd = stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (OSError, ValueError):
        return
    try:
        os.dup2(devnull, fd)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        os.close(devnull)
