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
                    shutil.copyfileobj(capture, sys.stderr)
        finally:
            os.close(saved)


def read_netlist(netlist: Any, path: str, reader: Any) -> None:
    """Check device parameters, then read SPICE with native diagnostics on stderr."""
    from .netlist_normalize_scan import check_spice_reader_parameters

    check_spice_reader_parameters(path)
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


def write_stream(layout: Any, path: str, options: Any) -> None:
    """``layout.write(path, options)`` with the stream format taken from the
    extension of ``path`` and native stdout diagnostics sent to stderr for the
    duration of the write.

    KLayout derives the format from the file name only for the option-less
    ``Layout.write(path)``; against explicit ``options`` it keeps their format,
    so an ``x.oas`` path written with default options came out as GDS2 (#9578).
    A name whose format KLayout cannot resolve leaves ``options`` unchanged.
    """
    stream_format(path, options)
    with native_stdout_to_stderr():
        layout.write(path, options)
