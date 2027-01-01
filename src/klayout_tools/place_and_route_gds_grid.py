"""Library geometry the tech LEF's grid cannot hold (issue #12174).

The DEF->GDS merge and every repair run at the tech LEF's dbu (0.001 um on
asap7), and a GDS view is scaled onto it on import, which rounds any finer
vertex the view draws (asap7's standard cells are at 0.00025 um). Refining the
finished stream cannot bring those vertices back.

So when the stream is written finer than the LEF grid and a cell it draws was
rounded, the views are merged a second time, into a copy of the DEF-only
layout already at the output dbu, and those exact cells replace the rounded
ones before the repairs, which then judge the geometry that is written. The
geometry a repair draws still takes whole LEF database units.
Whatever the written grid still cannot hold is reported (``gds_view_rounding``
plus a warning), never dropped silently.
"""

from __future__ import annotations

from math import ceil
from typing import Any

from .gen_compose_dbu import (
    DbuReconcileError,
    assert_scale_fits,
    reconcile_block_dbu,
)
from .gen_compose_dbu_grid import common_dbu_ratio
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_gds_cells import _is_empty

#: Cap on the cell names one view lists in the report and in its warning;
#: ``cell_count`` stays exact.
_MAX_REPORTED_CELLS = 20
_MAX_WARNED_CELLS = 5


def draws_any(layout: Any, rounded: list[dict[str, Any]]) -> bool:
    """Whether ``layout`` holds any cell that ``rounded`` names."""
    return any(layout.cell(name) is not None for v in rounded for name in v["cells"])


def refine_cells_in_place(
    layout: Any, top: Any, factor: int, target_dbu: float
) -> None:
    """Lossless refinement onto ``target_dbu`` that keeps every cell's name,
    so the two merges can be matched up by name (``scale_and_snap`` would add
    ``<name>$VAR<n>`` copies of a master placed in several orientations)."""
    try:
        assert_scale_fits(layout, top, factor)
        reconcile_block_dbu(layout, top, target_dbu)
    except DbuReconcileError as exc:
        raise PlaceAndRouteError(f"the merged GDS {exc}") from exc


def drawn_cell_names(layout: Any) -> frozenset[str]:
    """The cells that already draw something: before the library merge, the
    DEF's own (top, vias, fill), which :func:`restore_exact_cells` leaves."""
    return frozenset(c.name for c in layout.each_cell() if not _is_empty(c))


def check_collapsed_library_cells(layout: Any, rounded: list[dict[str, Any]]) -> None:
    """Name definitions lost to grid conversion before checking for unmatched cells."""
    for view in rounded:
        for name in view["collapsed"]:
            if layout.cell(name) is not None:
                raise PlaceAndRouteError(
                    f"cell '{name}' from GDS view '{view['gds']}' "
                    f"(dbu {view['gds_dbu_um']} um) collapsed on the "
                    f"{layout.dbu} um merge grid"
                )


def prune_unused_library_cells(layout: Any, top: Any) -> None:
    """Keep ``top`` and its descendants. Pruning from the other top cells
    would delete ``top`` itself when a library cell references its name."""
    keep = {top.cell_index(), *top.called_cells()}
    unused = [c.cell_index() for c in layout.each_cell() if c.cell_index() not in keep]
    for index in unused:
        layout.delete_cell(index)


def restore_exact_cells(
    layout: Any, top: Any, exact: Any, def_cells: frozenset[str]
) -> None:
    """Replace each library cell of ``layout`` with its definition in
    ``exact``, which is at the same dbu. ``def_cells`` are left as they are."""
    # Parents first, so a child only `exact` names (two definitions the LEF
    # grid could not tell apart) exists before it is filled.
    for index in list(exact.each_cell_top_down()):
        source = exact.cell(index)
        target = layout.cell(source.name)
        if target is None or source.name in def_cells:
            continue
        # The exact grid can assign an empty leaf a name the rounded grid drew.
        target.clear()
        target.copy_shapes(source)
        for inst in source.each_inst():
            child = exact.cell(inst.cell_index).name
            node = layout.cell(child)
            if node is None:
                node = layout.create_cell(child)
            array = inst.cell_inst.dup()
            array.cell_index = node.cell_index()
            placed = target.insert(array)
            for key, value in (inst.properties() or {}).items():
                placed.set_property(key, value)
    prune_unused_library_cells(layout, top)


def _preserving_output_dbu(
    layout: Any, lef_dbu: float, view_dbu: float
) -> float | None:
    ratio = common_dbu_ratio(view_dbu, lef_dbu)
    if ratio is None or ratio.numerator == 1:
        return None
    common_dbu = lef_dbu / ratio.numerator
    try:
        # A common grid is only useful when the design can fit on it.
        factor = ceil(layout.dbu / common_dbu)
        if factor > 1:
            assert_scale_fits(layout, layout.top_cell(), factor)
    except DbuReconcileError:
        return None
    return common_dbu


def view_rounding_report(
    layout: Any, rounded: list[dict[str, Any]], grid_um: float, lef_dbu_um: float
) -> dict[str, Any]:
    """The ``gds_view_rounding`` response object for the finished ``layout``:
    only cells it actually holds are listed, not a library's unused masters.
    ``grid_um`` is the dbu the views were held on."""
    views = []
    for view in rounded:
        names = sorted({n for n in view["cells"] if layout.cell(n) is not None})
        if not names:
            continue
        view_dbu = view["gds_dbu_um"]
        views.append(
            {
                "gds": view["gds"],
                "gds_dbu_um": view_dbu,
                "cell_count": len(names),
                "cells": names[:_MAX_REPORTED_CELLS],
                "preserving_output_dbu_um": _preserving_output_dbu(
                    layout, lef_dbu_um, view_dbu
                ),
            }
        )
    status = "rounded" if views else "exact"
    return {"status": status, "grid_um": grid_um, "views": views}


def view_rounding_warnings(report: dict[str, Any] | None) -> list[str]:
    """One response warning per GDS view the merged stream rounded."""
    if report is None:
        return []
    warnings = []
    for view in report["views"]:
        names = ", ".join(view["cells"][:_MAX_WARNED_CELLS])
        if view["cell_count"] > _MAX_WARNED_CELLS:
            names += ", ..."
        text = (
            f"gds_view_rounding: {view['cell_count']} cell(s) of GDS view "
            f"'{view['gds']}' (dbu {view['gds_dbu_um']} um) were rounded onto a "
            f"{report['grid_um']} um grid, so the merged GDS does not hold their "
            f"source geometry exactly: {names}."
        )
        if view["preserving_output_dbu_um"] is not None:
            text += (
                " Set request.output_dbu_um to "
                f"{view['preserving_output_dbu_um']} to preserve it."
            )
        warnings.append(text)
    return warnings
