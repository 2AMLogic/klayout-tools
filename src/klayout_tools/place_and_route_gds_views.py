"""Plan the GDS views of the DEF/GDS merge before any of them is read into the
stream: which macro views to merge, in what order, and which names a generated
cell alias must leave alone.
"""

from __future__ import annotations

import os
from typing import Any

from ._c_stdout import read_layout
from .place_and_route_gds_cells import _is_empty


def macro_gds_views(
    kdb: Any, macros: list[dict[str, Any]], cell_gds: str | list[str]
) -> tuple[list[tuple[str, frozenset[str], frozenset[str]]], frozenset[str]]:
    """``(views, literal_names)`` for one merge.

    ``views`` are the macro GDS views to merge, as ``(path, provides,
    reserved)``: the masters the file is declared for, and the names its cells
    may not take.

    Every placement of a shared hard-macro master may declare the same GDS.
    KLayout merges same-named cells on read, so importing one file once per
    placement piles its geometry into the shared master again each time
    (issue #9682). Key on the canonical path so a relative, absolute or
    symlinked spelling of one file counts once, under the first declaration's
    own path. Declaration order is kept, except that a view drawing another
    view's master follows that view, so an identical copy is reused.

    ``literal_names`` are the names containing ``$`` that any external cell or
    macro view spells out, defined or only referenced. Every view is scanned
    up front, so an alias generated for an earlier view cannot capture a
    reference in a later one. A standard-cell library given as one path is not
    scanned: its names are in the stream before any alias is generated.
    """
    declared = frozenset(m["cell_name"] for m in macros if m.get("cell_name"))
    paths: dict[str, str] = {}
    names: dict[str, set[str]] = {}
    for macro in macros:
        if macro["gds"] is None:
            continue
        canonical = os.path.realpath(macro["gds"])
        paths.setdefault(canonical, macro["gds"])
        provided = names.setdefault(canonical, set())
        if macro.get("cell_name"):
            provided.add(macro["cell_name"])
    views = [
        (paths[key], frozenset(provided), declared - provided)
        for key, provided in names.items()
    ]
    external = [] if isinstance(cell_gds, str) else cell_gds
    scanned: dict[str, frozenset[str]] = {path: frozenset() for path in external}
    scanned.update({path: reserved for path, _, reserved in views})
    if len(scanned) < 2:
        return views, frozenset()
    drawn_masters: dict[str, int] = {}
    literal_names: set[str] = set()
    for path, reserved in scanned.items():
        drawn_masters[path], suffixed = _view_names(kdb, path, reserved)
        literal_names |= suffixed
    views.sort(key=lambda view: drawn_masters[view[0]])
    return views, frozenset(literal_names)


def _view_names(
    kdb: Any, gds_path: str, reserved: frozenset[str]
) -> tuple[int, frozenset[str]]:
    """Count other masters drawn here and collect literal names containing '$'."""
    layout = kdb.Layout()
    try:
        read_layout(layout, gds_path)
    except Exception:  # the merge reads it again and names the failure
        return 0, frozenset()
    cells = (layout.cell(name) for name in reserved)
    drawn = sum(1 for cell in cells if cell is not None and not _is_empty(cell))
    return drawn, frozenset(
        cell.name for cell in layout.each_cell() if "$" in cell.name
    )
