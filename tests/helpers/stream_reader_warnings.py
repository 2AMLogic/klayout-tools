"""A hand-assembled GDSII stream that KLayout's reader warns about.

``kdb.Layout.read`` writes the GDSII reader's ``Warning:`` lines to file
descriptor 1, where no Python-level stdout redirect sees them. A stream the
reader warns about is therefore what the tests pinning "reader warnings go to
stderr, not stdout" need (issue #9539), and KLayout's own writer cannot emit
the defect the reader warns about, so the stream is assembled record by
record with :mod:`struct`.
"""

from __future__ import annotations

import struct
from pathlib import Path

_HEADER, _BGNLIB, _LIBNAME, _UNITS, _ENDLIB = 0x00, 0x01, 0x02, 0x03, 0x04
_BGNSTR, _STRNAME, _ENDSTR = 0x05, 0x06, 0x07
_BOUNDARY, _AREF, _LAYER, _DATATYPE, _XY, _ENDEL = 0x08, 0x0B, 0x0D, 0x0E, 0x10, 0x11
_SNAME, _COLROW = 0x12, 0x13

OFF_GRID_AREF_WARNING = "Off-grid AREF column vector"


def _record(record_type: int, data_type: int, payload: bytes = b"") -> bytes:
    """One GDSII record: a 4-byte header, then the even-length payload."""
    payload += b"\x00" * (len(payload) % 2)
    return struct.pack(">HBB", 4 + len(payload), record_type, data_type) + payload


def _real8(value: float) -> bytes:
    """A GDSII 8-byte real: sign bit, excess-64 base-16 exponent, 56-bit
    mantissa."""
    exponent = 64
    mantissa = abs(value)
    while mantissa >= 1:
        mantissa /= 16
        exponent += 1
    while mantissa < 1 / 16:
        mantissa *= 16
        exponent -= 1
    return bytes([(value < 0) << 7 | exponent]) + int(mantissa * 2**56).to_bytes(
        7, "big"
    )


def _structure(name: str, body: bytes) -> bytes:
    """One GDSII structure: BGNSTR, STRNAME, ``body``, ENDSTR."""
    stamp = struct.pack(">6h", 2026, 12, 9, 0, 0, 0)
    return (
        _record(_BGNSTR, 0x02, stamp)
        + _record(_STRNAME, 0x06, name.encode())
        + body
        + _record(_ENDSTR, 0x00)
    )


def _boundary(layer: int, x1: int, y1: int) -> bytes:
    """One closed rectangle from the origin to ``(x1, y1)`` on ``layer``."""
    return (
        _record(_BOUNDARY, 0x00)
        + _record(_LAYER, 0x02, struct.pack(">h", layer))
        + _record(_DATATYPE, 0x02, struct.pack(">h", 0))
        + _record(_XY, 0x03, struct.pack(">10i", 0, 0, 0, y1, x1, y1, x1, 0, 0, 0))
        + _record(_ENDEL, 0x00)
    )


def _array(name: str, columns: int, rows: int, extent: tuple[int, int]) -> bytes:
    """One AREF of ``name`` from the origin, ``columns`` x ``rows`` over
    ``extent``."""
    return (
        _record(_AREF, 0x00)
        + _record(_SNAME, 0x06, name.encode())
        + _record(_COLROW, 0x02, struct.pack(">2H", columns, rows))
        + _record(_XY, 0x03, struct.pack(">6i", 0, 0, *extent, 0, 0))
        + _record(_ENDEL, 0x00)
    )


def write_warning_stream(path: Path, *, child: str = "CHILD") -> Path:
    """Write a stream KLayout reads with a warning, and return ``path``.

    ``TOP`` places ``child`` as a 3 x 1 AREF whose column extent, 2000 dbu,
    does not divide into three whole pitches, so the reader splits it into
    subarrays and says so. ``child`` holds one 100 x 100 dbu box on layer
    (10, 0). The library's dbu is 0.001.
    """
    data = (
        _record(_HEADER, 0x02, struct.pack(">h", 600))
        + _record(_BGNLIB, 0x02, struct.pack(">12h", *([2026, 12, 9, 0, 0, 0] * 2)))
        + _record(_LIBNAME, 0x06, b"LIB")
        + _record(_UNITS, 0x05, _real8(0.001) + _real8(1e-9))
        + _structure(child, _boundary(10, 100, 100))
        + _structure("TOP", _array(child, 3, 1, (2000, 0)))
        + _record(_ENDLIB, 0x00)
    )
    path.write_bytes(data)
    return path
