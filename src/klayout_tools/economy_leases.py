"""Named-clearance leases for ``klt economy --leases`` (issue #8991).

The AREA-EFF bounds are whole-bbox checks, so none of them can hold one
interior gap to its intended size: a dead-margin cap cannot see a gap that is
not at an edge, a largest-empty-region cap has to sit above every ordinary
gap elsewhere, and utilization averages a 90 um gap with a 6 um one. A
*lease* is the per-gap counterpart of ``--budget-um2`` -- a caller-supplied
bound the tool judges and records, so a neighbour that grows and pushes a gap
out is caught by name instead of by a creeping bbox.

``leases.json`` schema::

    {
      "leases": [
        {"name": "A|B", "between": ["A[0].right", "B[0].left"],
         "min_um": 8, "max_um": 18}
      ]
    }

A selector is ``<instance>.<edge>``, ``bbox.<edge>`` or
``ring:<layer>/<datatype>.inner.<edge>`` with ``<edge>`` one of
``left|right|bottom|top``. ``<instance>`` resolves against the child names
``--attribute`` reports in ``attribution.children[].name`` (``<cell>[<n>]``,
honouring ``--flatten-wrappers``): an exact name wins, otherwise the text is
an ``fnmatch`` glob and must match exactly one instance. ``bbox`` is the top
cell's own bbox.

``ring:`` (issue #8992) is the **inner** edge of a perimeter ring drawn in
the top cell: the merged top-cell-only geometry on ``<layer>/<datatype>``
must be exactly one polygon with exactly one hole, and the selector resolves
to the matching edge of that hole's bbox. It is read from the layout
directly, so it needs neither ``--attribute`` nor ``attribution``'s
gap-clipped ``drawn_components[]`` (which carry no name, and whose bbox is a
ring's outer extent anyway); a reserved annotation layer is honoured when it
is the one named. A layer the layout does not have, a layer with
no top-level shapes, or geometry that is not one polygon with one hole is an
error naming the lease and selector -- never a pass. A ring selector is
recognised by its whole form before the split at the last dot; any other
text is an instance selector, so a mistyped ring selector fails as an
unknown instance or edge, and the no-instance error points at the ring form
when the text begins with ``ring:``.

``measured_um`` is ``coordinate(second) - coordinate(first)``, signed and
taken in integer dbu: list the left/bottom instance's far edge first and the
right/top instance's near edge second for a positive clearance. Overlap
therefore reads negative. The verdict is ``below_min`` when the measurement
is under ``min_um``, ``above_max`` when it is over ``max_um``, else ``pass``
(bounds inclusive, each converted to dbu by rounding).

Known fragility: child names are ordinal-by-position, so an instance moved
past a same-cell sibling is renumbered; a glob (``OTA*``) is the stable form
when that can happen. ``fnmatch`` reads ``[0]`` as a character class, which
is why an exact name is always tried first.

Pure library; imports ``klayout.db`` lazily via the ``kdb`` argument so
argument parsing stays cheap (same convention as ``economy_whatif.py``).
"""

from __future__ import annotations

import json
import os
import re
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

from ._jsonnum import require_finite_number
from .economy_leaves import collect_leaf_placements

EDGES = ("left", "right", "bottom", "top")

_X_EDGES = frozenset(("left", "right"))
_RING_PREFIX = "ring:"
_RING_SELECTOR = re.compile(
    rf"{_RING_PREFIX}([0-9]+)/([0-9]+)\.inner\.({'|'.join(EDGES)})"
)
_RING_HINT = (
    f"; to select a ring's inner edge, write "
    f"{_RING_PREFIX}<layer>/<datatype>.inner.<edge>"
)
_KLAYOUT_MAX_LAYER = 2**31 - 1
_TOP_KEYS = {"leases"}
_LEASE_KEYS = {"name", "between", "min_um", "max_um"}

_MAX_NAMES_IN_ERROR = 10


class Selector(NamedTuple):
    """One lease endpoint: ``<instance>.<edge>`` or ``bbox.<edge>`` with
    ``ring`` unset, else ``ring:<layer>/<datatype>.inner.<edge>`` with
    ``ring`` the parsed ``(layer, datatype)``. ``target`` is the text before
    the edge, so ``str()`` echoes the selector as written."""

    target: str
    edge: str
    ring: tuple[int, int] | None = None

    def __str__(self) -> str:
        if self.ring is not None:
            return f"{self.target}.inner.{self.edge}"
        return f"{self.target}.{self.edge}"


class Lease(NamedTuple):
    name: str
    selectors: tuple[Selector, Selector]
    min_um: float | None
    max_um: float | None


def _label(index: int, name: Any) -> str:
    if isinstance(name, str) and name.strip():
        return f"lease {name!r} (leases[{index}])"
    return f"leases[{index}]"


def _read_entries(path: str, error_cls: type[Exception]) -> list[Any]:
    if not os.path.isfile(path):
        raise error_cls(f"leases file not found: {path}")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise error_cls(f"could not read leases file '{path}': {exc}") from exc
    if not isinstance(data, dict):
        raise error_cls("leases file must be a JSON object")
    unknown = sorted(set(data) - _TOP_KEYS)
    if unknown:
        raise error_cls(f"leases file has unknown key(s): {', '.join(unknown)}")
    entries = data.get("leases")
    if not isinstance(entries, list):
        raise error_cls("leases file must have a 'leases' list")
    return entries


def _parse_selector(selector: Any, where: str, error_cls: type[Exception]) -> Selector:
    if not isinstance(selector, str) or not selector:
        raise error_cls(f"{where} must be a non-empty '<instance>.<edge>' selector")
    ring = _RING_SELECTOR.fullmatch(selector)
    if ring is not None:
        layer, datatype, edge = ring.groups()
        return Selector(
            f"{_RING_PREFIX}{layer}/{datatype}", edge, (int(layer), int(datatype))
        )
    target, _, edge = selector.rpartition(".")
    if not target:
        raise error_cls(f"{where} {selector!r} is not '<instance>.<edge>'")
    if edge not in EDGES:
        raise error_cls(
            f"{where} {selector!r} has an unknown edge {edge!r} "
            f"(expected one of {'|'.join(EDGES)})"
        )
    return Selector(target, edge)


def _parse_between(
    between: Any, where: str, error_cls: type[Exception]
) -> tuple[Selector, Selector]:
    if not isinstance(between, list) or len(between) != 2:
        raise error_cls(f"{where}.between must be a list of two selectors")
    first = _parse_selector(between[0], f"{where}.between[0]", error_cls)
    second = _parse_selector(between[1], f"{where}.between[1]", error_cls)
    if (first.edge in _X_EDGES) != (second.edge in _X_EDGES):
        raise error_cls(
            f"{where}: {between[0]!r} and {between[1]!r} are not on the same axis "
            "(pair left/right with left/right, or bottom/top with bottom/top)"
        )
    return first, second


def _parse_bounds(
    entry: dict[str, Any], where: str, error_cls: type[Exception]
) -> tuple[float | None, float | None]:
    bounds: dict[str, float] = {}
    for key in ("min_um", "max_um"):
        if key in entry:
            bounds[key] = require_finite_number(
                entry[key],
                error_cls,
                f"{where}.{key}",
                number_message="{field} must be a number, got {value!r}",
                finite_message="{field} must be finite, got {value!r}",
            )
    if not bounds:
        raise error_cls(f"{where} needs at least one of min_um or max_um")
    lo, hi = bounds.get("min_um"), bounds.get("max_um")
    if lo is not None and hi is not None and lo > hi:
        raise error_cls(f"{where}: min_um ({lo!r}) must be <= max_um ({hi!r})")
    return lo, hi


def _parse_lease(
    entry: Any, index: int, seen: set[str], error_cls: type[Exception]
) -> Lease:
    where = f"leases[{index}]"
    if not isinstance(entry, dict):
        raise error_cls(f"{where} must be an object")
    extra = sorted(set(entry) - _LEASE_KEYS)
    if extra:
        raise error_cls(f"{where} has unknown key(s): {', '.join(extra)}")
    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        raise error_cls(f"{where}.name must be a non-empty string")
    label = _label(index, name)
    if name in seen:
        raise error_cls(f"{label} is named more than once")
    seen.add(name)
    selectors = _parse_between(entry.get("between"), label, error_cls)
    min_um, max_um = _parse_bounds(entry, label, error_cls)
    return Lease(name, selectors, min_um, max_um)


def load_leases(path: str, error_cls: type[Exception]) -> list[Lease]:
    """Read and validate a ``leases.json`` file; raise ``error_cls`` on any
    missing, unreadable, malformed or schema-violating input."""
    entries = _read_entries(path, error_cls)
    seen: set[str] = set()
    return [
        _parse_lease(entry, index, seen, error_cls)
        for index, entry in enumerate(entries)
    ]


def _known_instances(placements: list[tuple[str, Any]]) -> str:
    """The instance names a failed selector could have meant, capped at
    ``_MAX_NAMES_IN_ERROR`` (a placed block can hold thousands)."""
    if not placements:
        return " (it has no child instances)"
    names = [name for name, _ in placements]
    shown = ", ".join(names[:_MAX_NAMES_IN_ERROR])
    more = len(names) - _MAX_NAMES_IN_ERROR
    suffix = f" and {more} more" if more > 0 else ""
    return f" (instance names: {shown}{suffix})"


def _instance_box(
    selector: Selector,
    placements: list[tuple[str, Any]],
    label: str,
    top: str,
    error_cls: type[Exception],
) -> Any:
    target = selector.target
    names = [name for name, _ in placements if name == target]
    if not names:
        names = [name for name, _ in placements if fnmatchcase(name, target)]
    text = str(selector)
    if not names:
        hint = _RING_HINT if target.startswith(_RING_PREFIX) else ""
        raise error_cls(
            f"{label}: selector {text!r} matches no instance in top cell {top!r}"
            f"{_known_instances(placements)}{hint}"
        )
    if len(names) > 1:
        raise error_cls(
            f"{label}: selector {text!r} is ambiguous (matches {', '.join(names)}); "
            "name one instance exactly"
        )
    return dict(placements)[names[0]]


def _ring_hole_box(
    kdb: Any,
    top_cell: Any,
    ring: tuple[int, int],
    text: str,
    label: str,
    error_cls: type[Exception],
) -> Any:
    """Bbox (dbu) of the hole a ``ring:`` selector (``ring`` is its parsed
    ``(layer, datatype)``, ``text`` the selector as written) names.

    The region is the top cell's own shapes on the named layer, merged --
    ``--attribute``'s ``top_local`` restricted to one layer -- and it must be
    exactly one polygon with exactly one hole. ``holes()`` is counted before
    ``each_point_hole(0)`` because the latter crashes the interpreter rather
    than raising when the polygon has no such hole. A layer or datatype above
    ``_KLAYOUT_MAX_LAYER`` cannot be looked up, so it is reported like an
    absent layer.
    """
    layer, datatype = ring
    li = (
        None
        if max(ring) > _KLAYOUT_MAX_LAYER
        else top_cell.layout().find_layer(layer, datatype)
    )
    if li is None:
        raise error_cls(
            f"{label}: selector {text!r} names layer {layer}/{datatype}, "
            "which the layout does not have"
        )
    polygons = [
        polygon
        for polygon in kdb.Region(top_cell.shapes(li)).merged().each()
        if polygon.area() > 0
    ]
    need = (
        f"{label}: selector {text!r} needs exactly one polygon with exactly "
        f"one hole on layer {layer}/{datatype} in top cell {top_cell.name!r}"
    )
    if len(polygons) != 1:
        raise error_cls(f"{need}; found {len(polygons)} polygons")
    holes = polygons[0].holes()
    if holes != 1:
        raise error_cls(f"{need}; found a polygon with {holes or 'no'} holes")
    return kdb.Polygon(list(polygons[0].each_point_hole(0))).bbox()


def _coordinate(
    selector: Selector,
    kdb: Any,
    top_cell: Any,
    placements: list[tuple[str, Any]],
    bbox: Any,
    ring_boxes: dict[tuple[int, int], Any],
    label: str,
    error_cls: type[Exception],
) -> int:
    ring = selector.ring
    if ring is not None:
        if ring not in ring_boxes:
            ring_boxes[ring] = _ring_hole_box(
                kdb, top_cell, ring, str(selector), label, error_cls
            )
        return getattr(ring_boxes[ring], selector.edge)
    if selector.target == "bbox":
        return getattr(bbox, selector.edge)
    box = _instance_box(selector, placements, label, top_cell.name, error_cls)
    return getattr(box, selector.edge)


def _bound_dbu(
    bound: float | None,
    key: str,
    dbu: float,
    label: str,
    error_cls: type[Exception],
) -> int | None:
    """A request bound rounded to integer dbu, or ``None`` when omitted."""
    if bound is None:
        return None
    try:
        return round(bound / dbu)
    except OverflowError:
        raise error_cls(
            f"{label}: {key} ({bound!r}) is too large to express in dbu"
        ) from None


def _row(
    lease: Lease,
    first: int,
    second: int,
    dbu: float,
    label: str,
    error_cls: type[Exception],
) -> dict[str, Any]:
    measured = second - first
    lo = _bound_dbu(lease.min_um, "min_um", dbu, label, error_cls)
    hi = _bound_dbu(lease.max_um, "max_um", dbu, label, error_cls)
    status = "pass"
    if lo is not None and measured < lo:
        status = "below_min"
    elif hi is not None and measured > hi:
        status = "above_max"
    return {
        "name": lease.name,
        "between": [str(selector) for selector in lease.selectors],
        "measured_um": measured * dbu,
        "min_um": lease.min_um,
        "max_um": lease.max_um,
        "status": status,
    }


def leases_block(
    kdb: Any,
    top_cell: Any,
    bbox: Any,
    dbu: float,
    flatten_wrappers: bool,
    leases: list[Lease],
    error_cls: type[Exception],
) -> dict[str, Any]:
    """Judge ``leases`` (from :func:`load_leases`) against ``top_cell`` and
    return the report's ``leases`` block.

    Placements come from :func:`collect_leaf_placements` -- the same call
    ``--attribute`` makes -- so a selector names an instance exactly as
    ``attribution.children[].name`` does. ``bbox`` is the top cell's bbox in
    the state the rest of the report measures (after any what-if edit); a
    ``ring:`` selector is read from ``top_cell``'s own shapes in that state,
    once per layer.
    """
    placements = [
        (name, box)
        for name, _cell, box, _drawn in collect_leaf_placements(
            kdb, top_cell, lambda cell: 0.0, flatten_wrappers
        )
    ]
    ring_boxes: dict[tuple[int, int], Any] = {}
    rows = []
    for index, lease in enumerate(leases):
        label = _label(index, lease.name)
        first, second = (
            _coordinate(
                selector, kdb, top_cell, placements, bbox, ring_boxes, label, error_cls
            )
            for selector in lease.selectors
        )
        rows.append(_row(lease, first, second, dbu, label, error_cls))
    return {
        "leases": rows,
        "status": "pass" if all(row["status"] == "pass" for row in rows) else "fail",
    }


def attach_leases(
    report: dict[str, Any],
    kdb: Any,
    top_cell: Any,
    bbox: Any,
    dbu: float,
    flatten_wrappers: bool,
    leases: list[Lease] | None,
    error_cls: type[Exception],
) -> None:
    """Add the ``leases`` block to ``report`` when a leases file was given."""
    if leases is not None:
        report["leases"] = leases_block(
            kdb, top_cell, bbox, dbu, flatten_wrappers, leases, error_cls
        )
