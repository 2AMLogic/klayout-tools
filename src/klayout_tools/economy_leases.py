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

A selector is ``<instance>.<edge>`` or ``bbox.<edge>`` with ``<edge>`` one of
``left|right|bottom|top``. ``<instance>`` resolves against the child names
``--attribute`` reports in ``attribution.children[].name`` (``<cell>[<n>]``,
honouring ``--flatten-wrappers``): an exact name wins, otherwise the text is
an ``fnmatch`` glob and must match exactly one instance. ``bbox`` is the top
cell's own bbox.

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
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

from ._jsonnum import require_finite_number
from .economy_leaves import collect_leaf_placements

EDGES = ("left", "right", "bottom", "top")

_X_EDGES = frozenset(("left", "right"))
_TOP_KEYS = {"leases"}
_LEASE_KEYS = {"name", "between", "min_um", "max_um"}

_MAX_NAMES_IN_ERROR = 10


class Selector(NamedTuple):
    target: str
    edge: str

    def __str__(self) -> str:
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
        raise error_cls(
            f"{label}: selector {text!r} matches no instance in top cell {top!r}"
            f"{_known_instances(placements)}"
        )
    if len(names) > 1:
        raise error_cls(
            f"{label}: selector {text!r} is ambiguous (matches {', '.join(names)}); "
            "name one instance exactly"
        )
    return dict(placements)[names[0]]


def _coordinate(
    selector: Selector,
    placements: list[tuple[str, Any]],
    bbox: Any,
    label: str,
    top: str,
    error_cls: type[Exception],
) -> int:
    if selector.target == "bbox":
        return getattr(bbox, selector.edge)
    box = _instance_box(selector, placements, label, top, error_cls)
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
    the state the rest of the report measures (after any what-if edit).
    """
    placements = [
        (name, box)
        for name, _cell, box, _drawn in collect_leaf_placements(
            kdb, top_cell, lambda cell: 0.0, flatten_wrappers
        )
    ]
    rows = []
    for index, lease in enumerate(leases):
        label = _label(index, lease.name)
        first, second = (
            _coordinate(selector, placements, bbox, label, top_cell.name, error_cls)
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
