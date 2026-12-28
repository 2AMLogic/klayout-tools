"""LEF pin geometry that keeps each shape's outline (issue #11567).

:func:`klayout_tools.lef_header.parse_lef_macro_pin_ports` reports one bounding
box per ``PORT`` shape, which is exact for a ``RECT`` and not for a
``POLYGON``: an L-shaped landing has the bounding box of a full pad while its
centre lies on no metal. The I/O library loader selects a bond landing and
core-edge accesses, so it reads the same statements and keeps what the outline
says: each returned box is metal, and ``rectangle`` is true only when the
whole shape is that one box.

A rectilinear polygon that is not a rectangle is cut into horizontal slabs; a
polygon with a slanted edge yields nothing. Neither is ever a ``rectangle``.

A leaf of the ``klt chip`` verb group: it imports the LEF block readers only.
"""

from __future__ import annotations

import math
from typing import Any

from .lef_blocks import lef_statements, top_level_blocks
from .lef_header import PIN_RE, PORT_BLOCK_RE, PORT_STATEMENT_RE

Point = tuple[float, float]


def _coordinates(args: list[str]) -> list[float]:
    if args and args[0].upper() == "MASK":  # a mask index is never a coordinate
        args = args[2:]
    coords: list[float] = []
    for token in args:
        try:
            value = float(token)
        except ValueError:
            continue
        if not math.isfinite(value):
            return []
        coords.append(value)
    return coords


def _slabs(points: list[Point]) -> list[list[float]]:
    """A rectilinear polygon as boxes, one row per horizontal slab."""
    edges = list(zip(points, points[1:] + points[:1], strict=True))
    if any(a[0] != b[0] and a[1] != b[1] for a, b in edges):
        return []
    upright = [
        (a[0], min(a[1], b[1]), max(a[1], b[1]))
        for a, b in edges
        if a[0] == b[0] and a[1] != b[1]
    ]
    levels = sorted({y for _, y in points})
    boxes: list[list[float]] = []
    for y0, y1 in zip(levels, levels[1:], strict=False):
        xs = sorted(x for x, low, high in upright if low <= y0 and high >= y1)
        boxes += [[x0, y0, x1, y1] for x0, x1 in zip(xs[0::2], xs[1::2], strict=False)]
    return boxes


def _is_box(points: list[Point]) -> bool:
    """Whether the polygon fills its bounding box with axis-parallel edges."""
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    edges = list(zip(points, points[1:] + points[:1], strict=True))
    twice_area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges))
    bbox = (max(xs) - min(xs)) * (max(ys) - min(ys))
    return bbox > 0 and math.isclose(twice_area, 2 * bbox, rel_tol=1e-9)


def _shape_boxes(key: str, coords: list[float]) -> tuple[list[list[float]], bool]:
    """``(boxes of metal, whether the shape is one rectangle)``."""
    if key == "RECT" and len(coords) >= 4:
        x0, y0, x1, y1 = coords[:4]
        return [[min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]], True
    if key != "POLYGON" or len(coords) < 6 or len(coords) % 2:
        return [], False
    points = list(zip(coords[0::2], coords[1::2], strict=True))
    slabs = _slabs(points)
    if slabs and _is_box(points):
        xs, ys = coords[0::2], coords[1::2]
        return [[min(xs), min(ys), max(xs), max(ys)]], True
    return slabs, False


def _port_shapes(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    layer: str | None = None
    for keyword, raw_args in PORT_STATEMENT_RE.findall(body):
        key = keyword.upper()
        args = raw_args.split()
        if key == "LAYER":
            layer = args[0] if args else None
        elif layer and key in ("RECT", "POLYGON"):
            boxes, rectangle = _shape_boxes(key, _coordinates(args))
            out += [
                {"layer": layer, "bbox_um": box, "rectangle": rectangle}
                for box in boxes
            ]
    return out


def pin_shapes(text: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """``{macro: {pin: [{"layer", "bbox_um", "rectangle"}, ...]}}`` from raw
    LEF ``text``, in source order; a pin with no geometry maps to ``[]``."""
    macros: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for kind, name, body in top_level_blocks(lef_statements(text)):
        if kind != "MACRO":
            continue
        macros[name] = {
            pin: [
                shape
                for port in PORT_BLOCK_RE.findall(pin_body)
                for shape in _port_shapes(port)
            ]
            for pin, pin_body in PIN_RE.findall(body)
        }
    return macros


__all__ = ["pin_shapes"]
