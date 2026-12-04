"""Compact column placement for ``klt gen-compose`` (#8880).

:func:`compute_compact_targets` derives deterministic ``bbox_um`` lower-left
targets for a mixed-size set of blocks from their oriented footprints and the
declared ``placement.spacing_um`` alone -- no caller-declared origins. The
offsets themselves stay in :func:`klayout_tools.gen_compose.compose`, which
feeds the targets through the same ``resolve_bbox_target_offsets`` anchor
``"row"`` uses between neighbours, so the existing GDS, report, routing and
placement-gate paths are untouched.
"""

from __future__ import annotations

from fractions import Fraction


def _decimal_um(value: float) -> Fraction:
    """``value`` as an exact decimal -- the way the placement gate reads one.

    Request dimensions are decimal micrometres, and ``float`` arithmetic on
    their sums lands a few ulps either side of the exact edge (``0.3 - 0.1``
    is ``0.19999999999999998``). Under ``spacing_um: 0`` an edge that lands
    low is a positive-area intersection for ``options.check_placement``, so
    the targets are summed exactly and converted to ``float`` only at the
    end: a short decimal's nearest float prints back as that same decimal,
    which is what the gate re-reads.
    """
    return Fraction(str(value))


def _extent_um(bbox_um: dict[str, float], axis: str) -> Fraction:
    return _decimal_um(bbox_um[f"{axis}1"]) - _decimal_um(bbox_um[f"{axis}0"])


def compute_compact_targets(
    order: list[str],
    bboxes_um: dict[str, dict[str, float]],
    spacing_um: float,
) -> dict[str, dict[str, float]]:
    """Compute the ``bbox_um`` lower-left target of every block for
    ``placement.strategy: "compact"`` (#8880).

    Blocks are stacked into columns in ``placement.order``: each one goes to
    the first column with vertical room for it, opening a new column only
    when none has. A column's height is the tallest oriented footprint in the
    request, so every block fits a column of its own and the column count is
    bounded by the block count. Once columns are assigned each is as wide as
    its widest block, and columns sit ``spacing_um`` apart along ``x``
    exactly as blocks in a column sit ``spacing_um`` apart along ``y``.

    The result is deterministic -- the same request always yields the same
    targets -- and every pair of footprints is separated by at least
    ``spacing_um`` on one axis. It is a heuristic, not a minimum-area
    packing: nothing rotates a block or chooses an outline.

    ``bboxes_um`` maps every block ``id`` in ``order`` to its own oriented
    (pre-translation) ``bbox_um`` -- the same dict ``compute_row_offsets``
    reads. Returns a dict mapping each ``id`` in ``order`` to its
    ``{"x": float, "y": float}`` target, the shape ``resolve_bbox_target_offsets``
    consumes.
    """
    gap = _decimal_um(spacing_um)
    widths = {block_id: _extent_um(bboxes_um[block_id], "x") for block_id in order}
    heights = {block_id: _extent_um(bboxes_um[block_id], "y") for block_id in order}
    column_height = max(heights.values())
    columns: list[list[str]] = []
    cursors: list[Fraction] = []  # lower-left y of the next footprint per column
    targets: dict[str, dict[str, float]] = {}
    for block_id in order:
        height = heights[block_id]
        index = next(
            (i for i, y in enumerate(cursors) if y + height <= column_height), None
        )
        if index is None:
            index = len(columns)
            columns.append([])
            cursors.append(Fraction(0))
        columns[index].append(block_id)
        targets[block_id] = {"x": 0.0, "y": float(cursors[index])}
        cursors[index] += height + gap
    column_x = Fraction(0)
    for column in columns:
        for block_id in column:
            targets[block_id]["x"] = float(column_x)
        column_x += max(widths[block_id] for block_id in column) + gap
    return targets


def resolve_placement_targets(
    strategy: str,
    order: list[str],
    bboxes_um: dict[str, dict[str, float]],
    spacing_um: float,
    declared_targets: dict[str, dict[str, float]] | None,
) -> dict[str, dict[str, float]] | None:
    """The bbox-corner targets a placement anchors on.

    ``"compact"`` declares none: its column targets are computed here. Every
    other strategy gets ``declared_targets`` back unchanged -- the caller's
    ``placement.target_bbox_um`` under ``"explicit"``, else ``None``.
    """
    if strategy == "compact":
        return compute_compact_targets(order, bboxes_um, spacing_um)
    return declared_targets
