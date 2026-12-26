"""The router's pin-on-track rule on figures and tracks (issue #10922).

The rule is OpenROAD's own, ``checkFig`` in
``drt/src/io/io_parser_helper.cpp`` at ``26Q3-1510-g6cb3f2b704``, in database
units as there:

- A track crosses a figure when its coordinate lies within the figure's
  placed extent, edges included.
- The tracks are the block's patterns on the figure's own layer: those along
  y for a horizontal line, along x for a vertical one.
- That build's ``USENONPREFTRACKS`` defaults to true and ``detailed_route``
  has no switch for it. Either direction counts on a bidirectional layer.
  Multi-mask and LEF58 rect-only layers require the preferred direction.
- A polygon counts where any of its rectangles does.
- A terminal is off-grid when none of its figures is crossed.

:mod:`klayout_tools.place_and_route_macro_pin_tracks` reads the patterns from
OpenDB and applies this rule to the loaded master's LEF figures using
the placed instance's orientation and translation.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence, Set
from dataclasses import dataclass
from functools import cache
from math import lcm

from .place_and_route_macro_gaps import _PLACE_POINT

#: One track pattern: lines at ``origin + k * step`` for ``k < count``.
Pattern = tuple[int, int, int]
#: A closed interval of database units.
Span = tuple[int, int]


@dataclass(frozen=True)
class Figure:
    """One pin figure, placed, in database units: a ``RECT``, or one run of
    a polygon's cross-section between two consecutive y coordinates."""

    layer: str
    x0: int
    y0: int
    x1: int
    y1: int


@dataclass(frozen=True)
class TrackLayer:
    """The block's track patterns on one routing layer, in database units.

    ``x`` holds the patterns of lines at ``x = origin + k * step``, ``y``
    those of lines at ``y = origin + k * step``.
    """

    direction: str
    x: tuple[Pattern, ...] = ()
    y: tuple[Pattern, ...] = ()
    unidirectional: bool = False


Tracks = dict[str, TrackLayer]


def _crossed(lo: int, hi: int, patterns: Sequence[Pattern]) -> bool:
    """Whether a line of these patterns lies in ``[lo, hi]``, edges included
    (the router's ``getTrackLocs``)."""
    for origin, count, step in patterns:
        first = max(0, -(-(lo - origin) // step))
        if first < count and origin + first * step <= hi:
            return True
    return False


def _lines(
    lo: int, hi: int, patterns: Sequence[Pattern], repeat: bool
) -> Iterator[int]:
    for origin, count, step in patterns:
        first, last = -(-(lo - origin) // step), (hi - origin) // step
        if not repeat:
            first, last = max(0, first), min(last, count - 1)
        for index in range(first, last + 1):
            yield origin + index * step


def _along(
    fig: Figure, tracks: Tracks, horizontal: bool, non_preferred: bool
) -> tuple[int, int, Sequence[Pattern]] | None:
    """The figure's extent across lines of the given direction, and those
    lines' patterns on its layer: ``None`` when they cannot count for it."""
    layer = tracks.get(fig.layer)
    if layer is None:
        return None
    if (layer.unidirectional or not non_preferred) and (
        layer.direction == "HORIZONTAL"
    ) != horizontal:
        return None
    return (fig.y0, fig.y1, layer.y) if horizontal else (fig.x0, fig.x1, layer.x)


def figure_on_track(fig: Figure, tracks: Tracks, *, non_preferred: bool = True) -> bool:
    """Whether a track crosses the figure, by the router's rule."""
    for horizontal in (True, False):
        along = _along(fig, tracks, horizontal, non_preferred)
        if along is not None and _crossed(*along):
            return True
    return False


def off_track_pins(
    pins: dict[str, list[Figure]], tracks: Tracks, *, non_preferred: bool = True
) -> list[str]:
    """The pins, by name, none of whose figures a track crosses."""
    return sorted(
        name
        for name, figures in pins.items()
        if not any(
            figure_on_track(fig, tracks, non_preferred=non_preferred) for fig in figures
        )
    )


def placed_figure(
    layer: str, rect: Sequence[int], orientation: str, origin: tuple[int, int]
) -> Figure:
    """Place a master-local OpenDB rectangle using the instance's DBU transform."""
    place = _PLACE_POINT[orientation]
    xa, ya = place(rect[0], rect[1], 0, 0)
    xb, yb = place(rect[2], rect[3], 0, 0)
    x, y = origin
    return Figure(
        layer, x + min(xa, xb), y + min(ya, yb), x + max(xa, xb), y + max(ya, yb)
    )


def _merged(spans: Iterable[Span]) -> list[Span]:
    """The spans sorted, disjoint and nonempty."""
    merged: list[Span] = []
    for lo, hi in sorted(spans):
        if lo > hi:
            continue
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


# For each pin, its figure extents and eligible patterns along one axis.
AxisPins = list[list[tuple[int, int, Sequence[Pattern]]]]


def _axis_pins(
    pins: dict[str, list[Figure]], tracks: Tracks, horizontal: bool, non_preferred: bool
) -> AxisPins:
    return [
        [
            along
            for fig in figures
            if (along := _along(fig, tracks, horizontal, non_preferred)) and along[2]
        ]
        for figures in pins.values()
    ]


def _grid_spans(
    figures: list[tuple[int, int, Sequence[Pattern]]],
    origin: int,
    grid: int,
    radius: int,
    repeat: bool,
) -> Iterator[Span]:
    """Grid indices of final origins at which any figure meets a track."""
    for lo, hi, patterns in figures:
        for line in _lines(lo - radius, hi + radius, patterns, repeat):
            # A shift s crosses this line iff line - hi <= s <= line - lo.
            low = origin + max(-radius, line - hi)
            high = origin + min(radius, line - lo)
            yield -(-low // grid), high // grid


def _axis_options(
    pins: AxisPins, origin: int, grid: int, radius: int, repeat: bool
) -> dict[int, int]:
    """For each set of pins crossed along this axis, its nearest grid shift.

    Sweep the inclusive grid intervals. Their membership only changes at the
    start and one past the end. Merge a pin's overlapping figures first so
    that toggling its bit enters or leaves the union exactly once.
    """
    first, last = -(-(origin - radius) // grid), (origin + radius) // grid
    changes = {first: 0, last + 1: 0}
    for index, figures in enumerate(pins):
        bit = 1 << index
        for lo, hi in _merged(_grid_spans(figures, origin, grid, radius, repeat)):
            changes[lo] = changes.get(lo, 0) ^ bit
            changes[hi + 1] = changes.get(hi + 1, 0) ^ bit

    nearest = (origin + (grid - 1) // 2) // grid  # lower coordinate breaks ties
    options: dict[int, int] = {}
    mask = 0
    for end in sorted(changes):
        if first < end:
            shift = max(first, min(nearest, end - 1)) * grid - origin
            if mask not in options or (abs(shift), shift) < (
                abs(options[mask]),
                options[mask],
            ):
                options[mask] = shift
        mask ^= changes[end]
        first = end
    return options


def _key(shift: tuple[int, int]) -> tuple[int, int, int, int, int]:
    x, y = shift
    return x * x + y * y, abs(x), abs(y), x, y


def _nearest_pair(
    xs: dict[int, int], ys: dict[int, int], all_pins: int
) -> tuple[int, int] | None:
    """Index Y shifts by the pins they cross, nearest first. Intersect the
    indexes for pins that X misses. The lowest surviving bit is the best Y
    for this X, including the lower-coordinate tie break."""
    y_options = sorted(ys, key=lambda mask: (abs(ys[mask]), ys[mask]))
    all_options = (1 << len(y_options)) - 1

    @cache
    def crossings(pin: int) -> int:
        packed = bytearray((len(y_options) + 7) // 8)
        for index, mask in enumerate(y_options):
            if mask & pin:
                packed[index // 8] |= 1 << (index % 8)
        return int.from_bytes(packed, "little")

    best = None
    for x_mask, dx in sorted(xs.items(), key=lambda item: abs(item[1])):
        if best is not None and dx * dx > _key(best)[0]:
            break
        missing = all_pins ^ x_mask
        candidates = all_options
        while missing and candidates:
            pin = missing & -missing
            candidates &= crossings(pin)
            missing ^= pin
        if candidates:
            index = (candidates & -candidates).bit_length() - 1
            dy = ys[y_options[index]]
            if best is None or _key((dx, dy)) < _key(best):
                best = dx, dy
    return best


def _search(
    xs: AxisPins,
    ys: AxisPins,
    origin: tuple[int, int],
    grid: int,
    limit: int,
    *,
    repeat: bool,
) -> tuple[int, int] | None:
    # Start locally so common near-track placements do not enumerate a chip's
    # worth of tracks. A solution inside the inscribed circle is globally nearest.
    radius = min(limit, 64 * grid)
    while True:
        best = _nearest_pair(
            _axis_options(xs, origin[0], grid, radius, repeat),
            _axis_options(ys, origin[1], grid, radius, repeat),
            (1 << len(xs)) - 1,
        )
        if radius == limit or (best is not None and _key(best)[0] <= radius * radius):
            return best
        radius = min(limit, 2 * radius)


def _repeat_radius(patterns: Set[Pattern], grid: int) -> int | None:
    """Radius covering every phase when the patterns extend in both directions.

    Only use the periodic search when even the shortest finite pattern spans
    a full common period. Sparse or incommensurate patterns cost less to
    search directly with their actual endpoints.
    """
    shortest = min((count * step for _, count, step in patterns), default=0)
    period = grid
    for step in {step for _, _, step in patterns}:
        period = lcm(period, step)
        if period > shortest:
            return None
    return max(grid, period // 2)


def _incompatible_group(
    xs: AxisPins,
    ys: AxisPins,
    origin: tuple[int, int],
    grid: int,
    all_patterns: set[Pattern],
) -> bool:
    """Check pins sharing track patterns over their own period first. If a
    subset cannot fit even on infinite tracks, adding pins or clipping the
    tracks to the die cannot produce a solution."""
    groups: dict[frozenset[Pattern], list[int]] = {}
    for index, (x, y) in enumerate(zip(xs, ys, strict=True)):
        patterns = frozenset(pattern for _, _, pats in (*x, *y) for pattern in pats)
        groups.setdefault(patterns, []).append(index)
    for patterns, indices in groups.items():
        if len(indices) < 2 or patterns == all_patterns:
            continue
        radius = _repeat_radius(patterns, grid)
        if radius is None:
            continue
        group_x = [xs[i] for i in indices]
        group_y = [ys[i] for i in indices]
        if _search(group_x, group_y, origin, grid, radius, repeat=True) is None:
            return True
    return False


def _crossed_at(figures: list[tuple[int, int, Sequence[Pattern]]], shift: int) -> bool:
    return any(
        _crossed(lo + shift, hi + shift, patterns) for lo, hi, patterns in figures
    )


def nearest_on_track_offset(
    pins: dict[str, list[Figure]],
    tracks: Tracks,
    *,
    origin: tuple[int, int],
    grid: int,
    non_preferred: bool = True,
) -> tuple[int, int] | None:
    """Nearest shift from the placed location to a manufacturing-grid origin
    at which every pin is crossed. Search the finite track patterns to exhaustion."""
    xs = _axis_pins(pins, tracks, False, non_preferred)
    ys = _axis_pins(pins, tracks, True, non_preferred)
    if any(not x and not y for x, y in zip(xs, ys, strict=True)):
        return None
    # Outside these extrema no figure can meet any pattern on that axis.
    # An unconstrained axis needs at most one grid step.
    limit = grid
    all_patterns: set[Pattern] = set()
    for figures in (*xs, *ys):
        for lo, hi, patterns in figures:
            all_patterns.update(patterns)
            for start, count, step in patterns:
                limit = max(
                    limit, abs(start - hi), abs(start + (count - 1) * step - lo)
                )
    # Extending each pattern gives a superset of feasible origins. One period
    # per axis suffices for that problem, even on a die with millions of lines.
    # Its optimum is exact if the *finite* patterns also cross there.
    if len(all_patterns) > 1 and _incompatible_group(
        xs, ys, origin, grid, all_patterns
    ):
        return None
    periodic = _repeat_radius(all_patterns, grid)
    if periodic is not None:
        trial = _search(xs, ys, origin, grid, periodic, repeat=True)
        if trial is None or all(
            _crossed_at(x, trial[0]) or _crossed_at(y, trial[1])
            for x, y in zip(xs, ys, strict=True)
        ):
            return trial
    return _search(xs, ys, origin, grid, limit, repeat=False)
