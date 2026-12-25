"""Best-effort delivery of measure-command progress to a file descriptor."""

from __future__ import annotations

import codecs
import errno
import os
import queue
import select
import subprocess
import sys
import threading
import weakref
from typing import IO, TextIO

_BROKEN_PIPE = 32
_GRACE = 0.25
_STARTUP = 10.0
_RUNNING = b"r"
_MAX_BATCHES = 16
_ENDIAN = "le" if sys.byteorder == "little" else "be"
_interrupted: weakref.WeakValueDictionary[int, TextIO] = weakref.WeakValueDictionary()


def _relay(encoding: str, errors: str) -> None:
    # A kill during a large blocking write could tear a UTF-8 character.
    # Bound each write to PIPE_BUF, even for a 10-byte backslash escape.
    characters = getattr(select, "PIPE_BUF", 512) // 16
    try:
        with (
            open(0, encoding="utf-8", newline="\n", closefd=False) as source,
            open(1, "wb", closefd=False) as sink,
        ):
            while text := source.readline(characters):
                # End each write in the codec's initial state, even if the
                # relay is killed before the next chunk of a long line.
                sink.write(text.replace("\n", os.linesep).encode(encoding, errors))
                sink.flush()
    except BrokenPipeError:
        raise SystemExit(_BROKEN_PIPE) from None


def _relay_encoding(sink: TextIO) -> str:
    encoding = codecs.lookup(sink.encoding or "utf-8").name
    if encoding == "utf-8-sig":
        # Let the original text encoder emit its preamble once. Subsequent
        # relays and the final diagnostics then continue the same byte stream.
        # A full pipe (or a descriptor without readiness support) cannot
        # safely accept even this small write: drop progress in that case.
        if not select.select([], [sink.fileno()], [], 0)[1]:
            raise BlockingIOError("stderr cannot accept an encoding preamble")
        sink.write("")
        sink.flush()
        return "utf-8"
    if encoding in ("utf-16", "utf-32"):
        # TextIOWrapper on a nonseekable descriptor uses native byte order
        # without a preamble for these two encodings.
        return f"{encoding}-{_ENDIAN}"
    return encoding


def finish_progress_line(stream: TextIO) -> None:
    """Start the CLI diagnostic on a fresh line if a relay was interrupted.

    Best effort like the forwarding: a reader that has gone away takes the
    separator with it (``EPIPE``) rather than raising ahead of the diagnostic
    it was to introduce, which alone decides what an undeliverable stderr
    means for the exit code (``cli.output.emit_error``, issue #10317)."""
    if _interrupted.pop(id(stream), None) is not None:
        try:
            stream.write("\n")
        except OSError as exc:
            if exc.errno != errno.EPIPE:
                raise


class ProgressPipe:
    """Queue complete lines without waiting for the CLI's stderr consumer."""

    def __init__(self, sink: TextIO) -> None:
        self._sink = sink
        self._batches: queue.Queue[str | None] = queue.Queue()
        # A process can be reaped even while blocked in a downstream write.
        # Changing O_NONBLOCK on a dup of stderr would affect its other users.
        self._relay = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                __file__,
                _relay_encoding(sink),
                sink.errors or "strict",
            ],
            stdin=subprocess.PIPE,
            stdout=sink,
            stderr=subprocess.PIPE,
        )
        report = self._relay.stderr
        assert report is not None
        self._report: IO[bytes] = report
        self._sender = threading.Thread(target=self._send, daemon=True)
        try:
            self._sender.start()
        except RuntimeError:
            self._relay.kill()
            self._relay.communicate()
            raise

    def offer(self, lines: str) -> None:
        # Only the reader enqueues batches. Limit its backlog independently
        # of the end sentinel, which must always fit.
        if self._batches.qsize() < _MAX_BATCHES:
            if _interrupted.pop(id(self._sink), None) is not None:
                lines = "\n" + lines
            self._batches.put_nowait(lines)

    def _send(self) -> None:
        stream = self._relay.stdin
        assert stream is not None
        try:
            with stream:
                while (batch := self._batches.get()) is not None:
                    stream.write(batch.encode("utf-8"))
                    stream.flush()
        except (OSError, ValueError):
            pass

    def close(self) -> bool:
        """Reap the relay, abandoning queued progress if the reader stalled.

        Return true if the downstream reader closed its pipe.
        """
        self._batches.put_nowait(None)
        try:
            self._await_start()
            self._relay.wait(timeout=_GRACE)
        except subprocess.TimeoutExpired:
            pass
        finally:
            if self._relay.poll() is None:
                self._relay.kill()
                self._relay.wait()
            if self._relay.returncode not in (0, _BROKEN_PIPE):
                # A failed or interrupted relay might have emitted part of
                # a long line. Deliver its separator with the next output.
                _interrupted[id(self._sink)] = self._sink
            # The relay was the sole reader of its stdin. Even a sender
            # blocked in write() is released as soon as that process exits.
            self._sender.join()
            self._report.close()
        return self._relay.returncode == _BROKEN_PIPE

    def _await_start(self) -> None:
        """Wait until the relay is running, so that its startup on a loaded
        machine is not paid out of its grace period.

        The relay reports that it is running with :data:`_RUNNING` on its
        stderr; an end of file means it has exited already. Either ends the
        wait, which :data:`_STARTUP` bounds for a relay that never starts.
        """
        try:
            if select.select([self._report], [], [], _STARTUP)[0]:
                os.read(self._report.fileno(), 1)
        except OSError:
            # A pipe on Windows has no readiness to wait for.
            pass


if __name__ == "__main__":
    os.write(2, _RUNNING)
    _relay(*sys.argv[1:])
