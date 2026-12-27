"""The ``--tile`` abutment-context helpers of ``klt drc`` (issue #4226).

Split out of :mod:`klayout_tools.drc` (joining :mod:`.drc_layer_selection`
and :mod:`.drc_rerun_replay`) so that module stays under its per-file size
ceiling. Pure move, unchanged: :func:`parse_tile` the flag parser,
:func:`_tile_top_cells` the arrayed wrapper swap, and
:func:`_restrict_to_tile_centre` the report-time restriction to the centre
instance. :mod:`klayout_tools.drc` re-exports ``parse_tile`` and
``_PR_BOUNDARY_LAYER`` under their old names.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .drc import _DrcSetup, _DrcState

#: Reserved annotation layer carrying a cell's abutment boundary (see
#: "Reserved annotation layer" in docs/cli/drc.md). Preferred over the
#: geometry bbox as the tile pitch when a cell draws one.
_PR_BOUNDARY_LAYER = (235, 4)


def parse_tile(raw: str | None) -> tuple[int, int] | None:
    """Parse a ``--tile`` value (issue #4226): ``<cols>x<rows>``, each a
    positive odd integer so one instance sits exactly at the array centre.
    ``None`` stays ``None``; anything malformed is a :class:`DrcError`."""
    from .drc import DrcError  # local: `drc` re-exports this module

    if raw is None:
        return None
    match = re.fullmatch(r"(\d+)[xX](\d+)", raw.strip())
    if match is None:
        raise DrcError(f"--tile must look like <cols>x<rows>, e.g. 3x1 (got {raw!r})")
    cols, rows = int(match.group(1)), int(match.group(2))
    if cols < 1 or rows < 1 or cols % 2 == 0 or rows % 2 == 0:
        raise DrcError(
            f"--tile counts must be positive odd integers so the checked cell "
            f"sits at the array centre (got {raw!r})"
        )
    return cols, rows


def _tile_pitch_box(layout: Any, cell: Any) -> Any:
    """The abutment box of ``cell``: its ``prBoundary`` shapes' bbox when it
    draws any, else the cell's own bbox. Empty for an empty cell."""
    index = layout.find_layer(*_PR_BOUNDARY_LAYER)
    if index is not None:
        box = cell.bbox_per_layer(index)
        if not box.empty():
            return box
    return cell.bbox()


def _tile_top_cells(
    layout: Any, top_cells: list[Any], tile: tuple[int, int]
) -> tuple[list[Any], dict[str, tuple[str, Any]]]:
    """Swap each top cell for an in-memory wrapper holding a
    ``cols x rows`` array of it at its abutment pitch (issue #4226). The
    array is offset so the centre instance sits at the original coordinates;
    the returned windows map each wrapper's name to ``(original name, that
    instance's pitch box)``. An empty cell, or a 1x1 tile, is left as is."""
    import klayout.db as kdb

    cols, rows = tile
    if (cols, rows) == (1, 1):
        return top_cells, {}
    checked: list[Any] = []
    windows: dict[str, tuple[str, Any]] = {}
    for cell in top_cells:
        box = _tile_pitch_box(layout, cell)
        if box.empty() or box.width() == 0 or box.height() == 0:
            checked.append(cell)
            continue
        wrapper = layout.create_cell(f"{cell.name}__klt_tile")
        pitch_x, pitch_y = box.width(), box.height()
        wrapper.insert(
            kdb.CellInstArray(
                cell.cell_index(),
                kdb.Trans(-(cols // 2) * pitch_x, -(rows // 2) * pitch_y),
                kdb.Vector(pitch_x, 0),
                kdb.Vector(0, pitch_y),
                cols,
                rows,
            )
        )
        checked.append(wrapper)
        windows[wrapper.name] = (cell.name, box)
    return checked, windows


def _overlaps_window(low: int, high: int, start: int, stop: int) -> bool:
    """Whether the marker span ``[low, high]`` falls in the half-open window
    ``[start, stop)``: by interior overlap, or -- for a zero-extent span -- by
    containing point. Merely touching the window edge does not count, so a
    marker lying wholly in a neighbour instance is excluded."""
    if low == high:
        return start <= low < stop
    return low < stop and high > start


def _restrict_to_tile_centre(state: _DrcState, setup: _DrcSetup) -> None:
    """Keep only the markers overlapping the centre instance's window,
    relabelled to the original cell (issue #4226): neighbour-only
    markers are dropped so the array's edge instances raise no findings."""
    kept: list[dict[str, Any]] = []
    for violation in state.violations:
        entry = setup.tile_windows.get(violation["cell"])
        if entry is None:
            kept.append(violation)
            continue
        original, window = entry
        bbox = violation["bbox"]
        # Overlap, not centre-in-window: a violation on a conductor merged
        # across instances spans several of them and must still be reported.
        if not (
            _overlaps_window(bbox["left"], bbox["right"], window.left, window.right)
            and _overlaps_window(bbox["bottom"], bbox["top"], window.bottom, window.top)
        ):
            continue
        path = violation["source_path"]
        # The array instance of the cell under check is not a real child of
        # it: drop that first hop so attribution matches an untiled run.
        path = path[1:] if path else None
        violation["cell"] = original
        violation["source_path"] = path or None
        violation["source_cell"] = path[-1] if path else None
        kept.append(violation)
    state.violations = kept
    counts: dict[str, int] = {}
    for violation in kept:
        counts[violation["rule"]] = counts.get(violation["rule"], 0) + 1
    state.rule_counts = counts
