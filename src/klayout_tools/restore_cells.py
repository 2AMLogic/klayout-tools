"""Copy named GDSII structures verbatim into an otherwise unchanged merge."""

from __future__ import annotations

import mmap
import os
import struct
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from typing import Any

from ._c_stdout import require_distinct_output
from ._file_directory import checked_file_destination
from ._layout import load_layout

# Record type and data type together, in stream order.
_UNITS, _ENDLIB = 0x0305, 0x0400
_BGNSTR, _STRNAME, _ENDSTR = 0x0502, 0x0606, 0x0700
_ENDEL, _STRCLASS = 0x1100, 0x3401
_SIZES = {_UNITS: 20, _ENDLIB: 4, _BGNSTR: 28, _ENDSTR: 4, _ENDEL: 4}
_Record = tuple[int, int, int]  # type, start, exclusive end


class RestoreCellsError(Exception):
    """The requested structures cannot safely replace the merged ones."""


@contextmanager
def _stream(path: str) -> Iterator[mmap.mmap]:
    """Scan and copy large layouts without buffering a second stream in RAM."""
    if not os.path.isfile(path):
        raise RestoreCellsError(f"expected a regular GDSII file at '{path}'")
    with open(path, "rb") as f:
        if f.read(4) != b"\x00\x06\x00\x02":  # HEADER
            raise RestoreCellsError(f"expected uncompressed GDSII in '{path}'")
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            yield data


def _records(data: mmap.mmap, path: str, offset: int = 0) -> Iterator[_Record]:
    """Follow lengths, never byte patterns that could occur in coordinates."""
    while offset + 4 <= len(data):
        size, kind = struct.unpack_from(">HH", data, offset)
        end = offset + size
        if size < 4 or size % 2 or end > len(data) or size != _SIZES.get(kind, size):
            raise RestoreCellsError(
                f"invalid GDSII record at byte {offset} in '{path}'"
            )
        if kind == _ENDLIB:
            if any(memoryview(data)[end:]):
                raise RestoreCellsError(f"invalid ENDLIB or trailing data in '{path}'")
            return
        yield kind, offset, end
        offset = end
    raise RestoreCellsError(f"missing ENDLIB in '{path}'")


def _structure(
    data: mmap.mmap, records: Iterator[_Record], path: str
) -> tuple[str, int]:
    """Read the name and end offset after a BGNSTR, before KLayout can rename it."""
    record = next(records, None)
    if record is None or record[0] != _STRNAME:
        raise RestoreCellsError(f"missing STRNAME after BGNSTR in '{path}'")
    _, start, end = record
    name = data[start + 4 : end].removesuffix(b"\0").decode("ascii")
    if not name or "\0" in name:
        raise RestoreCellsError(f"invalid STRNAME in '{path}'")
    for kind, _, end in records:
        if kind == _ENDSTR:
            return name, end
        if kind in (_BGNSTR, _STRNAME, _UNITS):
            break
    raise RestoreCellsError(f"missing ENDSTR for cell {name!r} in '{path}'")


def _physical_dbu(record: bytes, path: str) -> bytes:
    """Keep the second UNITS real (metres per DBU) exact, without float rounding."""
    dbu = record[-8:]
    if dbu[0] & 0x80 or not any(dbu[1:]):
        raise RestoreCellsError(f"invalid database unit in '{path}'")
    return dbu


def _index(
    data: mmap.mmap, path: str, cells: set[str]
) -> tuple[bytes, dict[str, tuple[int, int]]]:
    """Return the physical database unit and selected spans in stream order."""
    records = _records(data, path)
    spans: dict[str, tuple[int, int]] = {}
    dbu = None
    for kind, start, end in records:
        if kind == _UNITS:
            if dbu is not None:
                raise RestoreCellsError(f"invalid UNITS in '{path}'")
            dbu = _physical_dbu(data[start:end], path)
        elif kind == _BGNSTR:
            name, stop = _structure(data, records, path)
            if name in spans:
                raise RestoreCellsError(f"ambiguous cell {name!r} in '{path}'")
            if name in cells:
                spans[name] = start, stop
        elif kind in (_STRNAME, _ENDSTR):
            raise RestoreCellsError(f"missing BGNSTR in '{path}'")
    if dbu is None:
        raise RestoreCellsError(f"missing UNITS in '{path}'")
    missing = cells - spans.keys()
    if missing:
        raise RestoreCellsError(
            f"missing cells in '{path}': {', '.join(sorted(missing))}"
        )
    return dbu, spans


def _elements(data: mmap.mmap, path: str, offset: int) -> Counter[bytes]:
    """Count whole elements, ignoring their order and BGNSTR timestamps.

    LayoutDiff sees only what the reader retained. For example, changing a
    one-DBU-wide PATH from flush to half-width extensions can compare equal.
    Keep this additional check local to one selected structure at a time.
    """
    counts: Counter[bytes] = Counter()
    cursor = offset
    for kind, _, end in _records(data, path, offset):
        if kind == _STRNAME:
            cursor = end
        elif kind in (_ENDEL, _STRCLASS, _ENDSTR):
            counts[data[cursor:end]] += 1
            cursor = end
            if kind == _ENDSTR:
                break
    return counts


def _splice(merged: str, source: str, cells: set[str], staged: str) -> None:
    with _stream(merged) as base, _stream(source) as original:
        dbu, spans = _index(base, merged, cells)
        source_dbu, replacements = _index(original, source, cells)
        if dbu != source_dbu:
            raise RestoreCellsError(
                f"incompatible database units in '{merged}' and '{source}'"
            )
        with open(staged, "wb") as out:
            cursor = 0
            for name, (start, end) in spans.items():
                left, right = replacements[name]
                if _elements(base, merged, start) != _elements(original, source, left):
                    raise RestoreCellsError(
                        f"cell {name!r} has different shape, reference or other "
                        "element records (only reordering is supported)"
                    )
                out.write(memoryview(base)[cursor:start])
                out.write(memoryview(original)[left:right])
                cursor = end
            out.write(memoryview(base)[cursor:])


def _destination(merged: str, source: str, output: str) -> str:
    destination = checked_file_destination(output)
    for path in (merged, source):
        require_distinct_output(
            path,
            destination,
            RestoreCellsError,
            f"--output must differ from input '{path}'",
        )
    return destination


def _preserve_permissions(staged: str, destination: str) -> None:
    """Check write access without truncating the old file or changing its mode."""
    flags = os.O_WRONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(destination, flags)
    except FileNotFoundError:
        return  # A new output keeps the mode set by the caller's umask.
    try:
        os.chmod(staged, os.fstat(fd).st_mode & 0o777)
    finally:
        os.close(fd)


def run_restore_cells(
    merged: str, source: str, output: str, *, cells: list[str]
) -> dict[str, Any]:
    """Restore only the named structures and publish a verified copy atomically."""
    import klayout.db as kdb

    if not cells or isinstance(cells, str) or any(not name.strip() for name in cells):
        raise RestoreCellsError("provide at least one non-empty --cell name")
    names = list(dict.fromkeys(cells))
    if not output.lower().endswith((".gds", ".gds2", ".gdsii", ".str")):
        raise RestoreCellsError("--output must name an uncompressed GDSII file (.gds)")

    try:
        destination = _destination(merged, source, output)
        with TemporaryDirectory(
            dir=os.path.dirname(destination), prefix=".klt-restore-"
        ) as tmp:
            staged = os.path.join(tmp, "restored.gds")
            _splice(merged, source, set(names), staged)
            # Compare both complete layouts, including every reference and
            # every top. A flattened comparison loses coincident instances.
            before = load_layout(os.path.realpath(merged), RestoreCellsError)
            after = load_layout(staged, RestoreCellsError)
            if not kdb.LayoutDiff().compare(before, after, 0, 0):
                raise RestoreCellsError(
                    "zero-tolerance layout comparison failed after restoring "
                    + ", ".join(names)
                )
            if _destination(merged, source, output) != destination:
                raise RestoreCellsError(
                    f"--output changed during restoration: '{output}'"
                )
            _preserve_permissions(staged, destination)
            os.replace(staged, destination)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RestoreCellsError(f"cannot restore cells to '{output}': {exc}") from exc

    return {
        "schema_version": 1,
        "file": merged,
        "source": source,
        "output": output,
        "cells": names,
    }
