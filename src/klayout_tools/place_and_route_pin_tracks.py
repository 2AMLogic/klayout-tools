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

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from math import lcm

from .lef_pin_shapes import read_lef_macro_pin_shapes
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


def _slabs(points: list[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """Rectangles covering a rectilinear polygon: between each pair of
    consecutive y coordinates, one per run of its cross-section. Their union
    is the polygon, so a line crosses one of them exactly where it crosses
    the polygon."""
    ys = sorted({y for _, y in points})
    if len(ys) < 2:
        return []
    rects = []
    for low, high in zip(ys, ys[1:], strict=False):
        crossings = sorted(
            xa
            for (xa, ya), (_, yb) in zip(points, points[1:] + points[:1], strict=True)
            if (ya <= low) != (yb <= low)  # vertical edges only, never at a vertex
        )
        rects += [
            (left, low, right, high)
            for left, right in zip(crossings[::2], crossings[1::2], strict=True)
        ]
    return rects


def macro_pin_figures(
    lef: str, master: str, dbu: int, orientation: str, origin: tuple[int, int]
) -> dict[str, list[Figure]] | None:
    """The placed figures of each LEF pin of a macro, in database units.

    ``None`` when the LEF cannot be read, has no such ``MACRO``, or holds a
    ``PORT`` that cannot be carved out. A pin without geometry, or with
    geometry the reader does not model, is left out: nothing is known about it.
    """
    shapes = read_lef_macro_pin_shapes(lef, master)
    if shapes is None:
        return None
    # OpenDB already includes the oriented footprint offset in getOrigin().
    # Apply only the rotation/reflection to each master-local point.
    place = _PLACE_POINT[orientation]
    pins: dict[str, list[Figure]] = {}
    for pin, pin_shapes in shapes.items():
        for layer, kind, coords in pin_shapes or []:
            values = [round(value * dbu) for value in coords]
            if kind == "RECT":
                rects = [
                    (
                        min(values[0], values[2]),
                        min(values[1], values[3]),
                        max(values[0], values[2]),
                        max(values[1], values[3]),
                    )
                ]
            else:
                rects = _slabs(list(zip(values[0::2], values[1::2], strict=True)))
            for x0, y0, x1, y1 in rects:
                (xa, ya), (xb, yb) = place(x0, y0, 0, 0), place(x1, y1, 0, 0)
                pins.setdefault(pin, []).append(
                    Figure(
                        layer,
                        origin[0] + min(xa, xb),
                        origin[1] + min(ya, yb),
                        origin[0] + max(xa, xb),
                        origin[1] + max(ya, yb),
                    )
                )
    return pins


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
    """A pin needs a crossing on either axis. Equivalent pin sets can use
    their nearest representative independently on each axis."""
    y_options = sorted(ys.items(), key=lambda item: (abs(item[1]), item[1]))
    best = None
    for x_mask, dx in sorted(xs.items(), key=lambda item: abs(item[1])):
        if best is not None and dx * dx > _key(best)[0]:
            break
        for y_mask, dy in y_options:
            if x_mask | y_mask == all_pins:
                if best is None or _key((dx, dy)) < _key(best):
                    best = dx, dy
                break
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


def _repeat_radius(patterns: set[Pattern], grid: int) -> int | None:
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
    periodic = _repeat_radius(all_patterns, grid)
    if periodic is not None:
        trial = _search(xs, ys, origin, grid, periodic, repeat=True)
        if trial is None or all(
            _crossed_at(x, trial[0]) or _crossed_at(y, trial[1])
            for x, y in zip(xs, ys, strict=True)
        ):
            return trial
    return _search(xs, ys, origin, grid, limit, repeat=False)
