"""Programmatic GDSII/OASIS fixtures for the ``klt inspect`` tests (issue #9529).

Built with ``klayout.db`` at a 1 nm database unit -- no external corpus, no
PDK deck. Every expected coordinate in those tests is hand-derived from the
numbers in this module with the GDSII transform order (reflect about x,
rotate, magnify, translate), so they pin that order rather than KLayout
agreeing with itself.

``TOP`` owns three shapes and two labels, and places:

- ``LEAF`` reflected about x, then rotated 90 degrees, at (10, 0) um;
- ``MAGCHILD`` reflected, rotated 90 degrees and magnified 2x, at (20, 0);
- ``MIRY`` reflected and rotated 180 degrees -- a mirror about y -- at (0, 20);
- ``LEAF`` as a 3 x 2 array pitched 3 um in x and 5 um in y, from (30, 0);
- ``MID`` at (50, 0), which itself places ``LEAF`` mirrored about y at (0, 3);
- ``EMPTY``, a cell with no records, at (60, 0).
"""

from __future__ import annotations

import struct
from pathlib import Path

import klayout.db as kdb

DBU = 0.001
METAL = (10, 0)
LABEL = (11, 0)
OTHER = (12, 0)

#: The 1 x 2 um box every placed child cell draws on ``METAL``, in dbu.
CHILD_BOX = (0, 0, 1000, 2000)


def text(string: str, x: int, y: int) -> kdb.Text:
    return kdb.Text(string, kdb.Trans(kdb.Vector(x, y)))


def build_fixture(path, *, reverse: bool = False) -> None:
    """Write the fixture to ``path``; the stream format follows the extension.

    ``reverse`` stores ``TOP``'s own shapes and instances in the opposite
    order. The records are identical, only the stream's storage order differs.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    metal = layout.layer(*METAL)
    label = layout.layer(*LABEL)
    other = layout.layer(*OTHER)

    leaf = layout.create_cell("LEAF")
    leaf.shapes(metal).insert(kdb.Box(*CHILD_BOX))
    leaf.shapes(label).insert(text("P", 100, 100))
    mag_child = layout.create_cell("MAGCHILD")
    mag_child.shapes(metal).insert(kdb.Box(*CHILD_BOX))
    mir_y = layout.create_cell("MIRY")
    mir_y.shapes(metal).insert(kdb.Box(*CHILD_BOX))
    mid = layout.create_cell("MID")
    mid.shapes(metal).insert(kdb.Box(0, 0, 1000, 1000))
    mid.insert(
        kdb.CellInstArray(leaf.cell_index(), kdb.Trans(2, True, kdb.Vector(0, 3000)))
    )
    empty = layout.create_cell("EMPTY")

    own_shapes = [
        (metal, kdb.Box(0, 0, 5000, 5000)),
        (metal, kdb.Path([kdb.Point(1000, 6000), kdb.Point(4000, 6000)], 500)),
        (
            other,
            kdb.Polygon([kdb.Point(0, 0), kdb.Point(10000, 0), kdb.Point(5000, 10000)]),
        ),
        (label, text("VDD", 2000, 2000)),
        (label, text("GND", 3000, 8000)),
    ]
    own_instances = [
        kdb.CellInstArray(leaf.cell_index(), kdb.Trans(1, True, kdb.Vector(10000, 0))),
        kdb.CellInstArray(
            mag_child.cell_index(),
            kdb.ICplxTrans(2.0, 90.0, True, kdb.Vector(20000, 0)),
        ),
        kdb.CellInstArray(mir_y.cell_index(), kdb.Trans(2, True, kdb.Vector(0, 20000))),
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(kdb.Vector(30000, 0)),
            kdb.Vector(3000, 0),
            kdb.Vector(0, 5000),
            3,
            2,
        ),
        kdb.CellInstArray(mid.cell_index(), kdb.Trans(kdb.Vector(50000, 0))),
        kdb.CellInstArray(empty.cell_index(), kdb.Trans(kdb.Vector(60000, 0))),
    ]
    for layer, shape in reversed(own_shapes) if reverse else own_shapes:
        top.shapes(layer).insert(shape)
    for instance in reversed(own_instances) if reverse else own_instances:
        top.insert(instance)
    layout.write(str(path))


def build_two_top_fixture(path) -> None:
    """Two top cells, ``TOP1`` and ``TOP2``, each a single 1 x 1 um box."""
    layout = kdb.Layout()
    layout.dbu = DBU
    metal = layout.layer(*METAL)
    for name in ("TOP1", "TOP2"):
        layout.create_cell(name).shapes(metal).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(path))


def build_row_fixture(path) -> None:
    """``TOP`` placing ``TAP`` as a 1 x 3 array: three cells stacked in y at a
    2 um pitch -- an array with a one-element axis."""
    layout = kdb.Layout()
    layout.dbu = DBU
    tap = layout.create_cell("TAP")
    tap.shapes(layout.layer(*METAL)).insert(kdb.Box(0, 0, 1000, 1000))
    top = layout.create_cell("TOP")
    top.insert(
        kdb.CellInstArray(
            tap.cell_index(),
            kdb.Trans(),
            kdb.Vector(0, 2000),
            kdb.Vector(0, 0),
            3,
            1,
        )
    )
    layout.write(str(path))


def _gds_record(record_type: int, data_type: int, payload: bytes = b"") -> bytes:
    """One GDSII record, its string payload NUL-padded to an even length."""
    payload += b"\x00" * (len(payload) % 2)
    return struct.pack(">HBB", 4 + len(payload), record_type, data_type) + payload


def _gds_real8(value: float) -> bytes:
    """A GDSII 8-byte real: sign, excess-64 base-16 exponent, 56-bit mantissa."""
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


def _gds_structure(name: str, body: bytes) -> bytes:
    stamp = struct.pack(">6h", 2026, 12, 9, 0, 0, 0)
    return (
        _gds_record(0x05, 0x02, stamp)
        + _gds_record(0x06, 0x06, name.encode())
        + body
        + _gds_record(0x07, 0x00)
    )


def build_off_grid_array_fixture(path) -> None:
    """Write a GDSII stream KLayout reads with a warning: ``TOP`` places
    ``CHILD`` as a 3-wide AREF whose column extent, 2000 dbu, does not divide
    into three whole pitches, so the reader splits it into subarrays and says
    so."""
    child_box = (
        _gds_record(0x0D, 0x02, struct.pack(">h", 1))
        + _gds_record(0x0E, 0x02, struct.pack(">h", 0))
        + _gds_record(
            0x10, 0x03, struct.pack(">10i", 0, 0, 0, 100, 100, 100, 100, 0, 0, 0)
        )
    )
    array = (
        _gds_record(0x12, 0x06, b"CHILD")
        + _gds_record(0x13, 0x02, struct.pack(">2H", 3, 1))
        + _gds_record(0x10, 0x03, struct.pack(">6i", 0, 0, 2000, 0, 0, 0))
    )
    data = (
        _gds_record(0x00, 0x02, struct.pack(">h", 600))
        + _gds_record(
            0x01, 0x02, struct.pack(">12h", 2026, 12, 9, 0, 0, 0, 2026, 12, 9, 0, 0, 0)
        )
        + _gds_record(0x02, 0x06, b"LIB")
        + _gds_record(0x03, 0x05, _gds_real8(0.001) + _gds_real8(1e-9))
        + _gds_structure(
            "CHILD", _gds_record(0x08, 0x00) + child_box + _gds_record(0x11, 0x00)
        )
        + _gds_structure(
            "TOP", _gds_record(0x0B, 0x00) + array + _gds_record(0x11, 0x00)
        )
        + _gds_record(0x04, 0x00)
    )
    Path(path).write_bytes(data)
