"""Per-side margin validation for ``request.macros[].halo`` (issue #2635) and
``request.macros[].keepout`` (issue #5313).

Both fields share one shape -- a bare number (uniform, um) or an object naming
any subset of :data:`MACRO_HALO_SIDES` -- so one validator serves both; it
lives here, error-class-injected like :mod:`.macros`, to keep
:mod:`.place_and_route_request` from growing. :func:`_macro_footprint`, the
placed rectangle those margins expand, and :func:`macro_blockage_regions`,
the ``create_blockage`` rectangle they produce, live here too.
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


def macro_blockage_regions(
    macros: list[dict[str, Any]],
) -> list[tuple[float, float, float, float]]:
    """The ``create_blockage`` rectangle of every macro that declares a
    ``halo`` or a ``keepout``, as ``(x1, y1, x2, y2)`` in microns: the
    placed footprint grown by :func:`merge_macro_margins`, per side
    ``max(halo, keepout)``. A macro that declares neither yields nothing.

    One function draws these numbers into the floorplan Tcl
    (:func:`klayout_tools.place_and_route_script._macro_blockage_lines`) and
    hands them to the audit that counts the tap and end-cap cells inside the
    blockage (issue #10925), so neither can drift from the other.

    Raises :class:`PlaceAndRouteError` when a macro with a margin has no LEF
    ``SIZE`` -- there is no footprint to grow, and silently skipping it would
    honor the margin in the response and not in the run.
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
