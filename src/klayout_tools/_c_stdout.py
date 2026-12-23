"""Forward native stdout diagnostics during a KLayout stream call."""

from __future__ import annotations

import errno
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from ._broken_pipe import ignore_closed_stderr
from ._stream_dbu import stream_dbu_problem

# File descriptors are process-wide. Concurrent readers must restore them in
# order, including when one reader raises or a read is nested.
_redirect_lock = threading.RLock()


@contextmanager
def native_stdout_to_stderr() -> Iterator[None]:
    """Send lines written directly to fd 1 to the caller's stderr stream."""
    with _redirect_lock:
        if sys.stdout is not None:
            # Embedded callers can close the Python stream while fd 1 stays open.
            with suppress(ValueError):
                sys.stdout.flush()
        try:
            saved = os.dup(1)
        except OSError as exc:
            if exc.errno != errno.EBADF:
                raise
            # An embedded caller may have closed fd 1 entirely.
            yield
            return
        try:
            inheritable = os.get_inheritable(1)
            with tempfile.TemporaryFile(
                mode="w+", encoding="utf-8", errors="replace"
            ) as capture:
                os.dup2(capture.fileno(), 1, inheritable=inheritable)
                try:
                    yield
                finally:
                    os.dup2(saved, 1, inheritable=inheritable)
                    capture.seek(0)
                    with ignore_closed_stderr():
                        shutil.copyfileobj(capture, sys.stderr)
                        if capture.tell():
                            # A partial last line stays buffered, so flush
                            # what was forwarded here, where a reader that
                            # has gone can still be dropped.
                            sys.stderr.flush()
        finally:
            os.close(saved)


def read_netlist(netlist: Any, path: str, reader: Any) -> None:
    """``netlist.read(path, reader)`` with native stdout diagnostics sent to
    stderr for the duration of the read."""
    with native_stdout_to_stderr():
        netlist.read(path, reader)


def read_layout(layout: Any, path: str) -> None:
    """``layout.read(path)`` with native stdout diagnostics sent to stderr for
    the duration of the read."""
    with native_stdout_to_stderr():
        layout.read(path)


def stream_format(path: str, options: Any) -> str:
    """Select ``options``' stream format from the extension of ``path`` and
    return the format name :func:`write_stream` then writes with.

    A name whose format KLayout cannot resolve leaves ``options`` unchanged,
    so the default (``"GDS2"``) is both reported here and used by the write.
    """
    with suppress(RuntimeError):
        options.set_format_from_filename(path)
    return options.format


def output_dbu_problem(path: str, dbu_um: float) -> str | None:
    """Why :func:`write_stream` would refuse to write a layout of database
    unit ``dbu_um`` (micrometres) to ``path``, or ``None`` when it would not:
    :func:`~klayout_tools._stream_dbu.stream_dbu_problem` for the format the
    name selects. For a caller that can refuse before it has a layout.
    """
    import klayout.db as kdb  # lazy, as in _layout.load_layout()

    return stream_dbu_problem(dbu_um, stream_format(path, kdb.SaveLayoutOptions()))


def write_stream(layout: Any, path: str, options: Any) -> None:
    """``layout.write(path, options)`` with the stream format taken from the
    extension of ``path`` and native stdout diagnostics sent to stderr for the
    duration of the write.

    KLayout derives the format from the file name only for the option-less
    ``Layout.write(path)``; against explicit ``options`` it keeps their format,
    so an ``x.oas`` path written with default options came out as GDS2 (#9578).
    A name whose format KLayout cannot resolve leaves ``options`` unchanged.

    A database unit the selected format cannot carry raises ``ValueError``
    before the file is opened (issue #10381). KLayout's writers take one, and
    leave a stream that cannot be read back or that reads back at a zero unit.
    """
    # An explicit save unit replaces the layout's own in the stream.
    dbu_um = options.dbu or layout.dbu
    problem = stream_dbu_problem(dbu_um, stream_format(path, options))
    if problem:
        raise ValueError(f"the database unit ({dbu_um!r} um) {problem}")
    with native_stdout_to_stderr():
        layout.write(path, options)
