"""Which definition a cell name carries when a macro's GDS view is merged into
the routed stream (issue #11290).

KLayout merges same-named cells on read. A routed block used as a hard macro
carries the library masters it placed, and two independent macros may each
name a private cell alike (``via_local``). So before a macro view is read,
every cell of it whose name the stream already defines is either

- the same definition -- same geometry, labels and child placements -- and is
  emptied, so the stream's copy stands and nothing is laid over it, or
- a different one, and is renamed ``<name>$<n>``, so both hierarchies are
  kept and each reference reaches the definition its own file gave it.

The macro master a view is declared to provide cannot be renamed -- the DEF
places that name -- so a second, different definition of it is an error.
Every other declared master name is reserved: a view's own cell of that name
never fills the master, whether another view provides it later or, for a
LEF-only macro, none does.
"""

from __future__ import annotations

import math
import os
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from ._c_stdout import native_stdout_to_stderr, read_layout
from ._layout import write_layout
from .gen_compose_dbu import DbuReconcileError, assert_scale_fits, dbu_matches
from .gen_compose_dbu_grid import common_dbu_ratio, off_grid_cells
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_single_pin_nets import _DEF_INSTANCE_NAME_PROPERTY_ID


def macro_gds_views(
    kdb: Any, macros: list[dict[str, Any]]
) -> list[tuple[str, frozenset[str], frozenset[str]]]:
    """The macro GDS views to merge, as ``(path, provides, reserved)``: the
    masters the file is declared for, and the names its cells may not take.

    Every placement of a shared hard-macro master may declare the same GDS.
    KLayout merges same-named cells on read, so importing one file once per
    placement piles its geometry into the shared master again each time
    (issue #9682). Key on the canonical path so a relative, absolute or
    symlinked spelling of one file counts once, under the first declaration's
    own path. Declaration order is kept, except that a view drawing another
    view's master follows that view, so an identical copy is reused.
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
    if len(views) < 2 or not declared:
        return views
    drawn_masters, suffixed_names = {}, {}
    for path, _, reserved in views:
        drawn_masters[path], suffixed_names[path] = _macro_view_names(
            kdb, path, reserved
        )
    literal_names = frozenset().union(*suffixed_names.values())
    views.sort(key=lambda view: drawn_masters[view[0]])
    # A generated suffix must not capture a literal reference in a later view.
    return [
        (path, provides, reserved | (literal_names - suffixed_names[path]))
        for path, provides, reserved in views
    ]


def _macro_view_names(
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


def clear_lef_abstracts(layout: Any, top: Any) -> tuple[frozenset[str], frozenset[str]]:
    """Replace component abstracts while preserving DEF via and fill hierarchies.

    Return the names of the placed masters and routed vias before library
    cells enter the layout. Layout copies can change their cell indices.
    """
    placed: set[str] = set()
    routing: set[int] = set()
    for inst in top.each_inst():
        if inst.property(_DEF_INSTANCE_NAME_PROPERTY_ID):
            placed.add(inst.cell.name)
        else:
            routing.add(inst.cell_index)
    for index in tuple(routing):
        routing.update(layout.cell(index).called_cells())

    vias = set()
    for cell in layout.each_cell():
        if cell.cell_index() in routing:
            if cell.name.startswith("VIA_"):
                vias.add(cell.name)
        elif cell.cell_index() != top.cell_index():
            cell.clear()
    return frozenset(placed), frozenset(vias)


@dataclass
class PlacedCellSources:
    """Ownership of the standard-cell masters actually placed by the DEF."""

    masters: frozenset[str]
    paths: dict[str, str] = field(default_factory=dict)

    def record(self, kdb: Any, layout: Any, path: str) -> frozenset[str]:
        """Match the original names and drawn geometry on the source grid."""
        provided = set()
        for cell in layout.each_cell():
            name = cell.name
            if name in self.masters and _draws_area(kdb, cell):
                if name in self.paths:
                    raise PlaceAndRouteError(
                        f"placed master '{name}' is drawn in both "
                        f"'{self.paths[name]}' and '{path}'"
                    )
                self.paths[name] = path
                provided.add(name)
        return frozenset(provided)

    def require_complete(self) -> dict[str, str]:
        missing = self.masters - self.paths.keys()
        if missing:
            raise PlaceAndRouteError(
                "no drawn GDS definition for placed master(s): "
                + ", ".join(sorted(missing))
            )
        return self.paths


@dataclass
class LibraryMergeInfo:
    """Source facts for validating and reporting one library merge."""

    rounded: list[dict[str, Any]] = field(default_factory=list)
    master_gds: dict[str, str] = field(default_factory=dict)
    empty_macro_leaves: set[str] = field(default_factory=set)


def _defined_empty_leaves(layout: Any, masters: frozenset[str]) -> set[int]:
    """Indices survive renaming. Identify the leaves on their source grid."""
    leaves: set[int] = set()
    for name in masters:
        master = layout.cell(name)
        if master is None:
            continue
        for index in master.called_cells():
            child = layout.cell(index)
            if child.is_empty() and not child.is_ghost_cell():
                leaves.add(index)
    return leaves


def _merge_gds_view(
    kdb: Any,
    main_layout: Any,
    gds_path: str,
    *,
    provides: frozenset[str] | None = None,
    reserved: frozenset[str] = frozenset(),
    sources: dict[str, str] | None = None,
    info: LibraryMergeInfo | None = None,
    external: PlacedCellSources | None = None,
) -> None:
    """Merge a GDS view (the standard-cell library GDS, or a macro's own
    declared ``gds``) into ``main_layout``, preserving ``main_layout``'s own
    DBU regardless of ``gds_path``'s own declared DBU (issue #1090).

    A plain ``main_layout.read(gds_path)`` on an existing, non-empty
    ``Layout`` silently *adopts* the incoming GDS stream's own DBU whenever
    it differs from ``main_layout.dbu``, without rescaling geometry already
    present: every DEF-derived shape (correct at the DEF's own DBU, itself
    resolved from the tech LEF per #1032) then gets silently *reinterpreted*
    at the GDS's own DBU, doubling (or halving) every DEF-derived coordinate
    in real microns while the standard-cell/macro geometry from this same
    read stays correct -- a plausible-looking but wrong merged GDS that
    passes the "empty (unmatched) cells"/"orphan cells" checks below.

    Reading the incoming view into its own scratch ``Layout``, rescaling it
    (only when its DBU differs) to ``main_layout.dbu``, and re-serializing
    it via a temp file keeps both sides in one coordinate system: the
    DBU-adoption above then only ever applies to the scratch layout's own
    (already-rescaled) content, never to ``main_layout``'s existing geometry.

    A Magic view is refused (issue #10749) through the shared guarded reader.

    Macro views declare the masters they provide. External cell views
    discover them from each stream before grid conversion. In both cases
    :func:`resolve_shared_cells` preserves private child definitions.

    A view finer than ``main_layout`` can draw off its grid, and scaling
    then rounds it. ``info.rounded`` gains one entry naming those cells, and
    those left with no drawn area (issue #12174).
    """
    scratch = kdb.Layout()
    read_layout(scratch, gds_path)
    empty_leaves = _defined_empty_leaves(scratch, provides or frozenset())
    if external is not None:
        provides = external.record(kdb, scratch, gds_path)
        reserved = reserved | (external.masters - provides)
    view_dbu = scratch.dbu
    off_grid: list[Any] = []
    collapsed: list[Any] = []
    if scratch.dbu != main_layout.dbu:
        if info is not None:
            off_grid = off_grid_view_cells(scratch, main_layout.dbu)
        if provides is None and off_grid:
            _check_def_collisions(main_layout, gds_path, off_grid)
        factor = scratch.dbu / main_layout.dbu
        _check_view_fits(scratch, factor)
        drawn = [cell for cell in off_grid if _draws_area(kdb, cell)]
        scratch.transform(kdb.ICplxTrans(factor))
        scratch.dbu = main_layout.dbu
        collapsed = [cell for cell in drawn if not _draws_area(kdb, cell)]
    if provides is not None:
        resolve_shared_cells(
            kdb,
            main_layout,
            scratch,
            gds_path=gds_path,
            provides=provides,
            reserved=reserved,
            sources={} if sources is None else sources,
            empty_leaves=empty_leaves,
        )
        if info is not None:
            info.empty_macro_leaves.update(scratch.cell(i).name for i in empty_leaves)
    if info is not None and off_grid:
        # Read the names now: a shared cell may just have been renamed.
        info.rounded.append(
            {
                "gds": gds_path,
                "gds_dbu_um": view_dbu,
                "cells": [cell.name for cell in off_grid],
                "collapsed": [cell.name for cell in collapsed],
            }
        )

    # Temp-file round trip rather than ``Layout.write_bytes``/``read_bytes``:
    # the in-memory byte API is 0.30-only (issue #5768).
    with tempfile.TemporaryDirectory() as tmp:
        scratch_path = os.path.join(tmp, "scratch.gds")
        write_layout(scratch, scratch_path, PlaceAndRouteError)
        with native_stdout_to_stderr():
            main_layout.read(scratch_path, kdb.LoadLayoutOptions())


def _check_view_fits(layout: Any, factor: float) -> None:
    """Refuse to scale a view up past the signed 32-bit coordinate range,
    where KLayout wraps a coordinate without an error. The rounded LEF-grid
    copy of the view does not bound its source coordinates."""
    if factor <= 1:
        return
    if dbu_matches(factor, round(factor)):
        factor = round(factor)
    for top in layout.top_cells():
        try:
            assert_scale_fits(layout, top, factor)
        except DbuReconcileError as exc:
            raise PlaceAndRouteError(f"the view {exc}") from exc


def _draws_area(kdb: Any, cell: Any) -> bool:
    """Whether ``cell`` or its children draw any polygon area. A box or path
    scaled to zero width keeps its shape record but draws nothing."""
    # In floating point: an integer area truncates a sliver's half dbu to 0.
    return any(
        polygon.to_dtype(1.0).area() > 0
        for index in cell.layout().layer_indexes()
        for polygon in kdb.Region(cell.begin_shapes_rec(index)).each()
    )


def off_grid_view_cells(layout: Any, target_dbu: float) -> list[Any]:
    """Cells whose stored geometry or label anchors move at ``target_dbu``.

    A validated ratio permits native grid checks. For other DBU pairs, check
    the scaled values directly, including values close to a grid point.
    """
    ratio = common_dbu_ratio(layout.dbu, target_dbu)
    if ratio is not None:
        return off_grid_cells(layout, ratio.numerator)

    scale = layout.dbu / target_dbu

    def moves(value: int) -> bool:
        if not value:
            return False
        scaled = abs(value * scale)
        return not math.isfinite(scaled) or not dbu_matches(scaled, round(scaled))

    return [
        cell
        for cell in layout.each_cell()
        if any(moves(value) for value in _cell_geometry_values(layout, cell))
    ]


def _cell_geometry_values(layout: Any, cell: Any) -> Iterator[int]:
    import klayout.db as kdb

    for inst in cell.each_inst():
        for vector in (inst.trans.disp, inst.a, inst.b):
            yield vector.x
            yield vector.y
    for index in layout.layer_indexes():
        shapes = cell.shapes(index)
        for polygon in kdb.Region(shapes).each():
            holes = (polygon.each_point_hole(i) for i in range(polygon.holes()))
            for point in chain(polygon.each_point_hull(), *holes):
                yield point.x
                yield point.y
        for shape in shapes.each(kdb.Shapes.SPaths | kdb.Shapes.STexts):
            if shape.is_path():
                path = shape.path
                yield path.width
                yield path.bgn_ext
                yield path.end_ext
                for point in path.each_point():
                    yield point.x
                    yield point.y
            else:
                yield shape.text.x
                yield shape.text.y


def _check_def_collisions(layout: Any, gds_path: str, off_grid: list[Any]) -> None:
    """Refuse to overlay rounded standard-cell geometry onto DEF geometry.

    The two contributions would then share a definition, so the fine-grid
    merge could not replace the library contribution without losing repairs.
    Macro views resolve shared names separately before they are read.
    """
    for cell in off_grid:
        existing = layout.cell(cell.name)
        if existing is not None and not _is_empty(existing):
            raise PlaceAndRouteError(
                f"off-grid cell '{cell.name}' in GDS view '{gds_path}' collides "
                f"with a cell drawn by the DEF on its {layout.dbu} um grid"
            )


def resolve_shared_cells(
    kdb: Any,
    main_layout: Any,
    scratch: Any,
    *,
    gds_path: str,
    provides: frozenset[str],
    reserved: frozenset[str],
    sources: dict[str, str],
    empty_leaves: set[int] | None = None,
) -> None:
    """Rewrite ``scratch`` (one macro view, already at ``main_layout``'s DBU)
    so that reading it into ``main_layout`` changes no cell already defined
    there and fills no other view's master. ``provides`` names the macro
    masters ``gds_path`` is declared for. ``reserved`` protects other views'
    names. ``sources`` maps each settled name to the view that defined it.

    Cells are settled children first, so a parent is compared by the names
    its children ended up with. Explicit empty macro leaves participate in
    resolution alongside drawn definitions. Other empty cells can be filled.
    """
    if empty_leaves is None:
        empty_leaves = _defined_empty_leaves(scratch, provides)
    for index in list(scratch.each_cell_bottom_up()):
        cell = scratch.cell(index)
        if index not in empty_leaves and _is_empty(cell):
            continue
        name = cell.name
        candidate, reuse = _settle_name(
            kdb, main_layout, scratch, cell, reserved, sources
        )
        if candidate != name:
            if name in provides:
                earlier = sources.get(name, "an earlier view")
                raise PlaceAndRouteError(
                    f"macro cell '{name}' is defined differently by '{earlier}' "
                    f"and by '{gds_path}', and the DEF places one definition of "
                    "that name"
                )
            cell.name = candidate
        if reuse:
            cell.clear()
        else:
            sources[candidate] = gds_path


def _settle_name(
    kdb: Any,
    main_layout: Any,
    scratch: Any,
    cell: Any,
    reserved: frozenset[str],
    sources: dict[str, str],
) -> tuple[str, bool]:
    """``(name, reuse)``: the first of ``<name>``, ``<name>$1``, ... that
    ``cell`` may carry, and whether the stream already defines it there."""
    name = cell.name
    candidate, number = name, 0
    while True:
        if candidate == name or scratch.cell(candidate) is None:
            taken = main_layout.cell(candidate)
            if taken is not None and (candidate in sources or not _is_empty(taken)):
                if _same_definition(kdb, (main_layout, taken), (scratch, cell)):
                    return candidate, True
            elif candidate not in reserved and (taken is None or candidate == name):
                # Fill an existing placeholder only under its original name.
                return candidate, False
        number += 1
        candidate = f"{name}${number}"


def _is_empty(cell: Any) -> bool:
    return not cell.child_instances() and all(
        cell.shapes(index).is_empty() for index in cell.layout().layer_indexes()
    )


def _same_definition(kdb: Any, first: tuple[Any, Any], second: tuple[Any, Any]) -> bool:
    """Whether two ``(layout, cell)`` pairs at one DBU draw the same thing:
    the same merged geometry and labels per GDS layer, and the same child
    placements by name. How a rectangle is stored, and net properties, do
    not count."""
    if _placements(first[1]) != _placements(second[1]):
        return False
    ours, theirs = _gds_shapes(*first), _gds_shapes(*second)
    if ours.keys() != theirs.keys():
        return False
    for layer, shapes in ours.items():
        if _labels(kdb, shapes) != _labels(kdb, theirs[layer]):
            return False
        one, other = kdb.Region(), kdb.Region()
        one.insert(shapes)
        other.insert(theirs[layer])
        if not (one ^ other).is_empty():
            return False
    return True


def _placements(cell: Any) -> list[tuple[Any, ...]]:
    layout = cell.layout()
    return sorted(
        (
            layout.cell(inst.cell_index).name,
            str(inst.cplx_trans),
            str(inst.a),
            str(inst.b),
            inst.na,
            inst.nb,
        )
        for inst in cell.each_inst()
    )


def _gds_shapes(layout: Any, cell: Any) -> dict[tuple[int, int], Any]:
    """The shape containers a GDS stream of ``cell`` would carry."""
    found = {}
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        shapes = cell.shapes(index)
        if info.layer >= 0 and info.datatype >= 0 and not shapes.is_empty():
            found[(info.layer, info.datatype)] = shapes
    return found


def _labels(kdb: Any, shapes: Any) -> list[str]:
    return sorted(str(shape.text) for shape in shapes.each(kdb.Shapes.STexts))
