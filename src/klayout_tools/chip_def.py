"""A DEF 5.8 writer for the chip stages (issue #11568): KLayout's Python API
exports no DEF.

It writes the subset ``place_and_route_gds_merge.read_routed_def`` consumes:
``DESIGN``, ``UNITS DISTANCE MICRONS 1000``, ``DIEAREA``, ``COMPONENTS``,
``PINS ... + LAYER ... + PLACED`` and ``BLOCKAGES``. Coordinates are integer
nanometres, so they are the database units written.

A leaf of the ``klt chip`` verb group: pure data in, text out.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .chip_model import Box


@dataclass(frozen=True)
class Component:
    name: str
    cell: str
    origin: tuple[int, int]
    orientation: str


@dataclass(frozen=True)
class DefPin:
    """One ``PINS`` entry: ``box`` in die coordinates on LEF layer ``layer``."""

    name: str
    net: str
    direction: str
    use: str
    layer: str
    box: Box


def _pin_lines(pins: list[DefPin]) -> Iterable[str]:
    seen: dict[str, int] = {}
    for pin in pins:
        count = seen.get(pin.name, 0)
        seen[pin.name] = count + 1
        # DEF names a further port of one pin "<pin>.extra<n>".
        name = f"{pin.name}.extra{count}" if count else pin.name
        x0, y0, x1, y1 = pin.box
        yield (
            f"- {name} + NET {pin.net} + DIRECTION {pin.direction} + USE {pin.use}\n"
            f"  + LAYER {pin.layer} ( 0 0 ) ( {x1 - x0} {y1 - y0} )\n"
            f"  + PLACED ( {x0} {y0} ) N ;"
        )


def render_def(
    design: str,
    die_area: Box,
    components: list[Component],
    pins: list[DefPin],
    blockages: Iterable[Box] = (),
) -> str:
    """The DEF text."""
    x0, y0, x1, y1 = die_area
    lines = [
        "VERSION 5.8 ;",
        'DIVIDERCHAR "/" ;',
        'BUSBITCHARS "[]" ;',
        f"DESIGN {design} ;",
        "UNITS DISTANCE MICRONS 1000 ;",
        f"DIEAREA ( {x0} {y0} ) ( {x1} {y1} ) ;",
        f"COMPONENTS {len(components)} ;",
    ]
    lines += [
        f"- {c.name} {c.cell} + PLACED ( {c.origin[0]} {c.origin[1]} ) "
        f"{c.orientation} ;"
        for c in components
    ]
    lines += ["END COMPONENTS", f"PINS {len(pins)} ;"]
    lines += _pin_lines(pins)
    lines.append("END PINS")
    boxes = list(blockages)
    if boxes:
        lines.append(f"BLOCKAGES {len(boxes)} ;")
        lines += [
            f"- PLACEMENT RECT ( {b[0]} {b[1]} ) ( {b[2]} {b[3]} ) ;" for b in boxes
        ]
        lines.append("END BLOCKAGES")
    lines.append("END DESIGN")
    return "\n".join(lines) + "\n"


__all__ = ["Component", "DefPin", "render_def"]
