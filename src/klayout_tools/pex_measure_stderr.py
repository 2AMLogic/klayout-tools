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

Forwarding is best effort. A full progress queue drops lines while the log
carries on. After a broken pipe, stderr's descriptor points at the null
device so the interpreter can flush any buffered data and exit cleanly.
"""

from __future__ import annotations

import io
import os
import re
import stat
import sys
import threading
from typing import BinaryIO, TextIO

from .pex_progress_pipe import ProgressPipe

#: The file a measure command's stderr is kept in, inside its
#: ``$KLT_PEX_ARTIFACTS_DIR``. klt reserves this name there and rewrites it on
#: every invocation (issue #10124).
STDERR_LOG_NAME = "klt-measure-stderr.log"

_READ_SIZE = 65536
_LINE_END = re.compile(rb"\r\n|\r|\n")


def tee_stderr(
    stream: io.BufferedIOBase,
    forward: StderrForwarder,
    log_path: str,
    chunks: list[bytes],
) -> None:
    """Drain ``stream`` into ``chunks`` and the log, forwarding it as it arrives
    (a reader thread's target).

    A failing sink is dropped rather than allowed to stop the draining, since
    a pipe nobody reads would block the command.
    """
    log = _open_log(log_path, forward)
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


def _open_log(log_path: str, forward: StderrForwarder) -> BinaryIO | None:
    try:
        return open(log_path, "wb")
    except OSError as exc:
        forward.say(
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


class StderrForwarder:
    """Render the byte stream as ``[<side>] <line>`` lines on :data:`sys.stderr`."""

    def __init__(self, side: str) -> None:
        self._prefix = f"[{side}] "
        sink = sys.stderr
        self._sink: TextIO | None = sink
        self._stopped = threading.Event()
        self._write_lock = threading.Lock()
        self._pending: list[bytes] = []
        self._after_cr = False
        self._pipe: ProgressPipe | None = None
        self._use_relay = False
        try:
            if isinstance(sink, io.StringIO) or isinstance(
                getattr(sink, "buffer", None), io.BytesIO
            ):
                return
            if stat.S_ISREG(os.fstat(sink.fileno()).st_mode):
                # A file has no downstream reader to wait for. Write through
                # the text sink itself, including compression or other wrappers.
                return
            if _plain_text_stream(sink):
                self._use_relay = True
            else:
                # A custom sink might transform writes or block indefinitely.
                # Its descriptor alone does not give us a cancellable write.
                self._sink = None
        except Exception:
            # Inspecting a caller-supplied stream can itself fail.
            self._sink = None

    def stop(self) -> None:
        """Close progress input and reap the relay before emitting diagnostics."""
        self._stopped.set()
        with self._write_lock:
            if self._pipe is not None:
                if self._pipe.close() and self._sink is not None:
                    _silence(self._sink)
                self._pipe = None
            self._sink = None

    def feed(self, chunk: bytes) -> None:
        if self._stopped.is_set():
            self._pending.clear()
            return
        # A lone ``\r`` ends a line as soon as it arrives, so ``\r`` progress
        # stays live; a ``\n`` that follows it in the next chunk is its pair.
        if self._after_cr and chunk[:1] == b"\n":
            chunk = chunk[1:]
        self._after_cr = chunk.endswith(b"\r")
        lines = []
        start = 0
        for match in _LINE_END.finditer(chunk):
            self._pending.append(chunk[start : match.start()])
            lines.append(self._render_line())
            start = match.end()
        if start < len(chunk):
            self._pending.append(chunk[start:])
        if lines:
            self._write("".join(lines))

    def finish(self) -> None:
        """Forward a final line the command left unterminated."""
        if self._pending:
            self._write(self._render_line())

    def _render_line(self) -> str:
        line = b"".join(self._pending).decode("utf-8", errors="replace")
        self._pending = []
        return f"{self._prefix}{line}\n"

    def say(self, line: str) -> None:
        self._write(f"{self._prefix}{line}\n")

    def _write(self, rendered: str) -> None:
        with self._write_lock:
            if self._stopped.is_set() or self._sink is None:
                return
            try:
                if self._use_relay:
                    if self._pipe is None:
                        self._pipe = ProgressPipe(self._sink)
                    self._pipe.offer(rendered)
                else:
                    self._sink.write(rendered)
                    self._sink.flush()
            except BrokenPipeError:
                if self._use_relay:
                    _silence(self._sink)
                self._sink = None
            except Exception:
                # Progress is optional, and a custom sink can raise its own
                # exceptions. Keep draining and writing the verbatim log.
                self._sink = None


def _plain_text_stream(stream: TextIO) -> bool:
    """Only standard text-over-file streams can be written through their fd."""
    if type(stream) is not io.TextIOWrapper:
        return False
    buffer = stream.buffer
    if type(buffer) in (io.BufferedWriter, io.BufferedRandom):
        buffer = buffer.raw
    return type(buffer) is io.FileIO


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
