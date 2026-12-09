"""``klt inspect`` instance transforms, pinned against the GDSII stream bytes.

``tests/test_inspect.py`` pins the flattened geometry against values
hand-computed from how the fixture was *built*. This module closes the gap
between that and the file: it decodes the SREF/AREF records KLayout wrote with
a minimal record reader written here, and recomputes every placement from the
decoded STRANS / MAG / ANGLE / COLROW / XY numbers alone, by the GDSII rules
the verb claims to report:

- an element is reflected about the x-axis when STRANS bit 16 is set, then
  rotated counter-clockwise by ANGLE, then magnified about its origin by MAG,
  then translated to XY;
- an array's second and third XY points lie a full column count and row count
  of pitches from its origin, so each pitch is that extent divided by the
  matching COLROW count (how both KLayout and gdstk read an AREF).
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.inspect_fixture import DBU, build_fixture
from klayout_tools.stream_inspect import inspect_report

_SREF, _AREF, _ENDEL = 0x0A, 0x0B, 0x11
_SNAME, _STRNAME, _STRANS, _MAG, _ANGLE, _COLROW, _XY = (
    0x12,
    0x06,
    0x1A,
    0x1B,
    0x1C,
    0x13,
    0x10,
)
_STRANS_REFLECT_X = 0x8000


@pytest.fixture
def gds(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


def _gds_real8(raw: bytes) -> float:
    """A GDSII 8-byte real: sign, excess-64 base-16 exponent, 56-bit mantissa."""
    exponent = (raw[0] & 0x7F) - 64
    return (
        (-1) ** (raw[0] >> 7) * (int.from_bytes(raw[1:], "big") / 2**56) * 16**exponent
    )


def _records(data: bytes):
    """``(record type, payload)`` for every record of a GDSII file."""
    position = 0
    while position + 4 <= len(data):
        length, record_type, _data_type = struct.unpack_from(">HBB", data, position)
        yield record_type, data[position + 4 : position + length]
        position += length


def _placements(path: str, structure: str) -> list[dict]:
    """Every SREF/AREF of ``structure`` as the stream states it, in order."""
    out: list[dict] = []
    current = None
    open_record: dict | None = None
    for record_type, payload in _records(Path(path).read_bytes()):
        if record_type == _STRNAME:
            current = payload.rstrip(b"\x00").decode("ascii")
        if current != structure:
            continue
        if record_type in (_SREF, _AREF):
            open_record = {"array": record_type == _AREF}
            out.append(open_record)
        elif record_type == _ENDEL:
            open_record = None
        elif open_record is not None:
            _fill(open_record, record_type, payload)
    return out


def _fill(record: dict, record_type: int, payload: bytes) -> None:
    if record_type == _SNAME:
        record["cell"] = payload.rstrip(b"\x00").decode("ascii")
    elif record_type == _STRANS:
        record["reflect_x"] = bool(struct.unpack(">H", payload)[0] & _STRANS_REFLECT_X)
    elif record_type == _MAG:
        record["magnification"] = _gds_real8(payload)
    elif record_type == _ANGLE:
        record["angle"] = _gds_real8(payload)
    elif record_type == _COLROW:
        record["columns"], record["rows"] = struct.unpack(">2H", payload)
    elif record_type == _XY:
        record["xy"] = struct.unpack(f">{len(payload) // 4}i", payload)


def _element_origins(record: dict) -> list[tuple[float, float]]:
    """The child-cell origin of every element the record places."""
    x0, y0 = record["xy"][0:2]
    if not record["array"]:
        return [(x0, y0)]
    points = record["xy"]
    column = (
        (points[2] - x0) / record["columns"],
        (points[3] - y0) / record["columns"],
    )
    row = ((points[4] - x0) / record["rows"], (points[5] - y0) / record["rows"])
    return [
        (x0 + c * column[0] + r * row[0], y0 + c * column[1] + r * row[1])
        for c in range(record["columns"])
        for r in range(record["rows"])
    ]


def _turned(record: dict, x: float, y: float) -> tuple[float, float]:
    """A child-frame point after the record's reflect-rotate-magnify, still
    about the child's origin."""
    if record.get("reflect_x"):
        y = -y
    radians = math.radians(record.get("angle", 0.0))
    rotated = (
        x * math.cos(radians) - y * math.sin(radians),
        x * math.sin(radians) + y * math.cos(radians),
    )
    magnification = record.get("magnification", 1.0)
    return rotated[0] * magnification, rotated[1] * magnification


def _own_boxes(layout: kdb.Layout, cell: str) -> list[tuple[int, int, tuple]]:
    """``(layer, datatype, box)`` of a cell's own non-text shapes, in dbu."""
    out = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        for shape in layout.cell(cell).shapes(layer_index).each():
            if not shape.is_text():
                box = shape.bbox()
                out.append(
                    (
                        info.layer,
                        info.datatype,
                        (box.left, box.bottom, box.right, box.top),
                    )
                )
    return out


def _placed_boxes(gds: str, layout: kdb.Layout, cell: str, place) -> list[tuple]:
    """``(layer, datatype, box)`` of every shape under ``cell`` with ``place``
    (a child-frame point carried to the root frame) applied, walking only the
    stream's own placement records."""
    boxes = []
    for layer, datatype, (left, bottom, right, top) in _own_boxes(layout, cell):
        corners = [
            place(x, y)
            for x, y in ((left, bottom), (right, bottom), (right, top), (left, top))
        ]
        xs, ys = [x for x, _ in corners], [y for _, y in corners]
        boxes.append((layer, datatype, (min(xs), min(ys), max(xs), max(ys))))
    for record in _placements(gds, cell):
        for origin in _element_origins(record):

            def child_place(x, y, record=record, origin=origin, place=place):
                turned_x, turned_y = _turned(record, x, y)
                return place(origin[0] + turned_x, origin[1] + turned_y)

            boxes.extend(_placed_boxes(gds, layout, record["cell"], child_place))
    return boxes


def _rounded(boxes: list[tuple]) -> list[tuple]:
    return sorted(
        (layer, datatype, tuple(round(value) for value in box))
        for layer, datatype, box in boxes
    )


def test_own_records_state_the_decoded_transforms(gds):
    records = {r["cell"]: r for r in _placements(gds, "TOP") if not r["array"]}
    assert (records["LEAF"]["reflect_x"], records["LEAF"]["angle"]) == (True, 90.0)
    assert "magnification" not in records["LEAF"]
    assert (records["MAGCHILD"]["reflect_x"], records["MAGCHILD"]["angle"]) == (
        True,
        90.0,
    )
    assert records["MAGCHILD"]["magnification"] == 2.0
    assert (records["MIRY"]["reflect_x"], records["MIRY"]["angle"]) == (True, 180.0)
    assert "reflect_x" not in records["MID"]
    assert "angle" not in records["MID"]

    report = inspect_report(gds, shapes=False, labels=False)
    by_origin = {
        (round(entry["origin_um"][0] / DBU), round(entry["origin_um"][1] / DBU)): entry
        for entry in report["instances"]
    }
    for record in records.values():
        entry = by_origin[record["xy"][0:2]]
        reflect_x = record.get("reflect_x", False)
        angle = record.get("angle", 0.0)
        assert entry["reflect_x"] == reflect_x
        assert entry["angle"] == angle
        assert entry["magnification"] == record.get("magnification", 1.0)
        assert entry["mirror_y"] == (reflect_x and angle == 180.0)


def test_flattened_placements_reproduce_the_decoded_element_origins(gds):
    (array,) = [r for r in _placements(gds, "TOP") if r["array"]]
    assert (array["columns"], array["rows"]) == (3, 2)
    expected = sorted(_element_origins(array))
    assert len(expected) == 6

    report = inspect_report(gds, flattened=True, shapes=False, labels=False)
    placed = sorted(
        (entry["origin_um"][0] / DBU, entry["origin_um"][1] / DBU)
        for entry in report["instances"]
        if entry["cell"] == "LEAF" and entry["angle"] == 0.0
    )
    assert placed == expected


def test_own_array_record_grid_reproduces_the_decoded_elements(gds):
    (array,) = [r for r in _placements(gds, "TOP") if r["array"]]
    report = inspect_report(gds, shapes=False, labels=False)
    (record,) = [entry for entry in report["instances"] if "columns" in entry]

    grid = sorted(
        (
            record["origin_um"][0]
            + c * record["column_pitch_um"][0]
            + r * record["row_pitch_um"][0],
            record["origin_um"][1]
            + c * record["column_pitch_um"][1]
            + r * record["row_pitch_um"][1],
        )
        for c in range(record["columns"])
        for r in range(record["rows"])
    )
    decoded = sorted((x * DBU, y * DBU) for x, y in _element_origins(array))
    assert (record["columns"], record["rows"]) == (2, 3)
    assert grid == decoded


def _stream_boxes(gds: str) -> list[tuple]:
    """Every shape under TOP, placed by walking the stream's own records."""
    layout = kdb.Layout()
    layout.read(gds)
    return _rounded(_placed_boxes(gds, layout, "TOP", lambda x, y: (x, y)))


def _report_boxes(report: dict) -> list[tuple]:
    return [
        (
            shape["layer"],
            shape["datatype"],
            tuple(
                round(shape["bbox_um"][side] / DBU)
                for side in ("left", "bottom", "right", "top")
            ),
        )
        for shape in report["shapes"]
    ]


def test_flattened_shapes_match_an_independent_walk_of_the_stream_records(gds):
    expected = _stream_boxes(gds)
    assert len(expected) == 14

    report = inspect_report(gds, flattened=True, labels=False, instances=False)
    assert _report_boxes(report) == expected


def test_nested_reflection_rotation_and_magnification_compose(tmp_path):
    """TOP places WRAP reflected about x, then turned 90 degrees, at (10, 0);
    WRAP places MAG turned 90 degrees and magnified 2x at (2, 0). By the
    GDSII rule MAG's placement in TOP is a 2x reflection about x -- the turns
    cancel against the reflection -- at (10, 2): WRAP's transform carries
    MAG's origin to (0, 2). MAG's 1 x 0.5 um box therefore spans (10, 1)-(12,
    2) and its label at (0.1, 0.1) lands at (10.2, 1.8) um, i.e. (10200, 1800) dbu."""
    layout = kdb.Layout()
    layout.dbu = DBU
    metal = layout.layer(68, 20)
    labels = layout.layer(67, 20)
    mag = layout.create_cell("MAG")
    mag.shapes(metal).insert(kdb.Box(0, 0, 1000, 500))
    mag.shapes(labels).insert(kdb.Text("Q", kdb.Trans(kdb.Vector(100, 100))))
    wrap = layout.create_cell("WRAP")
    wrap.insert(
        kdb.CellInstArray(
            mag.cell_index(), kdb.ICplxTrans(2.0, 90.0, False, kdb.Vector(2000, 0))
        )
    )
    top = layout.create_cell("TOP")
    top.insert(
        kdb.CellInstArray(wrap.cell_index(), kdb.Trans(1, True, kdb.Vector(10000, 0)))
    )
    path = tmp_path / "nested.gds"
    layout.write(str(path))

    inner = inspect_report(str(path), cell="WRAP")
    assert inner["instances"] == [
        {
            "cell": "MAG",
            "origin_um": [2.0, 0.0],
            "magnification": 2.0,
            "angle": 90.0,
            "reflect_x": False,
            "mirror_y": False,
        }
    ]

    outer = inspect_report(str(path), flattened=True)
    assert outer["instances"] == [
        {
            "cell": "MAG",
            "origin_um": [10.0, 2.0],
            "magnification": 2.0,
            "angle": 0.0,
            "reflect_x": True,
            "mirror_y": False,
        },
        {
            "cell": "WRAP",
            "origin_um": [10.0, 0.0],
            "magnification": 1.0,
            "angle": 90.0,
            "reflect_x": True,
            "mirror_y": False,
        },
    ]
    assert [shape["bbox_um"] for shape in outer["shapes"]] == [
        {"left": 10.0, "bottom": 1.0, "right": 12.0, "top": 2.0}
    ]
    assert [
        (label["text"], label["x_um"], label["y_um"]) for label in outer["labels"]
    ] == [("Q", 10200 * DBU, 1800 * DBU)]
    assert _report_boxes(outer) == _stream_boxes(str(path))
