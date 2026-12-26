"""Parse placement geometry and constraints in database units.

Footprint bounds round outward. Exact displacements and input origins retain
fractional DBU until the solver checks the placement lattice.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor
from typing import Any, NamedTuple

from ._jsonnum import is_finite_number

AXES = ("x", "y")
AXIS_INDEX = {"x": 0, "y": 1}
PERPENDICULAR = {"x": "y", "y": "x"}
_EDGES = frozenset({"left", "right", "top", "bottom"})
_EDGE_AXIS = {"left": "x", "right": "x", "bottom": "y", "top": "y"}
_ALIGN_MODES = {
    "x": frozenset({"left", "center", "right"}),
    "y": frozenset({"bottom", "center", "top"}),
}
_SYM_AXIS = {"vertical": "x", "horizontal": "y"}

Pair = tuple[str, str]
Coordinate = int | Fraction
Point = tuple[Coordinate, Coordinate]
Pos = dict[str, Point]


class Infeasible(Exception):
    """The constraint set of one compaction pass admits no placement."""


class Box(NamedTuple):
    """A footprint's local bbox in database units: ``x0``, ``y0``, ``x1``, ``y1``."""

    x0: int
    y0: int
    x1: int
    y1: int


@dataclass(frozen=True)
class Symmetry:
    """A resolved symmetry group: ``pairs`` with the lower member first."""

    axis: str
    pairs: tuple[Pair, ...]
    centered: tuple[str, ...]


@dataclass(frozen=True)
class PlacementCandidate:
    """One placement: an origin per footprint and its enclosing span."""

    origins: dict[str, dict[str, float]]
    width_um: float
    height_um: float
    area_um2: float


@dataclass(frozen=True)
class CompactionProblem:
    """Everything the solver needs, in database units.

    Each entry in ``floor`` requires separation on at least one axis.
    Only declared containments can omit that requirement. The lower edge
    of the input layout bounds the search on each axis.
    """

    ids: tuple[str, ...]
    boxes: dict[str, Box]
    dbu: Fraction
    grid: int
    clearance: dict[str, int]
    floor: dict[Pair, int]
    order: dict[str, tuple[str, ...]]
    rank: dict[str, dict[str, int]]
    pins: Pos
    abutments: dict[str, list[tuple[str, str, int]]]
    equalities: dict[str, list[tuple[str, str, Coordinate]]]
    groups: tuple[Symmetry, ...]
    obstacles: tuple[tuple[Box, int], ...]
    baseline: Pos
    anchor: dict[str, int]


def key(a: str, b: str) -> Pair:
    return (a, b) if a <= b else (b, a)


def low(box: Box, axis: str) -> int:
    return box[AXIS_INDEX[axis]]


def high(box: Box, axis: str) -> int:
    return box[AXIS_INDEX[axis] + 2]


def align_edge(box: Box, axis: str, mode: str) -> Coordinate:
    """The exact edge or centre in DBU, including half-DBU centres."""
    if mode in ("left", "bottom"):
        return low(box, axis)
    if mode == "center":
        return Fraction(low(box, axis) + high(box, axis), 2)
    return high(box, axis)


def separation(a: Point, b: Point) -> Coordinate:
    """Signed gap between two extents; negative means overlap."""
    return max(b[0] - a[1], a[0] - b[1])


def extent(p: CompactionProblem, pos: Pos, name: str, axis: str) -> Point:
    """The placed extent of ``name`` on ``axis``."""
    i = AXIS_INDEX[axis]
    return p.boxes[name][i] + pos[name][i], p.boxes[name][i + 2] + pos[name][i]


def active(
    p: CompactionProblem, axis: str, pos: Pos, a: str, b: str, floor: int
) -> bool:
    """``a``/``b`` are closer than their floor on the axis across ``axis``,
    so the ordering on ``axis`` must separate them."""
    perp = PERPENDICULAR[axis]
    return separation(extent(p, pos, a, perp), extent(p, pos, b, perp)) < floor


def _number(value: Any, where: str) -> Fraction:
    if not is_finite_number(value):
        raise ValueError(f"{where} must be a finite number, got {value!r}")
    return Fraction(str(value))


def _length(value: Any, where: str, dbu: Fraction) -> int:
    """A non-negative micrometre distance as a lower bound in database units."""
    exact = _number(value, where)
    if exact < 0:
        raise ValueError(f"{where} must be >= 0")
    return ceil(exact / dbu)


def _field(entry: Any, name: str, where: str, default: Any = None) -> Any:
    """One constraint field from a dataclass or a mapping; ``default`` when
    absent, an error when absent with no default."""
    value = (
        entry.get(name, default)
        if isinstance(entry, dict)
        else getattr(entry, name, default)
    )
    if value is None:
        raise ValueError(f"{where}.{name} is required")
    return value


def _box(bbox: Any, where: str, dbu: Fraction) -> Box:
    """A local bbox in database units, rounded outward so it still encloses
    the footprint when an edge is off the database grid."""
    if not isinstance(bbox, dict):
        raise ValueError(f"{where} must be a bbox object")
    values = [
        _number(_field(bbox, k, where), f"{where}.{k}") / dbu
        for k in ("x0", "y0", "x1", "y1")
    ]
    if values[0] > values[2] or values[1] > values[3]:
        raise ValueError(f"{where} must have x0 <= x1 and y0 <= y1")
    return Box(floor(values[0]), floor(values[1]), ceil(values[2]), ceil(values[3]))


class _Builder:
    """Collects the parsed constraints while ``build_problem`` validates them."""

    def __init__(
        self, footprints: dict[str, Any], origins: dict[str, Any], dbu: Fraction
    ) -> None:
        if not isinstance(footprints, dict) or not footprints:
            raise ValueError("footprints must be a non-empty {id: bbox} mapping")
        self.dbu = dbu
        self.ids = tuple(footprints)
        if any(not isinstance(n, str) or not n for n in self.ids):
            raise ValueError("footprint ids must be non-empty strings")
        self.known = set(self.ids)
        self.boxes = {
            n: _box(footprints[n], f"footprints[{n!r}]", dbu) for n in self.ids
        }
        if not isinstance(origins, dict) or set(origins) != self.known:
            raise ValueError("origins must hold exactly the footprint ids")
        self.baseline: Pos = {n: self._origin(origins[n], n) for n in self.ids}
        self.clearance: dict[str, int] = {}
        self.channels: dict[Pair, int] = {}
        self.equalities: dict[str, list[tuple[str, str, Coordinate]]] = {
            ax: [] for ax in AXES
        }
        self.abutments: dict[str, list[tuple[str, str, int]]] = {ax: [] for ax in AXES}
        self.groups: list[Symmetry] = []

    def _origin(self, origin: Any, name: str) -> Point:
        where = f"origins[{name!r}]"
        return (
            _number(_field(origin, "x", where), f"{where}.x") / self.dbu,
            _number(_field(origin, "y", where), f"{where}.y") / self.dbu,
        )

    def pair(self, entry: Any, where: str) -> Pair:
        a, b = _field(entry, "a", where), _field(entry, "b", where)
        if a not in self.known or b not in self.known:
            raise ValueError(f"{where} names an unknown footprint")
        if a == b:
            raise ValueError(f"{where} must name two different footprints")
        return a, b


def _floors(b: _Builder, clearance_um: Any, channel_floors: Iterable[Any]) -> None:
    """The pair floor: the larger declared clearance, or a channel demand."""
    if clearance_um is not None and (
        not isinstance(clearance_um, dict) or set(clearance_um) - b.known
    ):
        raise ValueError("clearance_um must map existing footprint ids to clearances")
    for name in b.ids:
        b.clearance[name] = _length(
            (clearance_um or {}).get(name, 0.0), f"clearance_um[{name!r}]", b.dbu
        )
    for n, entry in enumerate(channel_floors):
        where = f"channel_floors[{n}]"
        width = _length(_field(entry, "width_um", where), f"{where}.width_um", b.dbu)
        pair = key(*b.pair(entry, where))
        b.channels[pair] = max(b.channels.get(pair, 0), width)


def _abutments(b: _Builder, entries: Iterable[Any]) -> None:
    """``b`` sits exactly ``gap_um`` past ``a``'s edge: an equality."""
    for n, entry in enumerate(entries):
        where = f"abutments[{n}]"
        a, other = b.pair(entry, where)
        edge = _field(entry, "edge", where)
        if edge not in _EDGES:
            raise ValueError(f"{where}.edge must be one of {', '.join(sorted(_EDGES))}")
        gap = _length(_field(entry, "gap_um", where), f"{where}.gap_um", b.dbu)
        axis = _EDGE_AXIS[edge]
        before, after = (other, a) if edge in ("left", "bottom") else (a, other)
        b.abutments[axis].append((before, after, gap))


def _alignments(b: _Builder, entries: Iterable[Any]) -> None:
    """Every member after the first shares the first one's ``mode`` edge."""
    for n, entry in enumerate(entries):
        where = f"alignments[{n}]"
        axis, mode = _field(entry, "axis", where), _field(entry, "mode", where)
        modes = sorted(
            _ALIGN_MODES.get(axis, ("bottom", "center", "top", "left", "right"))
        )
        if axis not in AXES or mode not in _ALIGN_MODES[axis]:
            raise ValueError(f"{where}: axis must be x or y and mode one of {modes}")
        members = _field(entry, "members", where)
        if (
            not isinstance(members, (tuple, list))
            or not members
            or any(m not in b.known for m in members)
        ):
            raise ValueError(
                f"{where}.members must be a non-empty array of footprint ids"
            )
        for member in members[1:]:
            weight = align_edge(b.boxes[members[0]], axis, mode) - align_edge(
                b.boxes[member], axis, mode
            )
            b.equalities[axis].append((members[0], member, weight))


def _fixed_offsets(b: _Builder, entries: Iterable[Any]) -> None:
    for n, entry in enumerate(entries):
        where = f"fixed_offsets[{n}]"
        a, other = b.pair(entry, where)
        for axis, name in (("x", "dx_um"), ("y", "dy_um")):
            delta = _number(_field(entry, name, where), f"{where}.{name}") / b.dbu
            b.equalities[axis].append((a, other, delta))


def _symmetry(b: _Builder, entry: Any, where: str, seen: set[str]) -> Symmetry:
    axis = _field(entry, "axis", where)
    if axis not in _SYM_AXIS:
        raise ValueError(f"{where}.axis must be one of {', '.join(sorted(_SYM_AXIS))}")
    raw = _field(entry, "pairs", where, ())
    centered = _field(entry, "centered", where, ())
    if not isinstance(raw, (list, tuple)) or not isinstance(centered, (list, tuple)):
        raise ValueError(f"{where}.pairs and .centered must be arrays")
    pairs = tuple(b.pair(pr, where) for pr in raw)
    centered = tuple(str(name) for name in centered)
    for name in [n for pr in pairs for n in pr] + list(centered):
        if name not in b.known or name in seen:
            raise ValueError(
                f"{where}: {name!r} is unknown or already in a symmetry group"
            )
        seen.add(name)
    ax = _SYM_AXIS[axis]
    rank = {name: i for i, name in enumerate(_derived_order(b, ax))}
    oriented = tuple((a, c) if rank[a] < rank[c] else (c, a) for a, c in pairs)
    return Symmetry(ax, oriented, centered)


def _symmetry_groups(b: _Builder, entries: Iterable[Any]) -> None:
    seen: set[str] = set()
    for n, entry in enumerate(entries):
        b.groups.append(_symmetry(b, entry, f"symmetry[{n}]", seen))


def _nested(b: _Builder, outer: str, inner: str) -> bool:
    """``inner`` lies entirely inside ``outer`` in the baseline placement."""
    return all(
        low(b.boxes[outer], ax) + b.baseline[outer][AXIS_INDEX[ax]]
        <= low(b.boxes[inner], ax) + b.baseline[inner][AXIS_INDEX[ax]]
        and high(b.boxes[inner], ax) + b.baseline[inner][AXIS_INDEX[ax]]
        <= high(b.boxes[outer], ax) + b.baseline[outer][AXIS_INDEX[ax]]
        for ax in AXES
    )


def _nesting(b: _Builder, entries: Iterable[Any]) -> set[Pair]:
    """Preserve the baseline translation only for explicitly declared containment."""
    nested = set()
    for n, entry in enumerate(entries):
        where = f"containments[{n}]"
        outer, inner = (_field(entry, field, where) for field in ("outer", "inner"))
        if outer not in b.known or inner not in b.known or outer == inner:
            raise ValueError(f"{where} must name two different existing footprints")
        if not _nested(b, outer, inner):
            raise ValueError(
                f"{where}: {inner!r} must be inside {outer!r} in the baseline"
            )
        nested.add(key(outer, inner))
        for i, ax in enumerate(AXES):
            delta = b.baseline[inner][i] - b.baseline[outer][i]
            b.equalities[ax].append((outer, inner, delta))
    return nested


def _pair_floors(b: _Builder, nested: set[Pair]) -> dict[Pair, int]:
    """Abutments can override foreign clearance. Channel demand always applies."""
    abutted = {key(a, c) for items in b.abutments.values() for a, c, _ in items}
    floors = {}
    for i, a in enumerate(b.ids):
        for other in b.ids[i + 1 :]:
            pair = key(a, other)
            channel = b.channels.get(pair, 0)
            if pair in nested and not channel:
                continue
            clearance = (
                0 if pair in abutted else max(b.clearance[a], b.clearance[other])
            )
            floors[pair] = max(clearance, channel)
    return floors


def _derived_order(b: _Builder, axis: str) -> tuple[str, ...]:
    """The order read off the current placement: lower edge, then the edge
    across the axis, then the id."""

    def sort_key(name: str) -> tuple[Coordinate, Coordinate, str]:
        i, j = AXIS_INDEX[axis], AXIS_INDEX[PERPENDICULAR[axis]]
        return (
            b.boxes[name][i] + b.baseline[name][i],
            b.boxes[name][j] + b.baseline[name][j],
            name,
        )

    return tuple(sorted(b.ids, key=sort_key))


def _order(given: Any, b: _Builder, axis: str) -> tuple[str, ...]:
    if given is None:
        return _derived_order(b, axis)
    try:
        order = tuple(given)
        valid = not isinstance(given, str) and sorted(order) == sorted(b.ids)
    except TypeError:
        valid = False
    if not valid:
        raise ValueError(f"order_{axis} must list every footprint id exactly once")
    return order


def _obstacles(entries: Iterable[Any], dbu: Fraction) -> tuple[tuple[Box, int], ...]:
    parsed = []
    for n, entry in enumerate(entries):
        where = f"obstacles[{n}]"
        box = _box(
            {k: _field(entry, k, where) for k in ("x0", "y0", "x1", "y1")}, where, dbu
        )
        clearance = _length(
            _field(entry, "clearance_um", where, 0.0), f"{where}.clearance_um", dbu
        )
        parsed.append((box, clearance))
    return tuple(parsed)


def build_problem(
    footprints: dict[str, Any], origins: dict[str, Any], options: dict[str, Any]
) -> CompactionProblem:
    """Validate the request in ``options`` (the keyword arguments of
    :func:`klayout_tools.placement_compaction.solve_compaction`) and convert
    it to database units. Raises ``ValueError`` for malformed input."""
    dbu = _number(options["dbu_um"], "dbu_um")
    if dbu <= 0:
        raise ValueError("dbu_um must be > 0")
    b = _Builder(footprints, origins, dbu)
    _floors(b, options["clearance_um"], options["channel_floors"])
    _abutments(b, options["abutments"])
    _alignments(b, options["alignments"])
    _fixed_offsets(b, options["fixed_offsets"])
    _symmetry_groups(b, options["symmetry"])
    nested = _nesting(b, options["containments"])
    ratio = _number(options["grid_um"], "grid_um") / dbu
    if ratio < 0:
        raise ValueError("grid_um must be >= 0")
    # If grid / DBU = m/n in lowest terms, m DBU is the first common tick.
    grid = max(1, ratio.numerator)
    order = {axis: _order(options[f"order_{axis}"], b, axis) for axis in AXES}
    pinned = options["pinned"]
    if (
        isinstance(pinned, str)
        or not isinstance(pinned, (set, frozenset))
        or pinned - b.known
    ):
        raise ValueError("pinned must be a set of existing footprint ids")
    return CompactionProblem(
        b.ids,
        b.boxes,
        dbu,
        grid,
        b.clearance,
        _pair_floors(b, nested),
        order,
        {axis: {name: n for n, name in enumerate(seq)} for axis, seq in order.items()},
        {name: b.baseline[name] for name in pinned},
        b.abutments,
        b.equalities,
        tuple(b.groups),
        _obstacles(options["obstacles"], dbu),
        b.baseline,
        {
            axis: ceil(
                min(
                    low(b.boxes[n], axis) + b.baseline[n][AXIS_INDEX[axis]]
                    for n in b.ids
                )
            )
            for axis in AXES
        },
    )
