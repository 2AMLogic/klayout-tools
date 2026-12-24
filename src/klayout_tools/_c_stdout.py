"""Forward native stdout diagnostics during a KLayout stream call."""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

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


def magic_output_problem(path: str) -> str | None:
    """Why a verb that writes a copy of a layout must refuse ``path`` as its
    output, or ``None`` when it may write there: the name selects KLayout's
    Magic writer, by the same name-to-format selection :func:`write_stream`
    applies. For a caller that can refuse before it has read its input.

    A Magic layout is one file per cell. KLayout writes each of them beside
    ``path`` under the cell's own name, so nothing it writes is the copy the
    one file ``path`` names, and beside a Magic input those are the input's
    own cell files (issue #10748).
    """
    import klayout.db as kdb  # lazy, as in _layout.load_layout()

    if stream_format(path, kdb.SaveLayoutOptions()) != "MAG":
        return None
    return (
        f"Magic output is not supported: '{path}' selects KLayout's Magic "
        "writer. A Magic layout is one file per cell, written beside the "
        "output path under each cell's own name rather than into the file "
        "--output names, so beside an input it replaces that input's cell "
        "files instead of writing a copy. The request is refused and no "
        "output is written -- name a GDSII (.gds) or OASIS (.oas) output "
        "instead"
    )


def output_dbu_problem(path: str, dbu_um: float) -> str | None:
    """Why :func:`write_stream` would refuse to write a layout of database
    unit ``dbu_um`` (micrometres) to ``path``, or ``None`` when it would not:
    :func:`~klayout_tools._stream_dbu.stream_dbu_problem` for the format the
    name selects. For a caller that can refuse before it has a layout.
    """
    import klayout.db as kdb  # lazy, as in _layout.load_layout()

    return stream_dbu_problem(dbu_um, stream_format(path, kdb.SaveLayoutOptions()))


def _descriptor_path(path: str) -> str | None:
    """The ``/dev/fd`` or ``/proc/<pid>/fd`` entry that ``path`` is, or leads to
    through symbolic links as ``/dev/stdout`` does, or ``None``.
    ``os.path.realpath`` would continue to the file open behind the entry."""
    for _ in range(40):  # as many links as Linux follows
        folder = os.path.realpath(os.path.dirname(path))
        path = os.path.join(folder, os.path.basename(path))
        if re.fullmatch(r"/dev/fd/\d+|/proc/.+/fd/\d+", path):
            return path
        try:
            path = os.path.join(folder, os.readlink(path))
        except OSError:
            return None
    return None


def _staging_directory(target: str, path: str) -> tempfile.TemporaryDirectory[str]:
    """A temporary directory beside ``target``, or in the system's temporary
    directory when ``target`` is a file whose own directory takes no entries.
    ``path`` is the caller's name for ``target``, for the error."""
    try:
        return tempfile.TemporaryDirectory(
            dir=os.path.dirname(target), prefix=".klt-write-"
        )
    except OSError as exc:
        if not os.path.exists(target):
            raise OSError(exc.errno, exc.strerror, path) from exc
        return tempfile.TemporaryDirectory(prefix="klt-write-")


def _write_replacing(layout: Any, path: str, options: Any) -> None:
    """``layout.write(path, options)``, except that ``path`` changes only once
    KLayout has finished the stream (issue #10725).

    KLayout opens the destination before it meets the geometry the format
    cannot store, so a write it abandons has already replaced the file. The
    stream is written into a temporary directory instead and then moved into
    place. The staged name keeps the requested extension, which selects the
    compression, and nothing else: KLayout misplaces its backup of a file
    whose name starts with "~".

    Magic output, URLs and descriptors such as ``/dev/fd/3`` go straight to
    KLayout, so a failed write can still damage those.
    """
    # KLayout expands a leading "~" itself, but not inside a staged path.
    expanded = os.path.expanduser(path)
    target = os.path.realpath(expanded)
    descriptor = _descriptor_path(expanded)
    if descriptor in ("/dev/fd/1", f"/proc/{os.getpid()}/fd/1"):
        # native_stdout_to_stderr() has a temporary file there, so the stream
        # would be lost, or end up on stderr, and still count as written.
        raise RuntimeError("a layout cannot be written to standard output")
    if (
        # One file per cell, each named after its cell, all beside ``path``.
        options.format == "MAG"
        or descriptor
        or path.startswith(("file:", "pipe:", "http:", "https:"))
        or (os.path.exists(target) and not os.path.isfile(target))
    ):
        # KLayout resolves the URL, or refuses the directory or device.
        layout.write(path, options)
        return
    with _staging_directory(target, path) as staging:
        staged = os.path.join(staging, "stream" + os.path.splitext(path)[1])
        try:
            # KLayout does not raise every I/O error. After some it only puts
            # back the file it was overwriting, so give it an empty one.
            with open(staged, "wb"):
                pass
            layout.write(staged, options)
            if os.path.getsize(staged) == 0:
                raise OSError("KLayout could not write the complete stream")
            try:
                os.replace(staged, target)
            except OSError:
                # Staged on another filesystem, or a file that cannot be
                # renamed over, such as a mount point. Rewrite its contents.
                shutil.copyfile(staged, target)
        except Exception as exc:
            raise RuntimeError(str(exc).replace(staged, path)) from exc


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

    A write that raises leaves an existing ``path`` as it was and a new one
    absent (issue #10725). Magic (``.mag``) output is the exception among the
    file formats: KLayout writes it in place, one file per cell, so a failure
    can leave damaged or partial files. Standard output is refused.
    """
    # An explicit save unit replaces the layout's own in the stream.
    dbu_um = options.dbu or layout.dbu
    problem = stream_dbu_problem(dbu_um, stream_format(path, options))
    if problem:
        raise ValueError(f"the database unit ({dbu_um!r} um) {problem}")
    with native_stdout_to_stderr():
        _write_replacing(layout, path, options)
