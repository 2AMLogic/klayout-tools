"""Forward native stdout diagnostics during a KLayout stream call, or discard
process output around third-party code."""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys
import tempfile
import threading
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from typing import Any, TextIO

from ._broken_pipe import ignore_closed_stderr
from ._magic_input import MagicInputError, magic_input_message, refuse_magic_input
from ._stream_dbu import stream_dbu_problem

# File descriptors are process-wide. Concurrent readers must restore them in
# order, including when one reader raises or a read is nested.
_redirect_lock = threading.RLock()
#: Hold while writing klt's own report or error envelope, so a
#: :func:`discard_process_output` on another thread cannot swallow it.
process_streams_lock = _redirect_lock

_null_stream: TextIO | None = None


def _flush(*streams: TextIO | None) -> None:
    for stream in streams:
        if stream is not None:
            # A closed stream, or a reader that has gone, holds nothing to keep.
            with suppress(OSError, ValueError):
                stream.flush()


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

    All four are process-wide, so this holds the redirect lock: overlapping
    uses on other threads wait, and each restores the streams it found. The
    lock is held across the caller's body, so another thread's report or error
    envelope (:data:`process_streams_lock`) waits as long as that body runs.
    """
    with _redirect_lock:
        streams = sys.stdout, sys.stderr
        _flush(*streams)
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
            yield
        finally:
            # Writes still buffered on the real streams (``sys.__stdout__``, a
            # kept reference) must drain while fds 1 and 2 are the null device.
            _flush(*streams, sys.__stdout__, sys.__stderr__, sink)
            sys.stdout, sys.stderr = streams
            for fd, copy, inheritable in saved:
                os.dup2(copy, fd, inheritable=inheritable)
                os.close(copy)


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
                except MagicInputError:
                    # Discard diagnostics from the rejected read so the CLI
                    # can report the refusal as a single error.
                    capture.truncate(0)
                    raise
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
    """Check device parameters, then read SPICE with native diagnostics on stderr."""
    from .netlist_normalize_scan import check_spice_reader_parameters

    check_spice_reader_parameters(path)
    with native_stdout_to_stderr():
        netlist.read(path, reader)


def read_layout(layout: Any, path: str) -> None:
    """``layout.read(path)`` with native stdout diagnostics sent to stderr for
    the duration of the read.

    A Magic layout is refused with
    :class:`~klayout_tools._magic_input.MagicInputError` (issue #10749), so a
    caller that labels KLayout's own read errors wraps it like any other.
    """
    refuse_magic_input(path, MagicInputError)
    with native_stdout_to_stderr():
        layout.read(path)
        if not os.path.isfile(path):
            # A header probe would consume a pipe. KLayout's Magic reader adds
            # transient lambda metadata; GDSII and OASIS restore stored metadata.
            unit = layout.meta_info("lambda")
            if unit is not None and not unit.persisted:
                raise MagicInputError(magic_input_message(path))


def stream_format(path: str, options: Any) -> str:
    """Select ``options``' stream format from the extension of ``path`` and
    return the format name :func:`write_stream` then writes with.

    A name whose format KLayout cannot resolve leaves ``options`` unchanged,
    so the default (``"GDS2"``) is both reported here and used by the write.
    """
    # KLayout expects UTF-8. Replace surrogates from undecodable filename
    # bytes for this lookup so it can still inspect the original suffix.
    lookup_name = re.sub(r"[\ud800-\udfff]", "\ufffd", os.fsdecode(path))
    with suppress(RuntimeError):
        options.set_format_from_filename(lookup_name)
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


#: A BOUNDARY with five points, as KLayout writes a rectangle, through its
#: ENDEL: the records a layout is mostly made of.
_GDS2_RECTANGLE = re.compile(
    rb"(?:\x00\x04\x08\x00\x00\x06\x0d\x02..\x00\x06\x0e\x02..\x00\x2c\x10\x03"
    rb".{40}\x00\x04\x11\x00)+",
    re.DOTALL,
)

#: The END record KLayout writes: the record type, strict mode's six table
#: offsets (a flag byte and a position each) and a b-string with no
#: characters, padded to 256 bytes in all, then no checksum.
_OASIS_END = re.compile(rb"\x02(?:\x00|\x01[\x80-\xff]*[\x00-\x7f])*\x80+\x00\x00")

#: Bytes read at once while a written stream is checked. A gzip stream comes
#: out of these several times larger, so this bounds what the check holds.
_CHUNK = 1 << 16


def _gds2_is_complete(chunks: Iterable[bytes]) -> bool:
    """Whether ``chunks`` hold whole GDS2 records, the last of them ENDLIB.

    Coordinate bytes can spell the ENDLIB record, so where the last record
    starts shows only in a walk of the record lengths from the first. A run of
    rectangles is skipped in one step, which keeps the walk short.
    """
    skipped = 0  # body bytes still to pass over in the current record
    header = b""  # the start of a record that a chunk ended inside
    last = 0  # record type
    for chunk in chunks:
        chunk = header + chunk
        i, end = 0, len(chunk)
        while True:
            if skipped:
                take = min(skipped, end - i)
                skipped -= take
                i += take
            if end - i < 4:
                break
            rectangles = _GDS2_RECTANGLE.match(chunk, i)
            if rectangles:
                i, last = rectangles.end(), 0x11
                continue
            length = chunk[i] << 8 | chunk[i + 1]
            if length < 4:
                return False
            skipped, last, i = length - 4, chunk[i + 2], i + 4
        header = chunk[i:]
    return not header and not skipped and last == 0x04


def _oasis_is_complete(chunks: Iterable[bytes]) -> bool:
    """Whether ``chunks`` end with the 256-byte END record KLayout writes."""
    tail = b""
    for chunk in chunks:
        tail = (tail + chunk)[-256:]
    return len(tail) == 256 and _OASIS_END.fullmatch(tail) is not None


def _any_stream(chunks: Iterable[bytes]) -> bool:
    """The format has no completeness check; the chunks are still drained."""
    for _ in chunks:
        pass
    return True


#: What shows a stream of each format is whole, by KLayout's name for it.
_STREAM_CHECKS = {"GDS2": _gds2_is_complete, "OASIS": _oasis_is_complete}


def _stream_is_complete(path: str, stream_format: str) -> bool:
    """Whether KLayout finished the ``stream_format`` stream at ``path``.

    A write the operating system cuts short can end without KLayout reporting
    it, and ``path`` then holds the start of the stream (issue #10733). A
    GDS2 or OASIS stream is checked for its last record. A gzip stream is
    decompressed to its end first, which verifies its checksum: KLayout
    compresses more suffixes than ``.gz``, so it is recognised by its first
    two bytes. Other formats have no check.
    """
    check = _STREAM_CHECKS.get(stream_format, _any_stream)
    with open(path, "rb") as stream:
        compressed = stream.read(2) == b"\x1f\x8b"
        stream.seek(0)
        file_chunks: Iterable[bytes] = iter(lambda: stream.read(_CHUNK), b"")
        if not compressed:
            return check(file_chunks)
        decompressor = zlib.decompressobj(31)

        def inflated() -> Iterator[bytes]:
            for chunk in file_chunks:
                yield decompressor.decompress(chunk)
            yield decompressor.flush()

        try:
            complete = check(inflated())
        except zlib.error:
            return False
    return complete and decompressor.eof


def _write_replacing(layout: Any, path: str, options: Any) -> None:
    """``layout.write(path, options)``, except that ``path`` changes only once
    KLayout has finished the stream, whole (issues #10725, #10733).

    KLayout opens the destination before it meets the geometry the format
    cannot store, so a write it abandons has already replaced the file. The
    stream is written into a temporary directory instead and then moved into
    place. The staged name keeps the requested extension, which selects the
    compression, and nothing else: KLayout misplaces its backup of a file
    whose name starts with "~".

    KLayout reports no write the operating system cuts short either, so the
    staged stream is checked for its last record before it is moved.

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
            # back the file it was overwriting, so give it an empty one. After
            # a write the operating system cuts short it says nothing, so the
            # stream is read back for its last record (issue #10733).
            with open(staged, "wb"):
                pass
            layout.write(staged, options)
            incomplete = os.path.getsize(staged) == 0 or not _stream_is_complete(
                staged, stream_format(staged, options)
            )
            if incomplete:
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
    absent (issue #10725), and so does a write the operating system cuts
    short, which KLayout does not always report: that raises ``RuntimeError``
    after the staged stream is found incomplete (issue #10733). Magic
    (``.mag``) output is the exception among the file formats: KLayout writes
    it in place, one file per cell, so a failure can leave damaged or partial
    files. Standard output is refused.
    """
    # An explicit save unit replaces the layout's own in the stream.
    dbu_um = options.dbu or layout.dbu
    problem = stream_dbu_problem(dbu_um, stream_format(path, options))
    if problem:
        raise ValueError(f"the database unit ({dbu_um!r} um) {problem}")
    with native_stdout_to_stderr():
        _write_replacing(layout, path, options)


def replaced_path(path: str) -> str:
    """The file an output named ``path`` replaces, symbolic links followed.

    This is where :func:`write_stream` puts a stream named ``path``, so a verb
    that promises not to change its input can tell whether ``path`` names it
    (issue #10764). ``~/`` is expanded to the home directory, as
    :func:`_write_replacing` stages it and KLayout writes it. A ``file:`` name
    is the path after the scheme, which KLayout resolves itself: relative to
    the working directory unless it is absolute, a leading ``~/`` being the
    home directory as well. Every other spelling is an ordinary file name,
    ``FILE:`` and ``File:`` included, which KLayout does not read as URLs.

    The letter case is kept as given. On a file system that ignores it, a
    name in other letter case is the same file all the same, which
    :func:`require_distinct_output` decides by comparing inodes.

    A ``pipe:``, ``http:`` or ``https:`` name names no file: KLayout is given
    it as it is, and nothing here says where such an output goes.
    """
    if path.startswith("file:"):
        path = path[len("file:") :]
    return os.path.realpath(os.path.expanduser(path))


def require_distinct_output(
    layout_path: str,
    output_path: str,
    error_cls: type[Exception],
    message: str,
) -> None:
    """Raise ``error_cls(message)`` when ``output_path`` names the input
    ``layout_path``; for the verbs that write a copy and never change the
    input (issue #10764).

    The output is followed to the file it names (:func:`replaced_path`) and
    compared with the input by inode, ``os.path.samefile``. That refuses the
    input's own path and another spelling of it, a symbolic link to it, a
    hard link, a ``~/`` path, a ``file:`` name, and a name in other letter
    case on a file system that ignores case. A hard link is left as it is:
    both of its names keep the input's bytes.

    When either name does not exist -- a new output, or a missing input --
    the resolved paths are compared instead, so the input's own name is still
    refused before the read reports the input missing. ``layout_path`` is
    taken as spelled, as the readers take it: they resolve neither ``~`` nor
    a URL.

    Any other error from the comparison raises ``error_cls``, so a verb
    reports it in its own error. A ``pipe:`` output is a shell command that
    KLayout runs; it names no file here and is not compared.
    """
    target = replaced_path(output_path)
    try:
        same_file = os.path.samefile(layout_path, target)
    except (FileNotFoundError, NotADirectoryError):
        same_file = target == os.path.realpath(layout_path)
    except OSError as exc:
        raise error_cls(f"could not compare input and output paths: {exc}") from exc
    if same_file:
        raise error_cls(message)
