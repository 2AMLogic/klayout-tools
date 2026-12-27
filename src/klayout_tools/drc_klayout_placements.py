"""Top-cell locations for ``klayout``-engine DRC markers that a hierarchical
deck reports in a child cell (issue #11127): ``violations[].placement_count``
and ``violations[].top_bbox``.

The placements come from the input layout's instance tree, not from the RDB
report, whose ``<cells><references>`` lists one example reference per cell.

**Deep-mode cell variants.** When a deck operation depends on how a cell is
placed, KLayout splits the cell and names each part ``NAME:<variant>``
(``inv:m0``, ``inv:r90``, ``inv:r0*2``, ``inv:r0;r90`` after two splits). A
variant key is the placement's transform reduced to what that operation
depends on, and the report does not say which operation made the split: ``r0``
is "R0 only" after an edge-angle filter, but "R0, R180, M0 or M180" after an
x/y-anisotropic sizing. So a variant is resolved only when every reducer that
could have produced the sibling keys selects the same placements of this
layout; otherwise the marker gets ``None``/``None``. A bare numeric ``:1`` is
the entry written before the first split (KLayout renames it when a second
entry of that name appears), so it covers every placement.

Grid variants (``r0(-0.002,0)``, from deep-mode snapping) depend on a grid the
report does not record, so a report naming any leaves its variants unresolved.
"""

from __future__ import annotations

import re
from typing import Any

#: A placement class: (rotation in degrees, mirrored, magnification) of the
#: accumulated transform from the top cell, mirroring applied first.
_Class = tuple[float, bool, float]

#: One component of a variant key: ``r90``, ``m45``, ``r0*2``. ``m<a>`` is a
#: mirror at the axis ``a``, i.e. a mirrored rotation by ``2a``.
_VARIANT_KEY_RE = re.compile(r"([rm])(\d+(?:\.\d+)?)(?:\*(\d+(?:\.\d+)?))?")

#: What each KLayout variant reducer keeps of a placement class.
_REDUCERS = (
    lambda angle, mirror, mag: (angle, mirror, 1.0),  # orientation
    lambda angle, mirror, mag: (0.0, False, mag),  # magnification
    lambda angle, mirror, mag: (angle, mirror, mag),  # both
    lambda angle, mirror, mag: (angle % 180.0, False, mag),  # x/y anisotropy
)


def _class_of(angle: float, mirror: bool, mag: float) -> _Class:
    return (round(angle, 6) % 360.0, mirror, round(mag, 6))


def _parse_variant_key(text: str) -> _Class | None:
    match = _VARIANT_KEY_RE.fullmatch(text)
    if match is None:
        return None
    kind, angle, mag = match.groups()
    mirror = kind == "m"
    return _class_of(float(angle) * (2 if mirror else 1), mirror, float(mag or 1))


def _placements_by_cell(top_cell: Any) -> dict[int, dict[_Class, tuple[int, Any]]]:
    """``{cell index: {class: (count, first transform)}}`` for every cell
    placed under ``top_cell``; "first" is the lowest (x, y) displacement, so it
    does not depend on instance order. One top-down pass that never expands a
    regular array: its extreme member is always one of its four corners."""
    import klayout.db as kdb  # lazily, matching load_layout()'s own import

    def lowest(transforms: Any) -> Any:
        return min(transforms, key=lambda t: (t.disp.x, t.disp.y))

    layout = top_cell.layout()
    identity = _class_of(0.0, False, 1.0)
    placed = {top_cell.cell_index(): {identity: (1, kdb.ICplxTrans())}}
    for index in layout.each_cell_top_down():
        parents = placed.get(index)
        if parents is None:
            continue
        for inst in layout.cell(index).each_inst():
            array = inst.cell_inst
            if inst.is_regular_array():
                members = [
                    kdb.ICplxTrans(inst.a * i + inst.b * j) * inst.cplx_trans
                    for i in (0, inst.na - 1)
                    for j in (0, inst.nb - 1)
                ]
            else:  # a single instance, or an irregular (OASIS) repetition
                members = list(array.each_cplx_trans())
            child = placed.setdefault(inst.cell_index, {})
            for count, parent in parents.values():
                first = lowest(parent * member for member in members)
                key = _class_of(first.angle, first.is_mirror(), first.mag)
                total = count * array.size()
                if key in child:
                    total += child[key][0]
                    first = lowest((first, child[key][1]))
                child[key] = (total, first)
    return placed


def _variant_classes(
    variant: str, siblings: set[str], classes: set[_Class]
) -> set[_Class] | None:
    """The placement classes of ``variant`` (``;``-joined keys, one per split),
    given every variant of the same cell in the report, or ``None`` when the
    report does not determine them."""
    if variant == "1":
        return classes
    parts = variant.split(";")
    split_siblings = [s.split(";") for s in siblings if not s.isdigit()]
    for depth, part in enumerate(parts):
        target = _parse_variant_key(part)
        # Keys made by the same split: same history, one component deeper.
        keys = {
            _parse_variant_key(s[depth])
            for s in split_siblings
            if len(s) > depth and s[:depth] == parts[:depth]
        }
        if target is None or None in keys:
            return None
        answers = {
            frozenset(c for c in classes if reducer(*c) == target)
            for reducer in _REDUCERS
            if all(reducer(*key) == key for key in keys if key is not None)
        }
        if len(answers) != 1:
            return None
        classes = set(answers.pop())
    return classes or None


def _split_name(layout: Any, name: str) -> tuple[str, str | None] | None:
    """A marker's ``cell`` as ``(cell name, variant or None)``, or ``None``
    when it does not read as exactly one of the two in this layout."""
    base, colon, variant = name.rpartition(":")
    based = bool(colon) and layout.has_cell(base)
    if layout.has_cell(name):
        return None if based else (name, None)
    return (base, variant) if based else None


def _matched_placements(
    match: tuple[str, str | None] | None,
    top_cell: Any,
    placed: dict[int, dict[_Class, tuple[int, Any]]],
    variants: dict[str, set[str]],
    grid_split: bool,
) -> list[tuple[int, Any]]:
    """The ``(count, first transform)`` entries of ``placed`` that a
    :func:`_split_name` result covers, empty when they are not determined.
    ``variants`` holds every variant the report names, by cell name, and
    ``grid_split`` says whether any of them is a grid variant."""
    if match is None:
        return []
    base, variant = match
    index = top_cell.layout().cell(base).cell_index()
    if index == top_cell.cell_index() or index not in placed:
        return []
    by_class = placed[index]
    if variant is None:
        return list(by_class.values())
    if grid_split and variant != "1":
        return []
    classes = _variant_classes(variant, variants[base], set(by_class))
    return [by_class[c] for c in classes or ()]


def _place_child_cell_violations(
    violations: list[dict[str, Any]], top_cell: Any
) -> None:
    """Add ``placement_count`` and ``top_bbox`` to every violation whose
    ``cell`` is not ``top_cell``, in place. Both are ``None`` when the marker
    has no coordinates, its ``cell`` does not match exactly one layout cell
    placed under ``top_cell``, or its variant's placements are not determined.
    ``top_bbox`` is the marker's ``bbox`` under the first placement, the one
    giving the lowest (left, bottom, right, top)."""
    import klayout.db as kdb  # lazily, matching load_layout()'s own import

    children = [v for v in violations if v["cell"] != top_cell.name]
    if not children:
        return
    layout = top_cell.layout()
    placed = _placements_by_cell(top_cell)

    names = {v["cell"]: _split_name(layout, v["cell"]) for v in children}
    variants: dict[str, set[str]] = {}
    for match in names.values():
        if match is not None and match[1] is not None:
            variants.setdefault(match[0], set()).add(match[1])
    grid_split = any("(" in v for found in variants.values() for v in found)

    found = {
        name: _matched_placements(match, top_cell, placed, variants, grid_split)
        for name, match in names.items()
    }
    for violation in children:
        matched = found[violation["cell"]]
        box = violation["bbox"]
        located = matched and not (
            box["left"] == box["right"] and box["bottom"] == box["top"]
        )
        violation["placement_count"] = None
        violation["top_bbox"] = None
        if not located:
            continue
        marker = kdb.Box(box["left"], box["bottom"], box["right"], box["top"])
        boxes = [transform * marker for _, transform in matched]
        left, bottom, right, top = min(
            (b.left, b.bottom, b.right, b.top) for b in boxes
        )
        violation["placement_count"] = sum(count for count, _ in matched)
        violation["top_bbox"] = {
            "left": left,
            "bottom": bottom,
            "right": right,
            "top": top,
        }
