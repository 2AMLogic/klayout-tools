"""Forward a measure command's stderr live and keep a verbatim copy (#10124).

Two copies of the command's stderr leave the reader thread:

- **The log** (:data:`STDERR_LOG_NAME` in the side's artifacts directory) is
  the record: the exact bytes the command wrote, in binary, with no decoding
  and no newline translation, so ``\\r`` progress lines and bytes that are not
  UTF-8 survive. Of it only the last :data:`TAIL_BYTES` are also held in
  memory, so a command that never stops writing cannot grow klt's memory
  before its timeout (#10150); an error message's tail is read back from the
  log.
- **The forwarded copy** on this process's own stderr is a courtesy
  rendering: one ``[<side>] <line>`` per line, split on ``\\n``, ``\\r\\n`` or
  a lone ``\\r``, decoded as UTF-8 with undecodable bytes replaced. Overlong
  lines are forwarded in bounded, separately prefixed pieces. Every
  forwarded line therefore starts with ``[``, never with ``{``, so a
  ``--format json`` error envelope that follows them stays the one trailing
  JSON object that starts at column 0.

Forwarding is best effort. A full progress queue drops lines while the log
carries on. After a broken pipe, stderr's descriptor points at the null
device so the interpreter can flush any buffered data and exit cleanly.
"""

from __future__ import annotations

import codecs
import io
import os
import re
import stat
import sys
import threading
from collections import deque
from typing import BinaryIO, TextIO

from .pex_progress_pipe import ProgressPipe

#: The file a measure command's stderr is kept in, inside its
#: ``$KLT_PEX_ARTIFACTS_DIR``. klt reserves this name there and rewrites it on
#: every invocation (issue #10124).
STDERR_LOG_NAME = "klt-measure-stderr.log"

#: How much of the stderr is held in memory while the command runs (#10150).
TAIL_BYTES = 64 * 1024

_READ_SIZE = 65536
_LINE_END = re.compile(rb"\r\n|\r|\n")
# UTF-8 encodings of the separators recognized by str.splitlines().
_SPLITLINES_ENDS = tuple(
    char.encode() for char in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"
)


def tee_stderr(
    stream: io.BufferedIOBase,
    forward: StderrForwarder,
    record: StderrRecord,
) -> None:
    """Drain ``stream`` into ``record`` and its log, forwarding it as it
    arrives (a reader thread's target).

    A failing sink is dropped rather than allowed to stop the draining, since
    a pipe nobody reads would block the command.
    """
    record.open(forward)
    try:
        while chunk := stream.read1(_READ_SIZE):
            record.write(chunk)
            forward.feed(chunk)
        forward.finish()
    finally:
        stream.close()
        record.close()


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


def _nonblank_lines(data: bytes, *, cut: bool, preceding: bytes = b"") -> list[str]:
    """``data`` decoded and split into its nonblank lines; the first is dropped
    when ``cut``, since the data then starts within a line. Preceding bytes
    let the decoder recognize a separator split across the retained boundary.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    decoder.decode(preceding)
    lines = decoder.decode(data, final=True).splitlines()
    if cut:
        lines = lines[1:]
    return [line for line in lines if line.strip()]


class StderrRecord:
    """A command's stderr: whole in the log, and in memory only its end.

    The reader thread hands every chunk to :meth:`write`. The log takes them
    all; of the copy held in memory only the last ``limit`` bytes stay, so a
    command that writes without end costs klt a bounded amount before its
    timeout (issue #10150). The tail an error message needs is read back from
    the log, which has the last lines whole however long they are; what was
    held stands in only when the log could not be written in full.
    """

    def __init__(self, log_path: str, *, limit: int = TAIL_BYTES) -> None:
        self.log_path = log_path
        self._limit = limit
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self._discarded_end = b""
        self._log: BinaryIO | None = None
        self._log_failed = False

    def open(self, forward: StderrForwarder) -> None:
        """Start the log, reporting one that cannot be written on ``forward``."""
        self._log = _open_log(self.log_path, forward)
        self._log_failed = self._log is None

    def write(self, chunk: bytes) -> None:
        self._retain(chunk)
        if self._log is None:
            return
        self._log = _write_log(self._log, chunk)
        if self._log is None:
            self._log_failed = True

    def close(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    @property
    def retained(self) -> bytes:
        """What is held in memory: the last bytes written, at most ``limit``."""
        return b"".join(self._chunks)

    def last_lines(self, count: int) -> list[str]:
        """The last ``count`` nonblank lines, split as ``str.splitlines`` does."""
        lines = None if self._log_failed else self._log_lines(count)
        if lines is None:
            cut = bool(self._discarded_end) and not self._discarded_end.endswith(
                _SPLITLINES_ENDS
            )
            lines = _nonblank_lines(
                self.retained, cut=cut, preceding=self._discarded_end
            )
        return lines[-count:]

    def _retain(self, chunk: bytes) -> None:
        self._chunks.append(chunk)
        self._size += len(chunk)
        while (excess := self._size - self._limit) > 0:
            oldest = self._chunks.popleft()
            removed = min(len(oldest), excess)
            # Remember up to three bytes immediately before the retained tail.
            # A UTF-8 line separator may itself straddle two evicted chunks.
            self._discarded_end = (
                self._discarded_end + oldest[max(0, removed - 3) : removed]
            )[-3:]
            if removed < len(oldest):
                self._chunks.appendleft(oldest[removed:])
            self._size -= removed

    def _log_lines(self, count: int) -> list[str] | None:
        """The log's nonblank lines; ``None`` when it cannot be read.

        A window from the end of the file widens until it holds ``count``
        complete lines, so a tail costs in proportion to its own length and
        never to the log's.
        """
        try:
            with open(self.log_path, "rb") as log:
                size = log.seek(0, io.SEEK_END)
                window = max(self._limit, 1)
                while True:
                    start = max(0, size - window)
                    log.seek(start)
                    lines = _nonblank_lines(log.read(size - start), cut=start > 0)
                    if start == 0 or len(lines) >= count:
                        return lines
                    window *= 2
        except OSError:
            return None


class StderrForwarder:
    """Render the byte stream as ``[<side>] <line>`` lines on :data:`sys.stderr`."""

    def __init__(self, side: str) -> None:
        self._prefix = f"[{side}] "
        sink = sys.stderr
        self._sink: TextIO | None = sink
        self._stopped = threading.Event()
        self._write_lock = threading.Lock()
        self._pending = bytearray()
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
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
        lines: list[str] = []
        start = 0
        for match in _LINE_END.finditer(chunk):
            self._append(chunk[start : match.start()], lines)
            lines.append(self._render_line())
            start = match.end()
        if start < len(chunk):
            self._append(chunk[start:], lines)
        if lines:
            self._write("".join(lines))

    def finish(self) -> None:
        """Forward a final line the command left unterminated."""
        if self._pending:
            self._write(self._render_line())

    def _append(self, part: bytes, lines: list[str]) -> None:
        self._pending.extend(part)
        # Move long, unfinished lines into the batch before they can fill
        # memory. Keep an exactly full buffer until the next byte, so a
        # terminator at the bound does not cause an extra empty line. The
        # incremental decoder carries any incomplete UTF-8 sequence across
        # these artificial line breaks.
        while len(self._pending) > TAIL_BYTES:
            piece = self._decoder.decode(self._pending[:TAIL_BYTES])
            lines.append(f"{self._prefix}{piece}\n")
            del self._pending[:TAIL_BYTES]

    def _render_line(self) -> str:
        line = self._decoder.decode(self._pending, final=True)
        self._pending.clear()
        self._decoder.reset()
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
