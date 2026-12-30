"""Exact, refuse-don't-round dbu reconciliation for one composed block
(issue #5721), split out of :mod:`klayout_tools.gen_compose` for that
module's file-size ratchet (issue #2766).

``klt gen-compose`` writes the composed cell at the PDK's required **stream**
dbu (:func:`klayout_tools.pdk_output_dbu.required_stream_dbu`) whenever the
family declares one. A block still sitting at a finer, evenly-related dbu
(e.g. a gf180mcu place-and-route stream at the LEF's 0.0005 meeting the
family's required 0.001) is rescaled *down* onto the target -- the direction
issue #1514 refused outright, opened here behind a measurement instead of an
assumption, because ``kdb.Layout.transform`` would otherwise *silently
round* any off-ratio coordinate (verified against KLayout 0.30.12: a (5, 7)
displacement at dbu 0.0005 lands at (3, 4) after a 0.5x transform).

The refinement direction (coarser block onto a finer composed dbu) stays
byte-for-byte what #1514 shipped: an exact integer magnification is always
lossless, so no measurement is taken there.

:func:`rescale_stream` is the whole-stream form, for a stream that already
exists rather than a block being composed: ``klt rescale`` (issue #10340)
runs the same stored-value and outline checks before coarsening every cell
of the layout.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from itertools import chain
from typing import Any


class DbuReconcileError(Exception):
    """A block's own dbu cannot be losslessly reconciled onto the composed
    cell's dbu. :mod:`klayout_tools.gen_compose` catches this and re-raises
    its own :class:`GenComposeError` prefixed with the block id and gds path
    (this module does not import those names -- they live above it).
    :func:`rescale_stream` raises it for a stream that cannot be rescaled
    exactly, and its caller prefixes the stream's path the same way."""


#: Relative tolerance for stream-dbu equality and exact integer-ratio checks.
#: GDSII encodes ``UNITS`` as 8-byte excess-64 base-16 floats (53--56
#: significand bits) and OASIS encodes ``1 / dbu`` as IEEE-754 binary64
#: (53 bits, ``eps ≈ 2.22e-16``), so a round-tripped ``1 / N`` dbu drifts by
#: at most a few ULPs (~1e-15). ``1e-14`` absorbs stream-encoding and float
#: division noise while shifting even ``2**31 - 1`` dbu by ``< 3e-5`` dbu --
#: rejecting near-integers such as ``0.0003333333`` vs ``0.001`` (``1e-7``)
#: and near-equals such as ``0.0009999999998`` vs ``0.001`` (``2e-10``).
_STREAM_DBU_REL_TOL = 1e-14

# Coarsening passes the factor to Region.grid_check as a signed 32-bit spacing.
# For refinement, cap the factor at the positive limit of a stored coordinate.
MAX_DBU_FACTOR = 2**31 - 1


def dbu_matches(a: float, b: float) -> bool:
    """Whether two positive DBUs agree up to stream-encoding / float noise."""
    if not (0 < a < math.inf and 0 < b < math.inf):
        return False
    return abs(a - b) <= _STREAM_DBU_REL_TOL * max(a, b)


def exact_dbu_factor(source_dbu: float, target_dbu: float) -> int | None:
    """Return the whole-number multiplier, up to stream precision.

    Return ``None`` for a fractional ratio or invalid dbu. Raise
    :class:`DbuReconcileError` when the quotient overflows. The callers
    check KLayout's limits before applying the factor.
    """
    fine_dbu, coarse_dbu = sorted((source_dbu, target_dbu))
    if not 0 < fine_dbu <= coarse_dbu < math.inf:
        return None
    ratio = coarse_dbu / fine_dbu
    if not math.isfinite(ratio):
        raise DbuReconcileError(
            f"cannot use dbu ratio {coarse_dbu} / {fine_dbu}: "
            "the ratio exceeds KLayout's database-unit range"
        )
    factor = round(ratio)
    return factor if dbu_matches(coarse_dbu, factor * fine_dbu) else None


def _reachable_cells(layout: Any, top_cell: Any) -> list[Any]:
    """Every cell in ``top_cell``'s instance tree -- exactly the set
    :meth:`kdb.Cell.copy_tree` will carry into the composed layout."""
    seen: set[int] = set()
    cells: list[Any] = []
    stack = [top_cell.cell_index()]
    while stack:
        index = stack.pop()
        if index in seen:
            continue
        seen.add(index)
        cell = layout.cell(index)
        cells.append(cell)
        for inst in cell.each_inst():
            stack.append(inst.cell_index)
    return cells


def _shape_vertex_offender(
    layout: Any, cells: list[Any], ratio: int
) -> tuple[str, str] | None:
    """Describe the first polygon vertex in any reachable
    cell's *own* shapes that is off the ratio-``ratio`` grid, via
    ``kdb.Region.grid_check`` -- the primitive the open PDKs' DRC-DSL
    ``ongrid`` checks compile to (:func:`klayout_tools.drc._run_grid_check`)
    -- or ``None`` when every vertex is on it.

    Measured per reachable cell, non-recursively, rather than over the
    flattened top region: ``kdb.Layout.transform`` divides each cell's own
    coordinates, and the flattened region hides a cell-local offender behind
    a magnified instance -- ``transform`` divides the child's coordinates by
    the ratio regardless of the magnification the instance applies, so a
    ``mag != 1`` instance over on-grid-looking geometry can carry off-grid
    cell-local coordinates the flattened pass never sees.
    """
    import klayout.db as kdb

    for cell in cells:
        for layer_index in layout.layer_indexes():
            info = layout.get_info(layer_index)
            layer_name = f"layer {info.layer}/{info.datatype}"
            region = kdb.Region(cell.shapes(layer_index))
            # Layout.transform scales each stored shape, including vertices
            # inside a neighbor on the same layer.
            region.merged_semantics = False
            if region.is_empty():
                continue
            if ratio > MAX_DBU_FACTOR:
                raise DbuReconcileError(
                    f"cannot check vertices on {layer_name} in cell '{cell.name}': "
                    f"factor {ratio} exceeds the maximum grid spacing of "
                    f"{MAX_DBU_FACTOR} dbu"
                )
            offenders = region.grid_check(ratio, ratio)
            if not offenders.is_empty():
                point = next(iter(offenders.each())).first.p1
                return (
                    f"a shape vertex on {layer_name} in cell '{cell.name}'",
                    f"coordinate ({point.x}, {point.y})",
                )
    return None


def _path_off_grid(path: Any, ratio: int) -> str | None:
    """Check the fields KLayout scales before constructing the path outline."""
    for point in path.each_point():
        if point.x % ratio or point.y % ratio:
            return f"path point ({point.x}, {point.y})"
    for name, value in (
        ("width", path.width),
        ("begin extension", path.bgn_ext),
        ("end extension", path.end_ext),
    ):
        if value % ratio:
            return f"path {name} {value}"
    return None


def _text_off_grid(text: Any, ratio: int) -> str | None:
    """Check the text anchor and explicit size that KLayout scales."""
    if text.x % ratio or text.y % ratio:
        return f"coordinate ({text.x}, {text.y})"
    if text.size % ratio:
        return f"text size {text.size}"
    return None


def _single_stored_shape_offender(
    shape: Any, cell_name: str, layer_label: str, ratio: int
) -> tuple[str, str] | None:
    """Check one shape's stored fields that a polygon Region view omits."""
    if shape.is_path():
        detail = _path_off_grid(shape.path, ratio)
        if detail:
            return (f"a path on layer {layer_label} in cell '{cell_name}'", detail)
    elif shape.is_text():
        text = shape.text
        detail = _text_off_grid(text, ratio)
        if detail:
            return (
                f"text '{text.string}' in cell '{cell_name}' on layer {layer_label}",
                detail,
            )
    return None


def _stored_shape_offender(
    layout: Any, cells: list[Any], ratio: int
) -> tuple[str, str] | None:
    """Inspect path parameters and text anchors/sizes, which a polygon view loses."""
    for cell in cells:
        for layer_index in layout.layer_indexes():
            info = layout.get_info(layer_index)
            layer_label = f"{info.layer}/{info.datatype}"
            for shape in cell.shapes(layer_index).each():
                offender = _single_stored_shape_offender(
                    shape, cell.name, layer_label, ratio
                )
                if offender is not None:
                    return offender
    return None


def _instance_vectors(layout: Any, cells: list[Any]) -> Iterator[tuple[str, Any]]:
    """Each instance displacement and regular-array ``a``/``b`` step vector
    across ``cells``, with a description of it. The counts (``na``/``nb``) are
    dimensionless; the vectors are coordinates like any other."""
    for cell in cells:
        for inst in cell.each_inst():
            inst_name = (
                f"instance of cell '{layout.cell(inst.cell_index).name}' "
                f"in cell '{cell.name}'"
            )
            yield f"{inst_name}'s displacement", inst.trans.disp
            if inst.is_regular_array():
                yield f"{inst_name}'s array a-vector", inst.a
                yield f"{inst_name}'s array b-vector", inst.b


def _instance_vector_offender(
    layout: Any, cells: list[Any], ratio: int
) -> tuple[str, str] | None:
    """Describe the first instance vector across ``cells`` that is off the
    ratio-``ratio`` grid, or ``None``. ``Layout.transform`` would round it
    exactly as it rounds a shape."""
    for what, vector in _instance_vectors(layout, cells):
        if vector.x % ratio or vector.y % ratio:
            return (what, f"coordinate ({vector.x}, {vector.y})")
    return None


def _extent_corners(layout: Any, cells: list[Any]) -> Iterator[tuple[str, Any]]:
    """The corners of each cell's per-layer bounding box, in that cell's own
    coordinates, with a description of the geometry they bound."""
    for cell in cells:
        for layer_index in layout.layer_indexes():
            box = cell.bbox_per_layer(layer_index)
            if box.empty():
                continue
            info = layout.get_info(layer_index)
            what = (
                f"geometry on layer {info.layer}/{info.datatype} in cell '{cell.name}'"
            )
            yield what, box.p1
            yield what, box.p2


def _stored_shape_values(layout: Any, cells: list[Any]) -> Iterator[tuple[str, Any]]:
    """Each path's centerline points, width and end extensions and each
    text's size across ``cells``, with a description of it (a scalar comes as
    a ``(value, 0)`` point). A negative end extension leaves a centerline
    point outside the outline, so no bounding box covers the points."""
    import klayout.db as kdb

    flags = kdb.Shapes.SPaths | kdb.Shapes.STexts
    for cell in cells:
        for layer_index in layout.layer_indexes():
            for shape in cell.shapes(layer_index).each(flags):
                info = layout.get_info(layer_index)
                where = f"on layer {info.layer}/{info.datatype} in cell '{cell.name}'"
                if shape.is_text():
                    yield f"a text size {where}", kdb.Point(shape.text.size, 0)
                    continue
                path = shape.path
                for point in path.each_point():
                    yield f"a path point {where}", point
                for value in (path.width, path.bgn_ext, path.end_ext):
                    yield f"a path width or extension {where}", kdb.Point(value, 0)


def _shape_extents(
    layout: Any, cells: list[Any], span_limit: float
) -> Iterator[tuple[str, Any]]:
    """The bounding box of each shape, and of each path's centerline, that
    could be wider or taller than ``span_limit``, with a description of it. A
    cell layer whose whole extent is within the limit needs only its paths
    walked: a negative end extension puts a centerline outside that extent."""
    import klayout.db as kdb

    for cell in cells:
        for layer_index in layout.layer_indexes():
            box = cell.bbox_per_layer(layer_index)
            wide = not box.empty() and max(box.width(), box.height()) > span_limit
            flags = kdb.Shapes.SAll if wide else kdb.Shapes.SPaths
            for shape in cell.shapes(layer_index).each(flags):
                info = layout.get_info(layer_index)
                where = f"on layer {info.layer}/{info.datatype} in cell '{cell.name}'"
                yield f"a shape {where}", shape.bbox()
                if shape.is_path():
                    centerline = kdb.Box()
                    for point in shape.path.each_point():
                        centerline += point
                    yield f"a path centerline {where}", centerline


def assert_scale_fits(layout: Any, top_cell: Any, factor: float) -> None:
    """Raise :class:`DbuReconcileError` if multiplying the stored values under
    ``top_cell`` by ``factor`` would leave the signed 32-bit coordinate range,
    where KLayout wraps them without an error, or make one shape wider or
    taller than ``2**31 - 1``, where it reads a polygon back as empty.

    Each cell is measured in its own coordinates: a far-off child can sit
    under an opposite displacement, so the top cell's bounding box alone does
    not bound what is stored. ``Layout.transform`` also scales path points,
    widths, extensions and text sizes, which an outline does not bound, so
    those are measured too."""
    lowest = -((MAX_DBU_FACTOR + 1) // factor)
    highest = MAX_DBU_FACTOR // factor
    cells = _reachable_cells(layout, top_cell)
    for what, point in chain(
        _instance_vectors(layout, cells),
        _extent_corners(layout, cells),
        _stored_shape_values(layout, cells),
    ):
        if min(point.x, point.y) < lowest or max(point.x, point.y) > highest:
            raise DbuReconcileError(
                f"cannot be refined by a factor of {factor}: {what} carries "
                f"coordinate ({point.x}, {point.y}) dbu, which scales past the "
                f"signed 32-bit limit of [{-MAX_DBU_FACTOR - 1}, {MAX_DBU_FACTOR}]"
            )
    for what, box in _shape_extents(layout, cells, highest):
        if max(box.width(), box.height()) > highest:
            raise DbuReconcileError(
                f"cannot be refined by a factor of {factor}: {what} spans "
                f"{box.width()} x {box.height()} dbu, and scaled its width and "
                f"height may not exceed {MAX_DBU_FACTOR}"
            )


def _assert_grid_exact(
    layout: Any, top_cell: Any, ratio: int, target_dbu: float | None = None
) -> None:
    """Raise :class:`DbuReconcileError` unless everything ``copy_tree`` will
    carry out of ``top_cell``'s cell tree lies exactly on the coarser grid
    the composed cell is written at -- every coordinate a multiple of
    ``ratio`` database units (``ratio`` = target-dbu / this layout's own
    dbu). The measurement is split across the ``_*_offender`` helpers
    (path parameters, polygon vertices, texts and instance vectors).
    The first offender
    names the offending layer (or text/instance vector) and one offending
    coordinate. A pass returns ``None`` and the caller may divide safely."""
    cells = _reachable_cells(layout, top_cell)
    for check in (
        _stored_shape_offender,
        _shape_vertex_offender,
        _instance_vector_offender,
    ):
        offender = check(layout, cells, ratio)
        if offender is None:
            continue
        what, detail = offender
        composed_dbu_um = target_dbu if target_dbu is not None else layout.dbu * ratio
        raise DbuReconcileError(
            f"cannot be composed at the required dbu={composed_dbu_um}: "
            f"{what} carries {detail} dbu, which is not on the "
            f"ratio-{ratio} ({composed_dbu_um}um) grid -- composing would "
            "silently round it, so the request is refused and no output is "
            "written"
        )


def reconcile_block_dbu(src_layout: Any, top_cell: Any, target_dbu: float) -> int:
    """Rescale ``src_layout``'s own dbu onto ``target_dbu`` exactly, and
    return the integer ratio used, so the caller can record it in its
    rescale warning.

    ``src_layout.dbu > target_dbu`` (#1514's refinement direction) scales
    integer coordinates *up* by the exact integer ratio -- lossless as long as
    every scaled value fits, which :func:`assert_scale_fits` checks first.
    ``src_layout.dbu < target_dbu`` (#5721's coarsening direction) divides
    coordinates, which is exact only when every coordinate is already a
    multiple of the ratio: :func:`_assert_grid_exact` measures the whole
    reachable cell tree first, and a failure raises :class:`DbuReconcileError`
    naming one offending coordinate rather than letting
    ``kdb.Layout.transform`` round. An exact-integer ratio in either
    direction performs the ``transform`` + dbu swap in place; a non-integer
    ratio raises without touching the layout.
    """
    original_dbu = src_layout.dbu
    if dbu_matches(original_dbu, target_dbu):
        src_layout.dbu = target_dbu
        return 1
    ratio = exact_dbu_factor(original_dbu, target_dbu)
    if original_dbu > target_dbu:
        if ratio is None:
            raise DbuReconcileError(
                f"has dbu={original_dbu}, which does not evenly divide the "
                f"composed cell's dbu={target_dbu} -- every block's dbu must "
                "be an exact integer multiple of the finest block's own dbu "
                "to be losslessly reconciled"
            )
        if ratio > MAX_DBU_FACTOR:
            raise DbuReconcileError(
                f"cannot be refined: factor {ratio} exceeds the signed 32-bit "
                f"limit of {MAX_DBU_FACTOR}"
            )
        assert_scale_fits(src_layout, top_cell, ratio)
        import klayout.db as kdb

        src_layout.transform(kdb.ICplxTrans(float(ratio)))
    else:
        if ratio is None:
            raise DbuReconcileError(
                f"has dbu={original_dbu}, which the composed cell's "
                f"dbu={target_dbu} does not evenly divide -- a finer block "
                "can only be losslessly coarsened onto the composed dbu when "
                "the ratio is an exact integer and every coordinate lies on "
                "that coarser grid"
            )
        _assert_grid_exact(src_layout, top_cell, ratio, target_dbu)
        import klayout.db as kdb

        src_layout.transform(kdb.ICplxTrans(1.0 / float(ratio)))
    src_layout.dbu = target_dbu
    return ratio


def rescale_stream(layout: Any, target_dbu: float) -> int:
    """Rescale **every** cell of ``layout`` onto the coarser ``target_dbu``
    exactly, in place, and return the integer ``factor`` the stored values
    were divided by (issue #10340).

    The whole-stream counterpart of :func:`reconcile_block_dbu`'s coarsening
    branch, for a stream that already exists rather than a block being
    composed. Three things differ, each the issue's own rule:

    - the walk is the whole layout, every cell by index -- a cell under a
      second top cell, or one no top cell calls at all, is checked and
      rescaled like any other, where a composition carries one top cell's
      tree;
    - only the coarsening direction is taken. A target finer than the
      layout's own dbu, or not an exact integer multiple of it, is refused
      where :func:`reconcile_block_dbu` refines (always losslessly): here
      nothing asks for a finer grid, so a finer target is a mistake to
      report, not a request to honour;
    - a target equal to the layout's own dbu (up to stream-encoding noise,
      :func:`dbu_matches`) is ``factor`` ``1``: nothing to divide, and the dbu
      is only written back as ``target_dbu`` exactly.

    Every stored database value is then divided by ``factor`` through
    ``kdb.Layout.transform`` -- coordinates, path widths and extensions,
    text sizes, instance displacements and array vectors -- which rounds to
    nearest. The checks measure stored path and text fields, instance
    displacements and array vectors, and each cell's shape outlines. The
    outline check catches edges that would round even when a path's stored
    width divides evenly. The first off-grid value raises
    :class:`DbuReconcileError` before the layout is modified.
    """
    source_dbu = layout.dbu
    if dbu_matches(source_dbu, target_dbu):
        layout.dbu = target_dbu
        return 1
    if target_dbu < source_dbu:
        raise DbuReconcileError(
            f"has dbu={source_dbu}, and the target dbu={target_dbu} is finer "
            "still -- a stream is only rescaled onto a coarser unit, a whole "
            "multiple of its own dbu, so the request is refused and no output "
            "is written"
        )
    factor = exact_dbu_factor(source_dbu, target_dbu)
    if factor is None:
        raise DbuReconcileError(
            f"has dbu={source_dbu}, which the target dbu={target_dbu} is not "
            "an exact integer multiple of -- a stream can only be rescaled "
            "onto a whole multiple of its own dbu, so the request is refused "
            "and no output is written"
        )
    cells = [layout.cell(index) for index in range(layout.cells())]
    for check in (
        _stored_shape_offender,
        _shape_vertex_offender,
        _instance_vector_offender,
    ):
        offender = check(layout, cells, factor)
        if offender is None:
            continue
        what, detail = offender
        raise DbuReconcileError(
            f"cannot be rescaled onto dbu={target_dbu}: {what} carries "
            f"{detail} dbu, which is not a multiple of the factor {factor} "
            f"-- rescaling would round it, so the request is refused and no "
            "output is written"
        )

    import klayout.db as kdb

    layout.transform(kdb.ICplxTrans(1.0 / float(factor)))
    layout.dbu = target_dbu
    return factor
