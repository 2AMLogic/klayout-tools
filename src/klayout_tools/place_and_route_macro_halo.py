"""Per-side margin validation for ``request.macros[].halo`` (issue #2635) and
``request.macros[].keepout`` (issue #5313).

Both fields share one shape -- a bare number (uniform, um) or an object naming
any subset of :data:`MACRO_HALO_SIDES` -- so one validator serves both; it
lives here, error-class-injected like :mod:`.macros`, to keep
:mod:`.place_and_route_request` from growing. :func:`_macro_footprint`, the
placed rectangle those margins expand, lives here too, and so does the
placement blockage built on it: :func:`_macro_blockage_regions` is the one
list of blockage rectangles a run emits, :func:`_macro_blockage_lines` its
``create_blockage`` Tcl and :func:`_filler_blockage_lines` the Tcl that
drops them for the route stage's filler pass (issue #10894).
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_number
from .place_and_route_base import PlaceAndRouteError

MACRO_HALO_SIDES = ("left", "bottom", "right", "top")


def validate_macro_margin(
    value: Any, *, label: str, error_cls: type[Exception], field: str = "halo"
) -> dict[str, float] | None:
    """Validate one ``request.macros[].<field>`` value, returning
    ``{"left": f, "bottom": f, "right": f, "top": f}`` or ``None`` when the
    field is omitted.

    Accepts a bare number (uniform on all four sides -- the overwhelmingly
    common case, and the shape every ORFS platform config uses) or an object
    naming any subset of :data:`MACRO_HALO_SIDES`, each side defaulting to
    ``0``. An empty object is rejected rather than silently treated as
    "omitted": a caller who wrote ``"halo": {}`` meant something, and
    guessing which is worse than asking.

    Negative values are rejected -- a "negative halo" would mean letting
    standard cells *overlap* the macro, which no caller means and which
    ``create_blockage`` has no way to express anyway.
    """
    if value is None:
        return None
    sides = ", ".join(MACRO_HALO_SIDES)
    name = f"{label}.{field}"
    if isinstance(value, bool):
        raise error_cls(f"{name} must be a number or an object naming any of: {sides}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise error_cls(f"{name} must not be negative")
        return dict.fromkeys(MACRO_HALO_SIDES, float(value))
    if not isinstance(value, dict):
        raise error_cls(
            f"{name} must be a number (uniform, in um) or an object naming any of: "
            f"{sides}"
        )
    return _validate_per_side(value, name=name, error_cls=error_cls)


def _validate_per_side(
    value: dict[str, Any], *, name: str, error_cls: type[Exception]
) -> dict[str, float]:
    """The object half of :func:`validate_macro_margin`: any subset of
    :data:`MACRO_HALO_SIDES`, each unnamed side defaulting to ``0``."""
    sides = ", ".join(MACRO_HALO_SIDES)
    if not value:
        raise error_cls(f"{name} must name at least one of: {sides}")
    unknown = sorted(set(value) - set(MACRO_HALO_SIDES))
    if unknown:
        raise error_cls(
            f"{name} has unknown side(s) {', '.join(unknown)} -- "
            f"valid sides are: {sides}"
        )
    resolved: dict[str, float] = {}
    for side in MACRO_HALO_SIDES:
        side_value = value.get(side, 0)
        if not is_number(side_value):
            raise error_cls(f"{name}.{side} must be a number")
        if side_value < 0:
            raise error_cls(f"{name}.{side} must not be negative")
        resolved[side] = float(side_value)
    return resolved


def merge_macro_margins(
    halo: dict[str, float] | None, keepout: dict[str, float] | None
) -> dict[str, float] | None:
    """The ``create_blockage`` margin: per-side ``max(halo, keepout)``, or
    ``None`` when neither is declared (issue #5313). The PDN grid keeps
    ``halo`` alone."""
    if halo is None and keepout is None:
        return None
    return {
        side: max((halo or {}).get(side, 0.0), (keepout or {}).get(side, 0.0))
        for side in MACRO_HALO_SIDES
    }


#: ``request.macros[].orientation`` values that rotate the macro's own LEF
#: ``SIZE`` by 90 degrees, so its placed footprint is ``height x width``
#: rather than ``width x height`` -- what :func:`_macro_footprint` needs to
#: get a halo blockage's rectangle right for a sideways-placed macro.
_ROTATED_MACRO_ORIENTATIONS = frozenset({"R90", "R270", "MXR90", "MYR90"})


def _macro_footprint(macro: dict[str, Any]) -> tuple[float, float, float, float]:
    """The macro's placed footprint as ``(x1, y1, x2, y2)`` in microns.

    ``x_um``/``y_um`` is the placed macro's **lower-left** corner -- live-
    verified against OpenROAD 26Q3: ``place_macro -macro_name u_sram
    -location {10 10} -orientation R0`` on a ``SIZE 20.0 BY 20.0`` macro
    reports ``[INFO MPL-0035] Macro u_sram placed. Bounding box (10.000um,
    10.000um), (30.000um, 30.000um)``. The width/height come from the
    macro's own LEF ``SIZE``, swapped for the rotated orientations
    (:data:`_ROTATED_MACRO_ORIENTATIONS`).
    """
    width = macro["width_um"]
    height = macro["height_um"]
    if macro["orientation"] in _ROTATED_MACRO_ORIENTATIONS:
        width, height = height, width
    return (
        macro["x_um"],
        macro["y_um"],
        macro["x_um"] + width,
        macro["y_um"] + height,
    )


def _macro_blockage_regions(
    macros: list[dict[str, Any]],
) -> list[tuple[float, float, float, float]]:
    """The ``(x1, y1, x2, y2)`` um rectangle of every macro placement
    blockage this run emits: one per macro that declared a ``halo`` (issue
    #2635) or a ``keepout`` (issue #5313), its placed footprint
    (:func:`_macro_footprint`) expanded by :func:`merge_macro_margins`.

    The ``"floorplan"`` stage's :func:`_macro_blockage_lines`, the
    ``"route"`` stage's :func:`_filler_blockage_lines` and the audit that
    counts the tap and end-cap cells inside the blockage (issue #10925) all
    read this one list, so the blockage the first writes is the rectangle
    the other two recognise.

    Raises :class:`PlaceAndRouteError` when such a macro's LEF declared no
    ``SIZE`` -- there is no footprint to expand, and silently skipping the
    blockage would honor the margin in the response and not in the run.
    """
    regions: list[tuple[float, float, float, float]] = []
    for macro in macros:
        margin = merge_macro_margins(macro["halo"], macro.get("keepout"))
        if margin is None:
            continue
        if macro["width_um"] is None or macro["height_um"] is None:
            raise PlaceAndRouteError(
                f"request.macros[].halo/keepout for instance '{macro['instance']}' "
                f"needs the macro's footprint, but its lef ({macro['lef']}) "
                f"declares no SIZE for MACRO '{macro['cell_name']}'"
            )
        x1, y1, x2, y2 = _macro_footprint(macro)
        regions.append(
            (
                x1 - margin["left"],
                y1 - margin["bottom"],
                x2 + margin["right"],
                y2 + margin["top"],
            )
        )
    return regions


def _macro_blockage_lines(macros: list[dict[str, Any]]) -> list[str]:
    """``create_blockage`` Tcl for every macro blockage region
    (:func:`_macro_blockage_regions`) -- one hard placement blockage per
    macro that declared a ``halo`` (issue #2635) or a ``keepout``, covering
    its own footprint expanded by the margin.

    This is the *placement* half of a macro halo, and the half that means
    what a caller means by the word: standard cells (and therefore the
    detailed placer's legalization) are kept out of the ring around the
    macro, so the macro's own pins stay reachable and its edges do not end
    up abutted by logic. ``create_blockage -region {x1 y1 x2 y2}`` takes
    microns and was live-verified against OpenROAD 26Q3 on a real sky130A
    floorplan with a placed macro.

    Covering the macro's own footprint as well as the ring (rather than
    emitting four thin ring rectangles) is deliberate: a blockage only
    constrains *movable* instance placement, so overlapping the already-
    fixed macro costs nothing and one rectangle is far easier to read in
    the generated Tcl than four.

    **The blockage does not restrict** ``tapcell`` (issue #10925), for
    ``halo`` exactly as for ``keepout``. ``tapcell`` reads neither field: it
    cuts only the rows that meet the macro, at OpenROAD's own distance or by
    ``library.tapcell.row_cut_halo``, and fills every other row at its pitch
    straight through the blockage. Tap cells along those rows, and the end
    caps at the cut row ends, therefore land inside this rectangle: it is a
    keep-out for logic only, and ``power.placed.tapcells_in_blockage`` counts
    what sits in it. The row-cut halo is the control that empties the band,
    by cutting every row in it -- a row cut, not a placement-only keep-out.

    Emitted twice: in the ``"floorplan"`` stage, and again at the end of
    the ``"route"`` stage's filler pass to restore what
    :func:`_filler_blockage_lines` dropped (issue #10894).
    """
    return [
        f"create_blockage -region {{{x1} {y1} {x2} {y2}}}"
        for x1, y1, x2, y2 in _macro_blockage_regions(macros)
    ]


def _filler_blockage_lines(macros: list[dict[str, Any]]) -> list[str]:
    """Tcl that destroys this run's own macro placement blockages ahead of
    the ``"route"`` stage's ``filler_placement`` (issue #10894); ``[]``
    when :func:`_macro_blockage_lines` emits none, leaving the route Tcl
    byte-identical. The caller follows the fill with
    :func:`_macro_blockage_lines` again, so the checkpoint and the DEF keep
    the blockages.

    ``tapcell`` pays no attention to a placement blockage: it cuts every row
    that meets the macro, puts an end cap at each cut end and spaces its tap
    cells by its pitch from the gap's left edge, so a row piece beside a
    macro can end up with a tap cell and an end cap inside the blockage with
    one site between them. ``filler_placement`` does honor the blockage and
    leaves that site -- and every other site under the blockage -- empty,
    and two gf180mcu cells one site (0.56 um) apart leave 0.16 um between
    their implants, which the stock deck reports as ``nplus.space.1``/
    ``pplus.space.1`` while this verb answers ``status: "ok"``. The
    blockage is there to keep *logic* off the macro, not physical-only
    cells, and by the filler pass nothing movable is placed any more, so it
    is dropped for exactly that call.

    Only a blockage this flow could have written is touched: one whose
    database-unit rectangle is a :func:`_macro_blockage_regions` entry (the
    microns-to-dbu conversion is the block's own ``micronsToDbu``, the same
    rounding ``create_blockage`` applies) *and* that is hard, instance-less
    and without a density cap, i.e. exactly what ``create_blockage
    -region`` creates -- so restoring it with the same call is exact. A
    caller's own blockage (a DEF floorplan's) keeps its attributes and its
    effect on the fill. Live-verified against OpenROAD
    26Q3-1510-g6cb3f2b704: with the blockage gone ``filler_placement``
    fills every site of the piece, including the one between the tap cell
    and the end cap, and places nothing else.
    """
    regions = _macro_blockage_regions(macros)
    if not regions:
        return []
    rects = " ".join(f"{{{x1} {y1} {x2} {y2}}}" for x1, y1, x2, y2 in regions)
    return [
        "set klt_block [ord::get_db_block]",
        "set klt_dropped {}",
        f"foreach klt_rect {{{rects}}} {{",
        "  set klt_dbu {}",
        "  foreach klt_v $klt_rect { lappend klt_dbu "
        "[$klt_block micronsToDbu $klt_v] }",
        "  lappend klt_dropped $klt_dbu",
        "}",
        "foreach klt_blk [$klt_block getBlockages] {",
        "  set klt_bb [odb::dbBlockage_getBBox $klt_blk]",
        "  set klt_rect [list [$klt_bb xMin] [$klt_bb yMin] "
        "[$klt_bb xMax] [$klt_bb yMax]]",
        "  if {[lsearch -exact $klt_dropped $klt_rect] < 0} continue",
        "  if {[odb::dbBlockage_isSoft $klt_blk]} continue",
        "  if {[odb::dbBlockage_getMaxDensity $klt_blk] != 0} continue",
        '  if {[odb::dbBlockage_getInstance $klt_blk] ne "NULL"} continue',
        "  odb::dbBlockage_destroy $klt_blk",
        "}",
    ]
