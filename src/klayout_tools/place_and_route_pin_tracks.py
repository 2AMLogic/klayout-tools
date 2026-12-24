"""The router's pin-on-track rule on figures and tracks (issue #10922).

The rule is OpenROAD's own, ``checkFig`` in
``drt/src/io/io_parser_helper.cpp`` at ``26Q3-1510-g6cb3f2b704``, in database
units as there:

- A track crosses a figure when its coordinate lies within the figure's
  placed extent, edges included.
- The tracks are the block's patterns on the figure's own layer: those along
  y for a horizontal line, along x for a vertical one.
- That build's ``USENONPREFTRACKS`` defaults to true and ``detailed_route``
  has no switch for it, so a line in either direction counts. Only a layer
  made unidirectional by ``detailed_route_set_unidirectional_layer``, which
  this flow never calls, falls back to its preferred direction.
- A polygon counts where any of its rectangles does.
- A terminal is off-grid when none of its figures is crossed.

:mod:`klayout_tools.place_and_route_macro_pin_tracks` reads the patterns from
OpenDB, applies this to a macro's LEF pins and reports it. LEF pin
coordinates are read relative to the footprint's lower-left corner
(``ORIGIN 0 0``), as everywhere else in this flow.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from .lef_header import (
    _BLOCK_RE,
    _PIN_RE,
    _PORT_BLOCK_RE,
    _PORT_STATEMENT_RE,
    _strip_comments,
)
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


Tracks = dict[str, TrackLayer]


def _crossed(lo: int, hi: int, patterns: Sequence[Pattern]) -> bool:
    """Whether a line of these patterns lies in ``[lo, hi]``, edges included
    (the router's ``getTrackLocs``)."""
    for origin, count, step in patterns:
        first = max(0, -(-(lo - origin) // step))
        if first < count and origin + first * step <= hi:
            return True
    return False


def _lines(lo: int, hi: int, patterns: Sequence[Pattern]) -> Iterator[int]:
    for origin, count, step in patterns:
        for index in range(max(0, -(-(lo - origin) // step)), count):
            line = origin + index * step
            if line > hi:
                break
            yield line


def _along(
    fig: Figure, tracks: Tracks, horizontal: bool, non_preferred: bool
) -> tuple[int, int, Sequence[Pattern]] | None:
    """The figure's extent across lines of the given direction, and those
    lines' patterns on its layer: ``None`` when they cannot count for it."""
    layer = tracks.get(fig.layer)
    if layer is None:
        return None
    if not non_preferred and (layer.direction == "HORIZONTAL") != horizontal:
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


def _slabs(points: Sequence[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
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


def _port_shapes(body: str) -> Iterator[tuple[str, str, list[float]]]:
    """``(layer, RECT | POLYGON, coordinates)`` per geometry statement of a
    PORT body. A ``PATH`` or ``VIA`` is left out: ``checkFig`` reads neither."""
    layer: str | None = None
    for keyword, raw_args in _PORT_STATEMENT_RE.findall(body):
        key = keyword.upper()
        args = raw_args.split()
        if key == "LAYER":
            layer = args[0] if args else None
        elif layer is not None and key in ("RECT", "POLYGON"):
            if args and args[0].upper() == "MASK":
                args = args[2:]
            coords = []
            for token in args:
                try:
                    coords.append(float(token))
                except ValueError:
                    continue
            if key == "RECT" and len(coords) >= 4:
                yield layer, "RECT", coords[:4]
            elif key == "POLYGON" and len(coords) >= 6 and len(coords) % 2 == 0:
                yield layer, "POLYGON", coords


def macro_pin_figures(
    macro: dict[str, Any], dbu: int
) -> dict[str, list[Figure]] | None:
    """The placed figures of each LEF pin of a macro, in database units.

    ``None`` when the LEF cannot be read or has no such ``MACRO``. A pin
    without a ``RECT`` or ``POLYGON`` maps to ``[]``.
    """
    try:
        with open(macro["lef"], encoding="utf-8", errors="replace") as handle:
            text = _strip_comments(handle.read())
    except OSError:
        return None
    if macro["width_um"] is None or macro["height_um"] is None:
        return None
    body = next(
        (
            block
            for kind, name, block in _BLOCK_RE.findall(text)
            if kind == "MACRO" and name == macro["lef_master"]
        ),
        None,
    )
    if body is None:
        return None
    size = [round(value * dbu) for value in (macro["width_um"], macro["height_um"])]
    origin = [round(value * dbu) for value in (macro["x_um"], macro["y_um"])]
    place = _PLACE_POINT[macro["orientation"]]
    pins: dict[str, list[Figure]] = {}
    for pin, pin_body in _PIN_RE.findall(body):
        ports = _PORT_BLOCK_RE.findall(pin_body)
        if len(ports) != pin_body.upper().replace(";", " ").split().count("PORT"):
            return None  # a PORT this reader cannot carve out is not evidence
        for port_body in ports:
            for layer, kind, coords in _port_shapes(port_body):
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
                    (xa, ya), (xb, yb) = place(x0, y0, *size), place(x1, y1, *size)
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


def _shifts(
    fig: Figure,
    tracks: Tracks,
    *,
    horizontal: bool,
    radius: int,
    non_preferred: bool,
) -> list[Span]:
    """The shifts of the figure along one axis, within ``radius``, that put a
    line of the given direction through it: a line at ``c`` lands in
    ``[lo + s, hi + s]`` exactly for ``s`` in ``[c - hi, c - lo]``."""
    along = _along(fig, tracks, horizontal, non_preferred)
    if along is None:
        return []
    lo, hi, patterns = along
    return _merged(
        (max(line - hi, -radius), min(line - lo, radius))
        for line in _lines(lo - radius, hi + radius, patterns)
    )


def _pin_spans(
    pins: dict[str, list[Figure]],
    tracks: Tracks,
    *,
    horizontal: bool,
    radius: int,
    non_preferred: bool,
) -> list[list[Span]]:
    """Per pin, the shifts that put a line through at least one of its figures."""
    return [
        _merged(
            span
            for fig in figures
            for span in _shifts(
                fig,
                tracks,
                horizontal=horizontal,
                radius=radius,
                non_preferred=non_preferred,
            )
        )
        for figures in pins.values()
    ]


def _holds(spans: Sequence[Span], value: int) -> bool:
    index = bisect_right(spans, (value, float("inf"))) - 1
    return index >= 0 and spans[index][1] >= value


def _common(left: Sequence[Span], right: Sequence[Span]) -> list[Span]:
    return [
        (max(a, c), min(b, d))
        for a, b in left
        for c, d in right
        if max(a, c) <= min(b, d)
    ]


def _first_multiple(lo: int, grid: int) -> int:
    return -(-lo // grid) * grid


def _nearest(spans: Sequence[Span], grid: int) -> int | None:
    """The multiple of ``grid`` nearest zero among a span's points."""
    best: int | None = None
    for lo, hi in spans:
        if lo > 0:
            value = _first_multiple(lo, grid)
        elif hi < 0:
            value = hi // grid * grid
        else:
            value = 0
        if best is None or (abs(value), value) < (abs(best), best):
            best = value
    return best


def _endpoints(spans: Sequence[Span], grid: int) -> set[int]:
    """The first and last multiple of ``grid`` of each span."""
    found: set[int] = set()
    for lo, hi in spans:
        first = _first_multiple(lo, grid)
        if first <= hi:
            found.update((first, hi // grid * grid))
    return found


def _key(shift: tuple[int, int]) -> tuple[int, int, int, int, int]:
    x, y = shift
    return x * x + y * y, abs(x), abs(y), x, y


def nearest_on_track_offset(
    pins: dict[str, list[Figure]],
    tracks: Tracks,
    *,
    radius: int,
    grid: int,
    non_preferred: bool = True,
) -> tuple[int, int] | None:
    """The shift ``(dx, dy)`` of the macro origin, each within ``radius`` and
    a multiple of ``grid``, nearest to zero at which every pin is on a
    track. ``None`` when no shift in that window does it.

    At the nearest such shift ``dx`` is 0 or an end of the shifts that put a
    line through some figure: between two such ends, ``dx`` alone satisfies
    the same pins, so moving it toward zero keeps the best ``dy`` for the
    rest. Each candidate ``dx`` therefore takes the ``dy`` nearest zero among
    the shifts that satisfy every remaining pin.
    """
    across = _pin_spans(
        pins, tracks, horizontal=False, radius=radius, non_preferred=non_preferred
    )
    along = _pin_spans(
        pins, tracks, horizontal=True, radius=radius, non_preferred=non_preferred
    )
    window: list[Span] = [(-radius, radius)]
    candidates = {0}
    for spans in across:
        candidates |= _endpoints(spans, grid)
    best: tuple[int, int] | None = None
    for dx in sorted(candidates, key=abs):
        if best is not None and dx * dx >= _key(best)[0]:
            break
        common = window
        for x_spans, y_spans in zip(across, along, strict=True):
            if not _holds(x_spans, dx):
                common = _common(common, y_spans)
                if not common:
                    break
        dy = _nearest(common, grid)
        if dy is not None and (best is None or _key((dx, dy)) < _key(best)):
            best = dx, dy
    return best
