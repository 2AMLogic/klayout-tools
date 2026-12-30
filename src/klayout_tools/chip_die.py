"""The ``klt.chip.die/1`` die description (issue #11568): the only source of
slot geometry.

:func:`load_die` validates a document (``docs/schemas/chip-die.schema.json``,
design note section 3.1) and returns a :class:`Die` in integer nanometres. A
structurally invalid document is a :class:`~.chip_model.ChipError`; a document
that contradicts itself (a slot outside the outline, a pad slot the die lacks,
a name used twice) is a ``chip.die_inconsistent`` finding (section 3.4).

A leaf of the ``klt chip`` verb group: no file is opened, no ``klayout.db``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from .chip_model import (
    IDENTIFIER_PATTERN,
    ORIENTATIONS,
    Box,
    ChipError,
    array,
    strict_object,
    text,
    to_nm,
    um_box,
)
from .io_library_description import finding

DIE_SCHEMA = "klt.chip.die/1"
SIDES = ("S", "E", "N", "W")


@dataclass(frozen=True)
class PadSlot:
    name: str
    side: str
    center: tuple[int, int]
    mirror: bool = False


@dataclass(frozen=True)
class CornerSlot:
    name: str
    origin: tuple[int, int]
    orientation: str


@dataclass(frozen=True)
class BlockSlot:
    name: str
    outline: Box
    pad_slots: tuple[str, ...]
    blockages: tuple[Box, ...] = ()


@dataclass(frozen=True)
class Die:
    name: str
    outline: Box
    grid: int
    pad_slots: dict[str, PadSlot]
    corner_slots: tuple[CornerSlot, ...]
    block_slots: dict[str, BlockSlot]


class _Coordinates:
    """Converts die coordinates, rejecting one off the grid: the file's values
    are never rounded."""

    def __init__(self, grid: int):
        self.grid = grid

    def value(self, raw: Any, where: str) -> int:
        nm = to_nm(raw, where)
        if nm % self.grid:
            raise ChipError(f"{where}: {raw} um is not a multiple of grid_um")
        return nm

    def point(self, raw: Any, where: str) -> tuple[int, int]:
        items = array(raw, where)
        if len(items) != 2:
            raise ChipError(f"{where}: expected [x, y]")
        return self.value(items[0], where), self.value(items[1], where)

    def box(self, raw: Any, where: str) -> Box:
        items = array(raw, where)
        if len(items) != 4:
            raise ChipError(f"{where}: expected [x0, y0, x1, y1]")
        x0, y0, x1, y1 = (self.value(v, where) for v in items)
        if x1 <= x0 or y1 <= y0:
            raise ChipError(f"{where}: needs x1 > x0 and y1 > y0")
        return x0, y0, x1, y1


def _pad_slot(raw: Any, where: str, coords: _Coordinates) -> PadSlot:
    item = strict_object(raw, where, ("name", "side", "center_um"), ("mirror",))
    if item["side"] not in SIDES:
        raise ChipError(f"{where}.side: expected one of N, E, S, W")
    mirror = item.get("mirror", False)
    if not isinstance(mirror, bool):
        raise ChipError(f"{where}.mirror: expected a boolean")
    return PadSlot(
        name=text(item["name"], f"{where}.name", IDENTIFIER_PATTERN),
        side=item["side"],
        center=coords.point(item["center_um"], f"{where}.center_um"),
        mirror=mirror,
    )


def _corner_slot(raw: Any, where: str, coords: _Coordinates) -> CornerSlot:
    item = strict_object(raw, where, ("name", "origin_um", "orientation"))
    if item["orientation"] not in ORIENTATIONS:
        raise ChipError(
            f"{where}.orientation: expected one of {', '.join(ORIENTATIONS)}"
        )
    return CornerSlot(
        name=text(item["name"], f"{where}.name", IDENTIFIER_PATTERN),
        origin=coords.point(item["origin_um"], f"{where}.origin_um"),
        orientation=item["orientation"],
    )


def _block_slot(raw: Any, where: str, coords: _Coordinates) -> BlockSlot:
    item = strict_object(
        raw, where, ("name", "outline_um", "pad_slots"), ("blockages_um",)
    )
    pads = array(item["pad_slots"], f"{where}.pad_slots", minimum=1)
    blockages = array(item.get("blockages_um", []), f"{where}.blockages_um")
    return BlockSlot(
        name=text(item["name"], f"{where}.name"),
        outline=coords.box(item["outline_um"], f"{where}.outline_um"),
        pad_slots=tuple(text(p, f"{where}.pad_slots[]") for p in pads),
        blockages=tuple(
            coords.box(b, f"{where}.blockages_um[{i}]") for i, b in enumerate(blockages)
        ),
    )


def _inconsistent(
    findings: list, message: str, *subjects: tuple[str, str], box: Box | None = None
) -> None:
    findings.append(
        finding(
            "chip.die_inconsistent",
            message,
            *subjects,
            location_um=um_box(box) if box else None,
        )
    )


def _repeated(names: list[str]) -> list[str]:
    return sorted(name for name, count in Counter(names).items() if count > 1)


def _check_consistency(die: Die, pads: list, corners: list, blocks: list) -> list:
    findings: list[dict[str, Any]] = []
    for name in _repeated([p.name for p in pads] + [c.name for c in corners]):
        _inconsistent(findings, f"die slot name '{name}' is used twice", ("slot", name))
    for name in _repeated([b.name for b in blocks]):
        _inconsistent(
            findings, f"block slot name '{name}' is used twice", ("slot", name)
        )
    x0, y0, x1, y1 = die.outline
    for pad in pads:
        x, y = pad.center
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            _inconsistent(
                findings,
                f"pad slot '{pad.name}' lies outside the die outline",
                ("slot", pad.name),
            )
    for block in blocks:
        box = block.outline
        if box[0] < x0 or box[1] < y0 or box[2] > x1 or box[3] > y1:
            _inconsistent(
                findings,
                f"block slot '{block.name}' lies outside the die outline",
                ("slot", block.name),
                box=box,
            )
        for name in block.pad_slots:
            if name not in die.pad_slots:
                _inconsistent(
                    findings,
                    f"block slot '{block.name}' names pad slot '{name}', which "
                    "the die lacks",
                    ("slot", block.name),
                    ("pad", name),
                )
        for name in _repeated(list(block.pad_slots)):
            _inconsistent(
                findings,
                f"block slot '{block.name}' names pad slot '{name}' twice",
                ("slot", block.name),
                ("pad", name),
            )
    return findings


def load_die(data: Any) -> tuple[Die, list[dict[str, Any]]]:
    """``(die, findings)`` of a decoded ``klt.chip.die/1`` document."""
    doc = strict_object(
        data,
        "die",
        (
            "schema",
            "name",
            "outline_um",
            "grid_um",
            "pad_slots",
            "corner_slots",
            "block_slots",
        ),
        ("provenance", "notes"),
    )
    if doc["schema"] != DIE_SCHEMA:
        raise ChipError(f"die.schema: expected '{DIE_SCHEMA}', got {doc['schema']!r}")
    if "provenance" in doc:
        strict_object(
            doc["provenance"], "die.provenance", (), ("source", "revision", "fetched")
        )
    for note in array(doc.get("notes", []), "die.notes"):
        if not isinstance(note, str):
            raise ChipError("die.notes[]: expected a string")
    grid = to_nm(doc["grid_um"], "die.grid_um")
    if grid <= 0:
        raise ChipError("die.grid_um: must be positive")
    coords = _Coordinates(grid)
    pads = [
        _pad_slot(p, f"die.pad_slots[{i}]", coords)
        for i, p in enumerate(array(doc["pad_slots"], "die.pad_slots", minimum=1))
    ]
    corners = [
        _corner_slot(c, f"die.corner_slots[{i}]", coords)
        for i, c in enumerate(array(doc["corner_slots"], "die.corner_slots"))
    ]
    if len(corners) > 4:
        raise ChipError("die.corner_slots: at most 4 corner slots")
    blocks = [
        _block_slot(b, f"die.block_slots[{i}]", coords)
        for i, b in enumerate(array(doc["block_slots"], "die.block_slots"))
    ]
    die = Die(
        name=text(doc["name"], "die.name"),
        outline=coords.box(doc["outline_um"], "die.outline_um"),
        grid=grid,
        pad_slots={p.name: p for p in pads},
        corner_slots=tuple(corners),
        block_slots={b.name: b for b in blocks},
    )
    return die, _check_consistency(die, pads, corners, blocks)


__all__ = [
    "DIE_SCHEMA",
    "SIDES",
    "BlockSlot",
    "CornerSlot",
    "Die",
    "PadSlot",
    "load_die",
]
