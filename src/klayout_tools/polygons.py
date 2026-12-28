"""Report a layer's merged polygons as vertex lists (issue #11108).

``klt stats`` reduces a layer's merged geometry to one number,
``merged_area_um2``; ``klt inspect`` lists the drawn, unmerged records. This
module returns the polygons behind the number: for each requested ``(layer,
datatype)``, the flattened, boolean-merged geometry under one top cell, as a
hull plus holes in micrometres -- the read side of ``klt draw``'s
``polygon_um``. A consumer builds targets, obstacles or a mesh from them
without importing ``klayout.db`` and repeating the merge rule.

Pure library: :func:`polygons_report` returns plain JSON-serialisable data and
never prints; serialisation lives in ``cli/polygons_cmd.py``. The contract --
fields, ordering, loop orientation -- is documented once, in
``docs/cli/polygons.md``.

Determinism: every coordinate is an integer database unit times ``dbu_um``, and
layers, polygons, holes and each loop's start vertex are put in a canonical
order here, so the same stream gives byte-identical JSON whatever order its
records are stored in, and a GDSII and an OASIS copy of one layout report the
same polygons.

Headless invariant: uses the pip ``klayout`` package's batch database API
(``klayout.db``) only -- no GUI, no Qt. Runnable in CI.
"""

from __future__ import annotations

from typing import Any

from ._c_stdout import native_stdout_to_stderr
from ._jsonnum import is_finite_number, is_int
from ._layout import load_layout, resolve_top_cell
from ._merged_region import merged_region
from ._region_box import region_box

#: Default cap on the polygons returned per layer. ``max_polygons=0`` lifts it.
DEFAULT_MAX_POLYGONS = 10_000

#: Default cap on the vertices (hull plus holes) of one returned polygon.
#: ``max_vertices=0`` lifts it.
DEFAULT_MAX_VERTICES = 10_000

#: A polygon's sort key while collecting: its box ``(left, bottom, right,
#: top)`` in database units, then its canonical hull, then its canonical holes
#: -- vertex tuples, all still in database units.
_PolygonKey = tuple[
    int,
    int,
    int,
    int,
    tuple[tuple[int, int], ...],
    tuple[tuple[tuple[int, int], ...], ...],
]


class PolygonsError(Exception):
    """Raised when a report cannot be produced: an unreadable file, a ``top``
    or a ``layers`` entry absent from the stream, a malformed ``region_um``, or
    a negative cap. The CLI turns this into a clean stderr message + exit code
    1, never a traceback."""


def polygons_report(
    path: str,
    *,
    layers: list[tuple[int, int]] | None = None,
    top: str | None = None,
    region_um: tuple[float, float, float, float] | None = None,
    max_polygons: int = DEFAULT_MAX_POLYGONS,
    max_vertices: int = DEFAULT_MAX_VERTICES,
) -> dict[str, Any]:
    """Return the merged polygons of ``path``'s layers under one top cell.

    Exactly one cell is the frame: ``top``, else the stream's sole top cell; an
    ambiguous or missing top cell raises :class:`PolygonsError` with ``klt
    clip``'s wording. Each layer is the flattened, boolean-merged geometry of
    that cell's hierarchy on it -- the same region ``klt stats`` measures for
    ``merged_area_um2`` -- so overlapping shapes count once and every array
    element is in its place.

    ``layers`` keeps those ``(layer, datatype)`` pairs only; a pair the stream
    carries nowhere raises :class:`PolygonsError`, one the top cell has no area
    geometry on is reported with an empty list. Without ``layers`` every layer
    that has merged geometry is reported, in ``(layer, datatype)`` order.

    ``region_um`` is a ``(left, bottom, right, top)`` micrometre window in the
    top cell's frame, rounded to the database unit: the merged geometry is cut
    to it, so a polygon crossing an edge comes back cut and no vertex lies
    outside the window. A window that matches nothing gives empty lists.

    Each layer's ``polygons`` holds at most ``max_polygons`` polygons, the
    smallest in sort order, and leaves out any polygon with more than
    ``max_vertices`` vertices (hull plus holes); ``0`` lifts a cap.
    ``polygon_count``, ``vertex_count`` and ``merged_area_um2`` are always the
    full figures and ``truncated`` says whether anything was left out.

    Returns a dict matching the schema ``docs/cli/polygons.md`` documents::

        {"schema_version": 1, "file": ..., "dbu_um": ..., "top_cell": ...,
         "region_um": [left, bottom, right, top] | None,
         "max_polygons": int, "max_vertices": int, "truncated": bool,
         "layers": [{"layer": int, "datatype": int, "merged_area_um2": float,
                     "polygon_count": int, "vertex_count": int,
                     "polygons": [{"hull_um": [[x, y], ...],
                                   "holes_um": [[[x, y], ...], ...]}]}]}

    Raises :class:`PolygonsError` for a missing/unreadable input, an unknown
    ``top`` or layer, a malformed or degenerate ``region_um``, or a negative
    cap.
    """
    _validate_layers(layers)
    _validate_region(region_um)
    if max_polygons < 0:
        raise PolygonsError(
            f"max_polygons must be >= 0 (0 = no cap), got {max_polygons}"
        )
    if max_vertices < 0:
        raise PolygonsError(
            f"max_vertices must be >= 0 (0 = no cap), got {max_vertices}"
        )

    import klayout.db as kdb  # lazily, as load_layout() does

    # KLayout writes a reader's `Warning:` lines to file descriptor 1; sent
    # to stderr, stdout stays exactly the JSON document under --format json.
    with native_stdout_to_stderr():
        layout = load_layout(path, PolygonsError)
    target = resolve_top_cell(layout, top, PolygonsError, path=path)
    dbu = layout.dbu
    window = _window_box(kdb, region_um, dbu)
    clip = None if window is None else kdb.Region(window)

    entries: list[dict[str, Any]] = []
    truncated = False
    for pair, index in _selected_layers(layout, path, layers):
        region = merged_region(target, index)
        if clip is not None:
            # The intersection can bridge a hole to the hull. Restore its
            # separate loop before counting vertices or applying the cap.
            region = (region & clip).merged()
        if layers is None and region.is_empty():
            continue
        entry, cut = _layer_entry(region, pair, dbu, max_polygons, max_vertices)
        truncated = truncated or cut
        entries.append(entry)
    entries.sort(key=lambda entry: (entry["layer"], entry["datatype"]))

    return {
        "schema_version": 1,
        "file": path,
        "dbu_um": dbu,
        "top_cell": target.name,
        "region_um": [float(value) for value in region_um]
        if region_um is not None
        else None,
        "max_polygons": max_polygons,
        "max_vertices": max_vertices,
        "truncated": truncated,
        "layers": entries,
    }


def _validate_layers(layers: list[tuple[int, int]] | None) -> None:
    for pair in layers or ():
        shaped = isinstance(pair, (tuple, list)) and len(pair) == 2
        if not shaped or not all(is_int(value) and value >= 0 for value in pair):
            raise PolygonsError(
                f"layers entries must be (layer, datatype) pairs of "
                f"non-negative integers, got {pair!r}"
            )


def _validate_region(region_um: tuple[float, float, float, float] | None) -> None:
    """Reject a window that is not four finite numbers with some area."""
    if region_um is None:
        return
    try:
        values = tuple(region_um)
    except TypeError:
        values = ()
    if len(values) != 4 or not all(is_finite_number(value) for value in values):
        raise PolygonsError(
            "--region must be four finite numbers [left, bottom, right, top] "
            f"in micrometres, got {region_um!r}"
        )
    left, bottom, right, top = values
    if right <= left or top <= bottom:
        raise PolygonsError(
            "--region must have right > left and top > bottom, got "
            f"[{left}, {bottom}, {right}, {top}]"
        )


def _window_box(
    kdb: Any, region_um: tuple[float, float, float, float] | None, dbu: float
) -> Any:
    """The window as an integer database-unit ``Box``, or ``None``.

    A window with area in micrometres can still round to zero width or height
    at the layout's database unit; that is refused with ``klt clip --region``'s
    own wording rather than silently cropping to a slice.
    """
    if region_um is None:
        return None
    box = region_box(kdb, region_um, dbu, PolygonsError)
    if box.width() <= 0 or box.height() <= 0:
        left, bottom, right, top = region_um
        raise PolygonsError(
            f"--region [{left}, {bottom}, {right}, {top}] rounds to "
            f"zero width or height at this layout's dbu={dbu} -- widen "
            "the window or use a finer-dbu input"
        )
    return box


def _selected_layers(
    layout: Any, path: str, layers: list[tuple[int, int]] | None
) -> list[tuple[tuple[int, int], int]]:
    """``[((layer, datatype), layer index)]`` to report, in pair order: the
    whole layer table, or only the requested pairs.

    A stream carries one layer index per ``(layer, datatype)``, so an entry
    per pair is an entry per index.
    """
    table: dict[tuple[int, int], int] = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        table[(info.layer, info.datatype)] = index
    if layers is None:
        return sorted((pair, index) for pair, index in table.items())
    selected: list[tuple[tuple[int, int], int]] = []
    for pair in sorted(set(layers)):
        if pair not in table:
            raise PolygonsError(f"layer {pair[0]}/{pair[1]} not found in '{path}'")
        selected.append((pair, table[pair]))
    return selected


def _layer_entry(
    region: Any,
    pair: tuple[int, int],
    dbu: float,
    max_polygons: int,
    max_vertices: int,
) -> tuple[dict[str, Any], bool]:
    """One ``layers[]`` entry, and whether any polygon was left out."""
    keys, vertex_count = _collect(region, max_polygons, max_vertices)
    return {
        "layer": pair[0],
        "datatype": pair[1],
        "merged_area_um2": region.area() * dbu * dbu,
        "polygon_count": region.count(),
        "vertex_count": vertex_count,
        "polygons": [
            {
                "hull_um": _to_um(key[4], dbu),
                "holes_um": [_to_um(hole, dbu) for hole in key[5]],
            }
            for key in keys
        ],
    }, len(keys) < region.count()


def _collect(
    region: Any, max_polygons: int, max_vertices: int
) -> tuple[list[_PolygonKey], int]:
    """The sort keys of the polygons kept, smallest first, and the full
    vertex count.

    A capped collector sorts and cuts its list whenever it grows past four
    times the cap, so the cap bounds the walk's memory as well as the
    response; a polygon over the vertex cap is never kept.
    """
    keys: list[_PolygonKey] = []
    vertex_count = 0
    for polygon in region.each():
        key = _polygon_key(polygon)
        count = _key_vertex_count(key)
        vertex_count += count
        if max_vertices and count > max_vertices:
            continue
        keys.append(key)
        if max_polygons and len(keys) > 4 * max_polygons:
            _sort_and_limit(keys, max_polygons)
    _sort_and_limit(keys, max_polygons)
    return keys, vertex_count


def _polygon_key(polygon: Any) -> _PolygonKey:
    """A polygon's sort key: its box, then its canonical hull and holes, in
    database units."""
    hull = tuple(
        _loop(
            [(point.x, point.y) for point in polygon.each_point_hull()], clockwise=True
        )
    )
    holes = tuple(
        sorted(
            tuple(
                _loop(
                    [(point.x, point.y) for point in polygon.each_point_hole(i)],
                    clockwise=False,
                )
            )
            for i in range(polygon.holes())
        )
    )
    box = polygon.bbox()
    return (box.left, box.bottom, box.right, box.top, hull, holes)


def _key_vertex_count(key: _PolygonKey) -> int:
    return len(key[4]) + sum(len(hole) for hole in key[5])


def _sort_and_limit(keys: list[_PolygonKey], limit: int) -> None:
    keys.sort()
    if limit:
        del keys[limit:]


def _loop(points: list[tuple[int, int]], *, clockwise: bool) -> list[tuple[int, int]]:
    """``points`` as a canonical loop: starting at the vertex that makes the
    sequence lexicographically smallest, traversed clockwise when
    ``clockwise`` is set (a hull) and counter-clockwise otherwise (a hole)."""
    ordered = _rotate(points)
    if (_signed_area2(ordered) < 0) != clockwise:
        ordered = _rotate(ordered[::-1])
    return ordered


def _rotate(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The rotation of ``points`` that is lexicographically smallest.

    The smallest vertex is usually unique; a hull that visits a corner twice
    (two shapes touching there) offers two starts, decided by the sequence
    that follows.
    """
    smallest = min(points)
    starts = [i for i, point in enumerate(points) if point == smallest]
    start = min(starts, key=lambda i: points[i:] + points[:i])
    return points[start:] + points[:start]


def _signed_area2(points: list[tuple[int, int]]) -> int:
    """Twice a loop's signed area; negative when it is clockwise (y up)."""
    shifted = points[1:] + points[:1]
    return sum(
        x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, shifted, strict=True)
    )


def _to_um(points: tuple[tuple[int, int], ...], dbu: float) -> list[list[float]]:
    return [[x * dbu, y * dbu] for x, y in points]
