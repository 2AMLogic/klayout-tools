"""Parsed, integer-DBU form of a :mod:`klayout_tools.placement_compaction`
request (issue #11306).

:class:`CompactionProblem` is what the solver in
:mod:`klayout_tools.placement_compaction_solver` reads: oriented local
footprints, the current origins, and every constraint already converted to
whole database units with :func:`build_problem`'s validation done. Split
from the entry point to keep each module under the file-size ceiling.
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
Pos = dict[str, tuple[int, int]]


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
    declared: frozenset[Pair]
    centered: tuple[str, ...]
    members: frozenset[str]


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

    ``floor`` is each pair's clearance floor; ``linked`` pairs keep an exact
    relation and take no floor; ``equalities[axis]`` holds ``b - a == weight``
    triples; ``anchor`` is the baseline's lower edge on each axis, on the grid.
    """

    ids: tuple[str, ...]
    boxes: dict[str, Box]
    dbu: Fraction
    grid: int
    clearance: dict[str, int]
    floor: dict[Pair, int]
    order: dict[str, tuple[str, ...]]
    rank: dict[str, dict[str, int]]
    pins: dict[str, tuple[int, int]]
    linked: frozenset[Pair]
    equalities: dict[str, list[tuple[str, str, int]]]
    groups: tuple[Symmetry, ...]
    obstacles: tuple[tuple[Box, int], ...]
    baseline: Pos
    anchor: dict[str, int]


def cdiv(a: int, b: int) -> int:
    return -((-a) // b)


def snap_up(value: int, grid: int) -> int:
    """``value`` rounded up to a multiple of ``grid``: the one rounding the
    solver applies, so a floor or an exact gap never shrinks."""
    return -((-value) // grid) * grid


def key(a: str, b: str) -> Pair:
    return (a, b) if a <= b else (b, a)


def low(box: Box, axis: str) -> int:
    return box[AXIS_INDEX[axis]]


def high(box: Box, axis: str) -> int:
    return box[AXIS_INDEX[axis] + 2]


def align_edge(box: Box, axis: str, mode: str) -> int:
    """The box's ``mode`` coordinate on ``axis`` (a centre rounds up)."""
    if mode in ("left", "bottom"):
        return low(box, axis)
    return (
        cdiv(low(box, axis) + high(box, axis), 2)
        if mode == "center"
        else high(box, axis)
    )


def separation(a: tuple[int, int], b: tuple[int, int]) -> int:
    """Signed gap between two extents; negative means overlap."""
    return max(b[0] - a[1], a[0] - b[1])


def extent(p: CompactionProblem, pos: Pos, name: str, axis: str) -> tuple[int, int]:
    """The placed extent of ``name`` on ``axis``."""
    i = AXIS_INDEX[axis]
    return p.boxes[name][i] + pos[name][i], p.boxes[name][i + 2] + pos[name][i]


def active(p: CompactionProblem, axis: str, pos: Pos, a: str, b: str) -> bool:
    """``a``/``b`` are closer than their floor on the axis across ``axis``,
    so the ordering on ``axis`` must separate them."""
    perp = PERPENDICULAR[axis]
    return (
        separation(extent(p, pos, a, perp), extent(p, pos, b, perp))
        < p.floor[key(a, b)]
    )


def _number(value: Any, where: str) -> Fraction:
    if not is_finite_number(value):
        raise ValueError(f"{where} must be a finite number, got {value!r}")
    return Fraction(str(value))


def _dbu(value: Any, where: str, dbu: Fraction, mode: str = "ceil") -> int:
    scaled = _number(value, where) / dbu
    return round(scaled) if mode == "round" else ceil(scaled)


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
        self.baseline = {n: self._origin(origins[n], n) for n in self.ids}
        self.clearance: dict[str, int] = {}
        self.floor: dict[Pair, int] = {
            key(a, b): 0 for n, a in enumerate(self.ids) for b in self.ids[n + 1 :]
        }
        self.equalities: dict[str, list[tuple[str, str, int]]] = {ax: [] for ax in AXES}
        self.linked: set[Pair] = set()
        self.groups: list[Symmetry] = []

    def _origin(self, origin: Any, name: str) -> tuple[int, int]:
        where = f"origins[{name!r}]"
        return (
            _dbu(_field(origin, "x", where), f"{where}.x", self.dbu, "round"),
            _dbu(_field(origin, "y", where), f"{where}.y", self.dbu, "round"),
        )

    def pair(self, entry: Any, where: str) -> Pair:
        a, b = _field(entry, "a", where), _field(entry, "b", where)
        if a not in self.known or b not in self.known:
            raise ValueError(f"{where} names an unknown footprint")
        if a == b:
            raise ValueError(f"{where} must name two different footprints")
        return a, b

    def equal(self, axis: str, a: str, b: str, weight: int, tie: bool = True) -> None:
        self.equalities[axis].append((a, b, weight))
        if tie:
            self.linked.add(key(a, b))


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
        b.floor[pair] = max(b.floor[pair], width)
    for pair in b.floor:
        b.floor[pair] = max(b.floor[pair], b.clearance[pair[0]], b.clearance[pair[1]])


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
        if edge in ("right", "top"):
            b.equal(
                axis, a, other, high(b.boxes[a], axis) + gap - low(b.boxes[other], axis)
            )
        else:
            b.equal(
                axis, a, other, low(b.boxes[a], axis) - gap - high(b.boxes[other], axis)
            )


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
            b.equal(axis, members[0], member, weight, tie=False)


def _fixed_offsets(b: _Builder, entries: Iterable[Any]) -> None:
    for n, entry in enumerate(entries):
        where = f"fixed_offsets[{n}]"
        a, other = b.pair(entry, where)
        for axis, name in (("x", "dx_um"), ("y", "dy_um")):
            b.equal(
                axis,
                a,
                other,
                _dbu(_field(entry, name, where), f"{where}.{name}", b.dbu, "round"),
            )


def _symmetry(
    b: _Builder, entry: Any, where: str, index: int, owner: dict[str, int]
) -> Symmetry:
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
        if name not in b.known or owner.setdefault(name, index) != index:
            raise ValueError(
                f"{where}: {name!r} is unknown or already in a symmetry group"
            )
    return Symmetry(
        _SYM_AXIS[axis],
        pairs,
        frozenset(key(*pr) for pr in pairs),
        centered,
        frozenset([n for pr in pairs for n in pr] + list(centered)),
    )


def _symmetry_groups(b: _Builder, entries: Iterable[Any]) -> None:
    """Each pair is centre-aligned across the group's axis; that equality
    also ties the pair, so it takes no floor between its members."""
    owner: dict[str, int] = {}
    for n, entry in enumerate(entries):
        group = _symmetry(b, entry, f"symmetry[{n}]", n, owner)
        perp = PERPENDICULAR[group.axis]
        for a, other in group.pairs:
            b.equal(
                perp,
                a,
                other,
                align_edge(b.boxes[a], perp, "center")
                - align_edge(b.boxes[other], perp, "center"),
            )
        b.groups.append(group)


def _nested(b: _Builder, outer: str, inner: str) -> bool:
    """``inner`` lies entirely inside ``outer`` in the baseline placement."""
    return all(
        low(b.boxes[outer], ax) + b.baseline[outer][AXIS_INDEX[ax]]
        <= low(b.boxes[inner], ax) + b.baseline[inner][AXIS_INDEX[ax]]
        and high(b.boxes[inner], ax) + b.baseline[inner][AXIS_INDEX[ax]]
        <= high(b.boxes[outer], ax) + b.baseline[outer][AXIS_INDEX[ax]]
        for ax in AXES
    )


def _nesting(b: _Builder) -> None:
    """A footprint entirely inside another -- a ring around a device -- is
    fixed to it, or the floor would push the device out of the ring."""
    for n, a in enumerate(b.ids):
        for other in b.ids[n + 1 :]:
            for outer, inner in ((a, other), (other, a)):
                if _nested(b, outer, inner):
                    for ax in AXES:
                        b.equal(
                            ax,
                            outer,
                            inner,
                            b.baseline[inner][AXIS_INDEX[ax]]
                            - b.baseline[outer][AXIS_INDEX[ax]],
                        )
                    break


def _derived_order(b: _Builder, axis: str) -> tuple[str, ...]:
    """The order read off the current placement: lower edge, then the edge
    across the axis, then the id."""

    def sort_key(name: str) -> tuple[int, int, str]:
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
        valid = not isinstance(given, str) and sorted(given) == sorted(b.ids)
    except TypeError:
        valid = False
    if not valid:
        raise ValueError(f"order_{axis} must list every footprint id exactly once")
    return tuple(given)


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
    _nesting(b)
    grid = max(1, _length(options["grid_um"], "grid_um", dbu))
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
        b.floor,
        order,
        {axis: {name: n for n, name in enumerate(seq)} for axis, seq in order.items()},
        {name: b.baseline[name] for name in pinned},
        frozenset(b.linked),
        b.equalities,
        tuple(b.groups),
        _obstacles(options["obstacles"], dbu),
        b.baseline,
        {
            axis: min(
                low(b.boxes[n], axis) + b.baseline[n][AXIS_INDEX[axis]] for n in b.ids
            )
            // grid
            * grid
            for axis in AXES
        },
    )
