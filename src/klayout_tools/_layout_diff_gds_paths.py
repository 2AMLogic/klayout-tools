"""Recover the half-DBU path extensions lost by KLayout's GDS reader."""

from __future__ import annotations

import struct
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from gzip import GzipFile
from typing import Any

_ENDLIB, _STRNAME, _PATH, _XY, _ENDEL = 0x04, 0x06, 0x09, 0x10, 0x11
_LAYER, _DATATYPE, _WIDTH = 0x0D, 0x0E, 0x0F
_PATHTYPE, _BGNEXTN, _ENDEXTN = 0x21, 0x30, 0x31

ImplicitCaps = tuple[bool, bool]
_PathKey = tuple[str, int, int, bytes, int, int, int, bool]


def _path_records(
    read: Callable[[int], bytes],
) -> Iterator[tuple[str, dict[int, bytes]]]:
    """Read PATH metadata from a binary stream already validated by KLayout."""
    cell = ""
    records: dict[int, bytes] | None = None
    while header := read(4):
        size, kind, _ = struct.unpack(">HBB", header)
        data = read(size - 4)
        if kind == _ENDLIB:
            return
        if kind == _STRNAME:
            cell = data.rstrip(b"\0").decode(errors="replace")
        elif kind == _PATH:
            records = {}
        elif records is not None:
            if kind == _ENDEL:
                yield cell, records
                records = None
            else:
                if kind == _XY:
                    # GDS streams may split long paths over several XY records.
                    data = records.get(_XY, b"") + data
                records[kind] = data


def _caps_in_stream(
    read: Callable[[int], bytes],
) -> Iterator[tuple[_PathKey, ImplicitCaps]]:
    for cell, records in _path_records(read):
        width = int.from_bytes(records.get(_WIDTH, b""), "big", signed=True)
        if width % 2 == 0:
            continue
        kind = int.from_bytes(records.get(_PATHTYPE, b""), "big")
        standard = kind in (1, 2)
        # Match the extensions KLayout stored. The cap flags distinguish
        # explicit records even when their values match those stored defaults.
        half = width // 2 if width > 0 else -(-width // 2)
        default = half if standard else 0
        begin = (
            int.from_bytes(records[_BGNEXTN], "big", signed=True)
            if _BGNEXTN in records
            else default
        )
        end = (
            int.from_bytes(records[_ENDEXTN], "big", signed=True)
            if _ENDEXTN in records
            else default
        )
        key = (
            cell,
            int.from_bytes(records[_LAYER], "big"),
            int.from_bytes(records[_DATATYPE], "big"),
            records[_XY],
            abs(width),
            begin,
            end,
            kind == 1,
        )
        yield (
            key,
            (
                standard and _BGNEXTN not in records,
                standard and _ENDEXTN not in records,
            ),
        )


def _candidate_paths(layout: Any) -> dict[_PathKey, list[Any]]:
    import klayout.db as kdb

    candidates: dict[_PathKey, list[Any]] = defaultdict(list)
    layers = [(index, layout.get_info(index)) for index in layout.layer_indexes()]
    for cell in layout.each_cell():
        for index, info in layers:
            for shape in cell.shapes(index).each(kdb.Shapes.SPaths):
                path = shape.path
                if path.width % 2 == 0 or path.width // 2 not in (
                    path.bgn_ext,
                    path.end_ext,
                ):
                    continue
                points = b"".join(
                    struct.pack(">ii", p.x, p.y) for p in path.each_point()
                )
                key = (
                    cell.name,
                    info.layer,
                    info.datatype,
                    points,
                    path.width,
                    path.bgn_ext,
                    path.end_ext,
                    path.round,
                )
                candidates[key].append(shape)
    return candidates


def implicit_path_caps(layout: Any, file: str) -> dict[Any, ImplicitCaps]:
    """Return flags for omitted half-width extensions on odd-width GDS paths."""
    caps: dict[Any, ImplicitCaps] = {}
    with open(file, "rb") as raw:
        compressed = raw.peek(2).startswith(b"\x1f\x8b")
        with GzipFile(fileobj=raw) if compressed else nullcontext(raw) as stream:
            if stream.peek(4)[2:4] != b"\x00\x02":  # GDS HEADER record
                return caps
            candidates = _candidate_paths(layout)
            if not candidates:
                return caps
            for key, flags in _caps_in_stream(stream.read):
                matches = candidates.get(key)
                if not matches:
                    continue
                # Paths with identical native geometry in a cell are placed
                # together. Assign their stream cap variants once per shape.
                shape = matches.pop()
                if any(flags):
                    caps[shape] = flags
    return caps
