"""Physical-only cells whose well lands inside a hard macro (issue #10203).

``tapcell`` cuts each standard-cell row around a hard macro and puts an end
cap at every cut end; the row-cut halo (see
:mod:`klayout_tools.place_and_route_row_cut_halo`) decides how far from the
macro that end sits. A halo too small for the end cap's own well overhang
puts N-well inside the macro outline, and nothing in the run says so:
``route_drc_violation_count`` is TritonRoute's signal-routing report, so a
run reads ``status: "ok"`` with a count of ``0`` while ``klt drc --deck
gf180mcu`` rejects the merged GDS.

:func:`merged_gds_well_overlap` closes that gap on the merged GDS the
response points at (read back after the DEF->GDS merge, the way
``audit_pin_connectivity`` reads it), where every physical-only instance
sits at its final transform (so a mirrored or rotated placement is measured
as placed): for each ``request.macros[]`` footprint -- the validated
``place_macro`` location and LEF ``SIZE``, independent of whether the macro
declared a ``gds`` -- :func:`physical_only_well_overlap` intersects the
transformed N-well of every tap, end-cap and filler instance with that
footprint and records each positive-area overlap. It is advisory -- the GDS
is not touched and ``status``/``route_drc_violation_count`` keep their
meanings -- and it is a geometric fact, not a deck verdict: two wells that
merge are legal, which is why :func:`well_overlap_warnings` sends the
caller to ``klt drc`` for the verdict. A check that could not run (another
PDK family, no macro footprint, no merged well geometry) is ``"skipped"``
with a reason, never ``"clear"``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ._c_stdout import native_stdout_to_stderr
from .pdk_families import pdk_variant_family
from .place_and_route_cell_libraries import _ROW_RAIL_STRAP
from .place_and_route_macro_halo import _macro_footprint
from .place_and_route_post_route import post_route_step
from .place_and_route_script import (
    _filler_masters,
    _power_physical_only_masters,
)

#: The one PDK family whose merged well layer this check reads.
_GF180MCU_FAMILY = "gf180mcu"

#: gf180mcu ``Nwell`` (``klt drc --deck gf180mcu``'s ``nwell.*`` layer).
NWELL_LAYER = (21, 0)

#: ``overlaps[]`` entries reported in full; ``count`` always carries the total.
MAX_REPORTED_OVERLAPS = 32

_WARNING = "physical-only well overlap (issue #10203): "


def inserted_physical_only_masters(
    cell_library: str, library: dict[str, Any] | None, power: dict[str, Any] | None
) -> list[str]:
    """The physical-only masters the run inserted, for the merged-GDS well
    check: ``request.power``'s tap, end-cap and filler set, or the row-rail
    fallback's fillers -- the same two sets the ``"route"`` stage hands
    ``write_verilog -remove_cells`` -- or nothing for a run that inserted
    no physical-only cell (no ``request.power`` on a library the fallback
    does not cover)."""
    if power is not None:
        return _power_physical_only_masters(cell_library, library)
    if cell_library not in _ROW_RAIL_STRAP:
        return []
    return list(_filler_masters(cell_library, library))


def _report(status: str, reason: str | None = None) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "layer": list(NWELL_LAYER),
        "count": 0,
        "overlaps": [],
    }


def _skipped(layout: Any, footprints: list[Any], masters: list[str]) -> str | None:
    """Why nothing can be measured from these inputs, or ``None``."""
    if not footprints:
        return "no request.macros[] entry with a LEF SIZE"
    if not masters:
        return "the run inserted no physical-only cells"
    if layout.find_layer(*NWELL_LAYER) is None:
        return f"the merged GDS has no Nwell {NWELL_LAYER[0]}/{NWELL_LAYER[1]} layer"
    return None


def _footprints(
    kdb: Any, layout: Any, macros: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Each macro's placed footprint as a box in ``layout``'s database units,
    named by its instance. A macro whose LEF declares no ``SIZE`` has no
    footprint to measure against and is left out."""
    footprints = []
    for macro in macros:
        if macro.get("width_um") is None or macro.get("height_um") is None:
            continue
        x1, y1, x2, y2 = (round(v / layout.dbu) for v in _macro_footprint(macro))
        footprints.append(
            {
                "macro": macro["instance"],
                "cell": macro["cell_name"],
                "box": kdb.Box(x1, y1, x2, y2),
            }
        )
    return footprints


def _um_box(layout: Any, box: Any) -> list[float]:
    """``box`` as ``[x1, y1, x2, y2]`` in um."""
    corners = (box.left, box.bottom, box.right, box.top)
    return [round(v * layout.dbu, 4) for v in corners]


def _well_regions(kdb: Any, layout: Any, masters: list[str]) -> dict[str, Any]:
    """Merged N-well of each master that draws any, in its own cell's frame.
    A master with no cell or no shape on the layer is left out -- that is
    missing GDS evidence, not an empty well."""
    layer_index = layout.find_layer(*NWELL_LAYER)
    regions: dict[str, Any] = {}
    for master in masters:
        cell = layout.cell(master)
        if cell is None:
            continue
        region = kdb.Region(cell.begin_shapes_rec(layer_index)).merged()
        if not region.is_empty():
            regions[master] = region
    return regions


def _instance_overlaps(
    kdb: Any,
    layout: Any,
    inst: Any,
    wells: dict[str, Any],
    footprints: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The macro footprints ``inst``'s transformed well has positive area
    inside. The well is transformed once, and only for an instance whose
    own bounding box (which already spans the well overhang) meets a
    macro."""
    moved = None
    overlaps = []
    for footprint in footprints:
        box = footprint["box"]
        if not inst.bbox().overlaps(box):
            continue
        if moved is None:
            moved = wells[inst.cell.name].transformed(inst.cplx_trans)
        hit = moved & kdb.Region(box)
        if hit.is_empty():
            continue
        overlaps.append(
            {
                "macro": footprint["macro"],
                "cell": footprint["cell"],
                "master": inst.cell.name,
                "overlap_um2": round(hit.area() * layout.dbu**2, 4),
                "bbox_um": _um_box(layout, hit.bbox()),
            }
        )
    return overlaps


def _all_overlaps(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    wells: dict[str, Any],
    footprints: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Every positive-area well/footprint intersection of ``top_cell``'s
    physical-only instances, in instance order."""
    return [
        overlap
        for inst in top_cell.each_inst()
        if inst.cell.name in wells
        for overlap in _instance_overlaps(kdb, layout, inst, wells, footprints)
    ]


def physical_only_well_overlap(
    kdb: Any,
    *,
    layout: Any,
    top_cell: Any,
    variant: str,
    macros: list[dict[str, Any]],
    physical_only_masters: Iterable[str],
) -> dict[str, Any]:
    """N-well of the run's physical-only instances inside the hard-macro
    footprints of ``macros``, on the merged ``layout``'s ``top_cell``.

    Returns ``{"status", "reason", "layer", "count", "overlaps"}``.
    ``status`` is ``"overlap"`` when any instance's transformed N-well
    intersects a macro footprint with positive area, ``"clear"`` when the
    check ran and found none, or ``"skipped"`` with a ``reason`` naming
    what was missing: another PDK family, no macro with a LEF ``SIZE``, no
    physical-only master to look for, no Nwell layer in the merged layout,
    or a physical-only master that draws no well. ``overlaps[]`` carries up
    to :data:`MAX_REPORTED_OVERLAPS` entries of ``{"macro", "cell",
    "master", "overlap_um2", "bbox_um"}`` (``count`` is the total); a GDS
    carries no instance names, so an overlap is located by its ``bbox_um``.
    """
    if pdk_variant_family(variant) != _GF180MCU_FAMILY:
        return _report("skipped", f"PDK family of '{variant}' is not gf180mcu")
    masters = list(dict.fromkeys(physical_only_masters))
    footprints = _footprints(kdb, layout, macros)
    reason = _skipped(layout, footprints, masters)
    if reason is not None:
        return _report("skipped", reason)
    wells = _well_regions(kdb, layout, masters)
    if not wells:
        return _report("skipped", "no physical-only master draws Nwell")
    overlaps = _all_overlaps(kdb, layout, top_cell, wells, footprints)
    return {
        **_report("overlap" if overlaps else "clear"),
        "count": len(overlaps),
        "overlaps": overlaps[:MAX_REPORTED_OVERLAPS],
    }


def _unmeasurable(
    variant: str, macros: list[dict[str, Any]], masters: list[str]
) -> str | None:
    """The inputs that rule the check out before any GDS is read."""
    if pdk_variant_family(variant) != _GF180MCU_FAMILY:
        return f"PDK family of '{variant}' is not gf180mcu"
    if not any(m.get("width_um") is not None for m in macros):
        return "no request.macros[] entry with a LEF SIZE"
    if not masters:
        return "the run inserted no physical-only cells"
    return None


@post_route_step("well_overlap_check")  # a pass of the post-route log (#11743)
def merged_gds_well_overlap(
    gds_path: str,
    top: str,
    pdk_info: dict[str, Any],
    macros: list[dict[str, Any]],
    cell_library: str,
    library: dict[str, Any] | None,
    power: dict[str, Any] | None,
) -> dict[str, Any]:
    """:func:`physical_only_well_overlap` on the merged GDS at ``gds_path``
    (top cell ``top``), looking for the physical-only masters the run
    inserted (:func:`inserted_physical_only_masters`). Nothing is read
    unless a macro and such a master exist; a GDS that cannot be read, or
    that lacks ``top``, is ``"skipped"`` with a reason -- an advisory check
    never fails the route."""
    import klayout.db as kdb

    masters = inserted_physical_only_masters(cell_library, library, power)
    reason = _unmeasurable(pdk_info["variant"], macros, masters)
    if reason is not None:
        return _report("skipped", reason)
    layout = kdb.Layout()
    try:
        with native_stdout_to_stderr():
            layout.read(gds_path)
    except Exception as exc:  # advisory: an unreadable stream is a named skip
        return _report("skipped", f"could not read the merged GDS: {exc}")
    top_cell = layout.cell(top)
    if top_cell is None:
        return _report("skipped", f"the merged GDS has no top cell '{top}'")
    return physical_only_well_overlap(
        kdb,
        layout=layout,
        top_cell=top_cell,
        variant=pdk_info["variant"],
        macros=macros,
        physical_only_masters=masters,
    )


def well_overlap_warnings(block: dict[str, Any] | None) -> list[str]:
    """One ``warnings[]`` entry per macro and master that
    :func:`physical_only_well_overlap` found overlapping: the count, the
    first overlap's extent, and what to do about it. ``[]`` for a
    ``"clear"`` or ``"skipped"`` block and for ``None`` (no merged GDS:
    every stage before ``"route"``)."""
    if not block or block["status"] != "overlap":
        return []
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for overlap in block["overlaps"]:
        groups.setdefault((overlap["macro"], overlap["master"]), []).append(overlap)
    # Beyond the reported cap a group's count is a lower bound.
    prefix = "at least " if block["count"] > len(block["overlaps"]) else ""
    warnings = []
    for (macro, master), rows in groups.items():
        first = rows[0]
        x1, y1, x2, y2 = first["bbox_um"]
        cells = (
            f"{prefix}{master} instance"
            if len(rows) == 1
            else f"{prefix}{len(rows)} {master} instances"
        )
        verb = "draws" if len(rows) == 1 else "draw"
        warnings.append(
            f"{_WARNING}{cells} beside macro '{macro}' ({first['cell']}) {verb} "
            f"N-well {NWELL_LAYER[0]}/{NWELL_LAYER[1]} inside the macro outline "
            f"(one over x {x1}..{x2}, y {y1}..{y2} um), "
            "which klt drc --deck gf180mcu reports as nwell.space.1 or "
            "nwell.enclosing.comp.1 where the macro has wells or diffusion "
            "there; route_drc_violation_count covers signal routing only -- "
            "raise library.tapcell.row_cut_halo (power.row_cut_halo_um names "
            "what this run applied) and run klt drc --deck gf180mcu on "
            "gds_path for the verdict"
        )
    return warnings
