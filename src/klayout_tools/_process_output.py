"""Discard process output around third-party code (a deck module import), and
own the lock every stdout/stderr redirect in the package takes."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import TextIO

# File descriptors are process-wide. Concurrent readers must restore them in
# order, including when one reader raises or a read is nested.
_redirect_lock = threading.RLock()
#: Hold while writing klt's own report or error envelope, so a
#: :func:`discard_process_output` on another thread cannot swallow it.
process_streams_lock = _redirect_lock

if hasattr(os, "register_at_fork"):
    # A fork copies the redirected fds and the held lock, but not the thread
    # that would restore them: fork only while no other thread redirects (the
    # lock is reentrant, so a redirecting thread may still fork). ``logging``
    # is imported above so that its own fork lock is taken after this one.
    os.register_at_fork(
        before=_redirect_lock.acquire,
        after_in_parent=_redirect_lock.release,
        after_in_child=_redirect_lock.release,
    )

_null_stream: TextIO | None = None


def flush_streams(*streams: TextIO | None) -> None:
    for stream in streams:
        if stream is not None:
            # A closed stream, or a reader that has gone, holds nothing to keep.
            with suppress(OSError, ValueError):
                stream.flush()


def flush_native() -> None:
    """Drain C stdio buffers (``puts``/``printf`` from native code), which no
    Python stream flush reaches."""
    # No handle on the process's own C library where ``CDLL(None)`` fails.
    with suppress(OSError, AttributeError, TypeError):
        ctypes.CDLL(None).fflush(None)


def _loggers() -> list[logging.Logger]:
    known = list(logging.root.manager.loggerDict.values())
    return [logging.root, *(x for x in known if isinstance(x, logging.Logger))]


@contextmanager
def preserved_logging(sink: TextIO) -> Iterator[None]:
    """Undo what the body did to ``logging``, so the caller's records keep
    going where they went. ``logging.warning()`` with no root handler installs
    one bound to ``sys.stderr``, which is ``sink`` while output is redirected."""
    disabled_below = logging.root.manager.disable
    saved = [(x, x.handlers[:], x.level, x.propagate, x.disabled) for x in _loggers()]
    try:
        yield
    finally:
        for logger, handlers, level, propagate, disabled in saved:
            logger.handlers[:] = handlers
            logger.propagate, logger.disabled = propagate, disabled
            logger.setLevel(level)
        for logger in _loggers():  # including those the body created
            for handler in logger.handlers[:]:
                if getattr(handler, "stream", None) is sink:
                    logger.removeHandler(handler)
        logging.disable(disabled_below)


def _discarding_stream() -> TextIO:
    """One null-device stream, left open for the life of the process: a logging
    handler bound to it while output was discarded must not find it closed."""
    global _null_stream
    if _null_stream is None or _null_stream.closed:
        _null_stream = open(os.devnull, "w", encoding="utf-8")
    return _null_stream


@contextmanager
def discard_process_output() -> Iterator[None]:
    """Discard stdout and stderr for the duration: ``sys.stdout``/``sys.stderr``
    and fds 1 and 2, which a child process and native code write to directly.
    ``logging`` configuration made in the body is undone on exit.

    All four are process-wide, so this holds the redirect lock: overlapping
    uses on other threads wait, and each restores the streams it found. The
    lock is held across the caller's body, so another thread's report or error
    envelope (:data:`process_streams_lock`) waits as long as that body runs.
    """
    with _redirect_lock:
        streams = sys.stdout, sys.stderr
        flush_streams(*streams)
        flush_native()  # What is already buffered still belongs to the caller.
        sink = _discarding_stream()
        saved: list[tuple[int, int, bool]] = []
        try:
            for fd in (1, 2):
                # An embedded caller may have closed a descriptor entirely.
                with suppress(OSError):
                    inheritable = os.get_inheritable(fd)
                    saved.append((fd, os.dup(fd), inheritable))
                    os.dup2(sink.fileno(), fd)
            sys.stdout = sys.stderr = sink
            with preserved_logging(sink):
                yield
        finally:
            # Writes still buffered on the real streams (``sys.__stdout__``, a
            # kept reference) must drain while fds 1 and 2 are the null device.
            flush_streams(*streams, sys.__stdout__, sys.__stderr__, sink)
            flush_native()
            sys.stdout, sys.stderr = streams
            for fd, copy, inheritable in saved:
                os.dup2(copy, fd, inheritable=inheritable)
                os.close(copy)
