"""Validate the cell hierarchy and physical extent of a merged DEF/GDS layout."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .place_and_route_base import PlaceAndRouteError
from .place_and_route_gds_cells import LibraryMergeInfo

#: Database units per micron in the input DEF.
_DEF_UNITS_RE = re.compile(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)\s*;")
#: ``DIEAREA ( x0 y0 ) ( x1 y1 ) ;`` -- DEF's ``DIEAREA`` is technically an
#: arbitrary rectilinear polygon, but every point pair this regex captures
#: is reduced to its bounding box below, which is exact for the common
#: rectangular case and a conservative (over-)approximation otherwise.
_DEF_DIEAREA_RE = re.compile(r"DIEAREA\s+((?:\(\s*-?\d+\s+-?\d+\s*\)\s*)+);")
_DEF_DIEAREA_POINT_RE = re.compile(r"\(\s*(-?\d+)\s+(-?\d+)\s*\)")


def _parse_def_die_area_um(def_path: str) -> tuple[float, float, float, float] | None:
    """Parse ``def_path``'s own ``DIEAREA`` bounding box in real microns
    (``(x0_um, y0_um, x1_um, y1_um)``), or ``None`` when the DEF has no
    ``UNITS DISTANCE MICRONS``/``DIEAREA`` statement to parse -- an unusual
    but not necessarily invalid DEF, so the post-merge sanity check this
    backs (issue #1090's second, independent fix) is skipped rather than
    raising in that case, matching :func:`read_lef_header`'s own
    "malformed/absent input never raises" convention.
    """
    try:
        with open(def_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None

    units_match = _DEF_UNITS_RE.search(text)
    die_match = _DEF_DIEAREA_RE.search(text)
    if units_match is None or die_match is None:
        return None

    scale = float(units_match.group(1))
    points = [
        (int(x) / scale, int(y) / scale)
        for x, y in _DEF_DIEAREA_POINT_RE.findall(die_match.group(1))
    ]
    if len(points) < 2:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _cell_library_max_overhang_um(
    top_only: Any, cell_lef_macros: list[dict[str, Any]]
) -> float:
    """The largest amount any standard-cell definition merged into
    ``top_only`` draws its own GDS-view geometry beyond its own LEF
    ``SIZE`` box, measured from that box's own origin -- LEF's own
    convention: a macro's ``(0, 0)`` is its ``SIZE`` box's lower-left
    corner.

    Real open_pdks standard-cell libraries deliberately draw geometry
    outside their own LEF abutment box so that abutting cells' wells/
    implants merge across a row (issue #1335): gf180mcu's own
    ``gf180mcu_fd_sc_mcu9t5v0__endcap`` overhangs by 2.93 um on its left,
    every other cell in that library by ~0.43/0.45 um. This is the
    *actual*, measured overhang for whichever cells this specific merge
    used -- :func:`_merge_def_to_gds`'s own DIEAREA guard bounds it against
    a technology-scaled ceiling (the tech LEF's own row height) before
    trusting it as a tolerance, so a corrupted/implausible measurement
    (e.g. from a cell GDS view that is itself the defect under test) can
    never mask a genuine doubling/halving-scale DBU-mismatch defect.

    Returns ``0.0`` when no merged cell's name matches a declared macro
    with a known ``SIZE`` (e.g. every placed cell is a via/fill cell, or
    the library declares no ``SIZE`` at all) -- callers fall back to the
    existing fixed tolerance in that case, matching this module's
    "malformed/absent input never raises" convention elsewhere.
    """
    macros_by_name = {
        macro["name"]: macro
        for macro in cell_lef_macros
        if macro["width_um"] is not None and macro["height_um"] is not None
    }
    max_overhang_um = 0.0
    for cell in top_only.each_cell():
        macro = macros_by_name.get(cell.name)
        if macro is None or cell.is_empty():
            continue
        bbox_um = cell.bbox().to_dtype(top_only.dbu)
        overhang_um = max(
            0.0,
            -bbox_um.left,
            -bbox_um.bottom,
            bbox_um.right - macro["width_um"],
            bbox_um.top - macro["height_um"],
        )
        max_overhang_um = max(max_overhang_um, overhang_um)
    return max_overhang_um


def check_empty_and_orphan_cells(
    top_only: Any,
    hdl_toplevel: str,
    macros: list[dict[str, Any]],
    placed: frozenset[str],
    library: LibraryMergeInfo,
) -> list[str]:
    """Validate the hierarchy and return the placed LEF-only masters left empty.

    A standard-cell library GDS given as one path can draw such a master itself.
    """
    # A shared master has a physical view if any placement declares one.
    declared = {macro["cell_name"] for macro in macros}
    physical = {macro["cell_name"] for macro in macros if macro["gds"] is not None}
    lef_only = declared - physical
    allowed_empty = lef_only | (library.empty_macro_leaves - placed)
    # Another view's same-named cell does not stand in for a declared view.
    undefined: dict[str, str] = {}
    for name, path in library.undefined_masters:
        undefined[name] = f"{name} (not defined by declared macro GDS '{path}')"
    # A placed master containing only empty descendants also needs a definition.
    missing = sorted(
        undefined.get(cell.name, cell.name)
        for cell in top_only.each_cell()
        if cell.name in undefined
        or (
            cell.name not in allowed_empty
            and (cell.is_empty() or (cell.name in placed and cell.bbox().empty()))
        )
    )
    if missing:
        raise PlaceAndRouteError(
            "DEF/GDS merge produced empty (unmatched) cells: "
            + ", ".join(missing[:10])
            + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else "")
        )

    orphans = sorted(
        cell.name
        for cell in top_only.each_cell()
        if cell.name != hdl_toplevel and cell.parent_cells() == 0
    )
    if orphans:
        raise PlaceAndRouteError(
            "DEF/GDS merge produced orphan cells: " + ", ".join(orphans[:10])
        )
    return sorted(
        name for name in placed & lef_only if top_only.cell(name).bbox().empty()
    )


def check_die_area_bounds(
    def_path: str,
    top_only: Any,
    top: Any,
    tech_lef_header: dict[str, Any],
    cell_lef: str,
    read_lef_header: Callable[[str], dict[str, Any]],
) -> tuple[float, float, float, float] | None:
    """Return the DEF bounds for area repairs after checking the merged geometry."""
    die_area_um = _parse_def_die_area_um(def_path)
    if die_area_um is not None:
        die_x0, die_y0, die_x1, die_y1 = die_area_um
        bbox_um = top.bbox().to_dtype(top_only.dbu)
        # A small absolute tolerance (not a DBU-doubling-scale-sized one)
        # absorbs ordinary OFFGRID/rounding overhang at the die boundary
        # without masking the doubling/halving this check exists to catch.
        #
        # Issue #1335: that fixed 0.01 um tolerance rejected every gf180mcu
        # `request.power` run, even though it is the only gf180mcu
        # configuration that is actually DRC-clean. open_pdks standard-cell
        # libraries (gf180mcu in particular) deliberately draw geometry
        # beyond their own LEF abutment box so abutting cells' wells/
        # implants merge -- a legitimate overhang a fixed few-hundredths-of-
        # a-micron tolerance cannot tell apart from a DBU-doubling/halving
        # defect (which blows the merged extent past the die by an amount
        # on the order of the die's own size, not a single cell/row).
        # Expand the tolerance by the merged cell library's own *measured*
        # overhang (:func:`_cell_library_max_overhang_um`), but cap that
        # measurement at the tech LEF's own row (`SITE`) height: an
        # overhang beyond one row already means something else is wrong --
        # well/implant-merge geometry never spans multiple rows -- so the
        # tolerance stays physically bounded regardless of what the
        # measurement itself reports, and can never absorb a doubling/
        # halving-scale defect. Falls back to the fixed 0.01 um tolerance
        # (today's behavior, unchanged) when the tech LEF declares no
        # `SITE` to derive that ceiling from.
        tolerance_um = 0.01
        overhang_ceiling_um = max(
            (
                site["height_um"]
                for site in tech_lef_header["sites"]
                if site["height_um"] is not None
            ),
            default=None,
        )
        if overhang_ceiling_um is not None:
            cell_lef_macros = read_lef_header(cell_lef)["macros"]
            measured_overhang_um = _cell_library_max_overhang_um(
                top_only, cell_lef_macros
            )
            tolerance_um = max(
                tolerance_um, min(measured_overhang_um, overhang_ceiling_um)
            )
        if (
            bbox_um.left < die_x0 - tolerance_um
            or bbox_um.bottom < die_y0 - tolerance_um
            or bbox_um.right > die_x1 + tolerance_um
            or bbox_um.top > die_y1 + tolerance_um
        ):
            raise PlaceAndRouteError(
                "DEF/GDS merge produced a top cell bounding box "
                f"({bbox_um.left:.4f}, {bbox_um.bottom:.4f}) .. "
                f"({bbox_um.right:.4f}, {bbox_um.top:.4f}) um that extends "
                f"beyond the DEF's own DIEAREA ({die_x0:.4f}, {die_y0:.4f}) "
                f".. ({die_x1:.4f}, {die_y1:.4f}) um by more than this "
                f"merge's own {tolerance_um:.4f} um tolerance (the fixed "
                "0.01 um default, or the merged cell library's own measured "
                "abutment-box overhang when larger) -- possible DBU "
                "mismatch between the DEF-derived geometry and a merged GDS "
                "view"
            )
    return die_area_um
