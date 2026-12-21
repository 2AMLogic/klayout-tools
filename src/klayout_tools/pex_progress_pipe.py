"""Best-effort delivery of measure-command progress to a file descriptor."""

from __future__ import annotations

import queue
import select
import subprocess
import sys
import threading
import weakref
from typing import TextIO

_BROKEN_PIPE = 32
_GRACE = 0.25
_MAX_BATCHES = 16
_interrupted: weakref.WeakValueDictionary[int, TextIO] = weakref.WeakValueDictionary()


def _relay(encoding: str, errors: str) -> None:
    # A kill during a large blocking write could tear a UTF-8 character.
    # Bound each write to PIPE_BUF, even for a 10-byte backslash escape.
    characters = getattr(select, "PIPE_BUF", 512) // 10
    try:
        with (
            open(0, encoding="utf-8", newline="\n", closefd=False) as source,
            open(1, "w", encoding=encoding, errors=errors, closefd=False) as sink,
        ):
            while text := source.readline(characters):
                sink.write(text)
                sink.flush()
    except BrokenPipeError:
        raise SystemExit(_BROKEN_PIPE) from None


def finish_progress_line(stream: TextIO) -> None:
    """Start the CLI diagnostic on a fresh line if a relay was interrupted."""
    if _interrupted.pop(id(stream), None) is not None:
        stream.write("\n")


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
                sink.encoding or "utf-8",
                sink.errors or "strict",
            ],
            stdin=subprocess.PIPE,
            stdout=sink,
            stderr=subprocess.DEVNULL,
        )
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
        return self._relay.returncode == _BROKEN_PIPE


if __name__ == "__main__":
    _relay(*sys.argv[1:])
