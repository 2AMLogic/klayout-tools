"""Single-body serpentine (folded) poly resistor for ``res_array`` (issue #8605).

``params.runs`` > 1 draws **one** continuous poly body of ``runs`` parallel
runs joined by poly bridges, with a contacted head at each end of the body --
the same device the schematic declares, in a compact footprint. It is the
single-device alternative to ``series: true`` + ``rows`` (issue #5555), which
chains k unit resistors (k head pairs, k extracted devices) and needs ``klt
lvs`` ``combine_devices``.

Geometry (unit-local um, origin at the first run's lower-left head corner)::

    +-----------------------+          run n-1  \\ even ``runs``: both heads
    | head B                |                    /   sit on the near (x = 0) side
    |   +-------------------+          bridge between runs, alternating
    +---+                                        far / near end
    +---+-------------------+          ...
    | head A                |          run 0
    +-----------------------+

How ``klt extract`` measures the body (verified, issue #8605): KLayout's
resistor extractor takes area ``A`` and perimeter ``P`` of the recognised
``poly.res`` region and reports ``L = (P + sqrt(P^2 - 16 A)) / 4``. For a
constant-width rectilinear strip ``A = L w`` and ``P = 2 L + 2 w``, so ``L``
comes out exact whatever the number of bends: the extracted length is
``sum(run lengths) + sum(gaps between runs)`` (a bridge adds only the gap it
spans, as it sits inside the runs' own x range). The generator therefore sizes
the runs and gaps in integer manufacturing-grid steps so that sum equals the
requested ``length_um`` exactly.

It also hosts the ``res_array`` fold helpers that sit beside it:
``_res_array_series_note`` (the ``series: true`` advisory, moved here verbatim
from ``gen_describe`` for the file-size ratchet) and the ``layer_params``
wrapper that validates a ``runs`` request before the PCell is built.

This module imports nothing from ``gen`` or ``gen_describe`` at import time
(those helpers are imported at call time, as ``gen_describe`` itself does).
"""

from __future__ import annotations

import math
from typing import Any

from .decks.plain_rules import largest_plain_rule_um
from .gen_base import MIN_SAME_LAYER_SPACING_UM, GenError
from .gen_layer_params import (
    _DEFAULT_RES_FLAVOR,
    PDK_ROLE_LAYERS,
    _resistor_layer_params,
    mfg_grid_um,
    pdk_family,
)
from .gen_res_head import _res_end_contact_um, _res_head_note, _res_unit_head_len_um
from .gen_snap import _grid_snapped

#: PDK families whose ``runs > 1`` serpentine is characterised end to end
#: (curated DRC clean, one extracted device of the requested L, LVS match).
#: Any other family is refused rather than silently drawn straight.
_PDK_RES_SERPENTINE_FAMILIES = frozenset({"sky130"})

#: The shortest run, in body widths. A run shorter than this is barely longer
#: than the bridge that joins it (a bridge is one body width wide), so the
#: slot between two runs would be shallower than it is wide and the body stops
#: being a strip.
_MIN_RUN_WIDTHS = 2.0


def _res_runs_defaults(raw_params: dict[str, Any], resolved: dict[str, Any]) -> None:
    """Default ``num``/``dummy`` to the one body a serpentine is.

    ``num`` (4) and ``dummy`` (1) default to an array. A request that sets
    ``runs`` > 1 and says nothing about them means one serpentine with no
    dummies; an *explicit* conflicting value is left for
    :func:`_res_serpentine_validate` to reject."""
    if resolved.get("runs", 1) <= 1:
        return
    if "num" not in raw_params:
        resolved["num"] = 1
    if "dummy" not in raw_params:
        resolved["dummy"] = 0


def _res_serpentine_validate(params: dict[str, Any]) -> None:
    """Request-shape checks for ``params.runs`` (PDK-agnostic, like the rest
    of ``_res_array_validate``)."""
    runs = params.get("runs", 1)
    if runs < 1:
        raise GenError("generator 'res_array': params.runs must be >= 1")
    if runs == 1:
        return
    if runs % 2:
        raise GenError(
            f"generator 'res_array': params.runs={runs} is odd -- an odd run "
            "count leaves the two heads on opposite sides, so it is refused "
            "instead of silently relocating a head; use an even params.runs"
        )
    conflicts = [
        (name, params.get(name), want)
        for name, want in (
            ("num", 1),
            ("dummy", 0),
            ("rows", 1),
            ("series", False),
            ("metal_level", 0),
        )
        if params.get(name, want) != want
    ]
    if conflicts:
        detail = ", ".join(f"params.{n}={v!r} (must be {w!r})" for n, v, w in conflicts)
        raise GenError(
            f"generator 'res_array': params.runs={runs} draws one serpentine "
            f"body and cannot be combined with {detail}"
        )


def _res_serpentine_check_family(family: str, params: dict[str, Any]) -> None:
    """Refuse ``runs`` > 1 on a PDK family it is not characterised on."""
    if params.get("runs", 1) <= 1 or family in _PDK_RES_SERPENTINE_FAMILIES:
        return
    raise GenError(
        f"generator 'res_array': params.runs={params['runs']} (a serpentine "
        "body) is only supported on "
        f"{', '.join(sorted(_PDK_RES_SERPENTINE_FAMILIES))}, not on PDK "
        f"family '{family}'"
    )


def _res_array_layer_params(
    pdk_info: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    """``res_array``'s ``layer_params``: :func:`_resistor_layer_params` plus
    the ``runs`` > 1 pre-flight (issue #8605).

    An unsupported PDK family or a too-short run is refused here -- before
    the PCell is built, so it is a plain :class:`GenError` rather than one
    raised inside KLayout's ``produce`` (which also prints a trace to stderr).
    The step the PCell counts run/gap lengths in is passed as the hidden
    ``res_run_grid_um`` (poly manufacturing grid under ``snap``, else the
    database unit) and the deck's poly spacing minimum -- the floor of a
    headless body-to-body gap -- as the hidden ``res_poly_min_space_um``
    (issue #8651); the straight path leaves both at the PCell's ``0.0``."""
    family = pdk_family(pdk_info["variant"])
    _res_serpentine_check_family(family, params)
    resolved = _resistor_layer_params(pdk_info, params)
    if params.get("runs", 1) <= 1:
        return resolved
    from .pdk_output_dbu import resolve_output_dbu

    grid_um = _res_serpentine_grid_um(
        mfg_grid_um(family, PDK_ROLE_LAYERS[family].get("poly")),
        params.get("snap", True),
        resolve_output_dbu(pdk_info) or 0.001,
    )
    poly_min_space_um = _res_serpentine_poly_min_space_um(family)
    _res_serpentine_layout(
        params["length_um"],
        params["width_um"],
        params["spacing_um"],
        params["runs"],
        (resolved["end_contact_w_um"], resolved["end_contact_h_um"]),
        resolved["res_head_len_um"],
        grid_um,
        poly_min_space_um,
    )
    resolved["res_run_grid_um"] = grid_um
    resolved["res_poly_min_space_um"] = poly_min_space_um
    return resolved


def _res_serpentine_poly_min_space_um(family: str) -> float:
    """The curated deck's largest plain same-layer spacing minimum on the
    body poly layer (sky130 ``poly.space.1``, 0.21um) -- what two headless
    runs of a serpentine must keep between them (issue #8651) -- or ``0.0``
    when the family's deck declares none."""
    found = largest_plain_rule_um(family, PDK_ROLE_LAYERS[family].get("poly"), "space")
    return round(found[0], 9) if found else 0.0


def _res_serpentine_grid_um(mfg_grid: float, snap: bool, dbu: float) -> float:
    """The step run and gap lengths are counted in: the poly manufacturing
    grid when ``snap`` (the requested length is already on it), else the
    database unit -- so the drawn body length is exact on the grid the
    request itself lives on."""
    return mfg_grid if snap and mfg_grid > 0.0 else dbu


def _res_serpentine_gap_floors_um(
    spacing_um: float,
    width_um: float,
    runs: int,
    pad_height_um: float,
    poly_min_space_um: float,
) -> list[float]:
    """Floor (um, before grid rounding) of each of the ``runs - 1`` run-to-run
    gaps, from the shapes that face each other across it (issue #8651).

    A contacted head's end pad stands ``overhang = (pad_height - width) / 2``
    past the body on both sides. ``runs == 2`` puts one such pad on each side
    of the only gap, so that gap clears ``2 * overhang`` plus
    :data:`MIN_SAME_LAYER_SPACING_UM` -- the floor every gap used to get. In a
    longer fold the two contacted heads (runs ``0`` and ``runs - 1``) each
    face a headless body run across the first and the last gap, and the pad
    (``x in [0, head]``) and that run (``x in [head, far]``) only meet at a
    corner: those two gaps clear ``overhang`` plus the margin, and every
    interior gap (headless run to headless run) only the deck's minimum poly
    spacing. A wider ``spacing_um`` raises any of them."""
    overhang_um = (pad_height_um - width_um) / 2.0
    head_side_um = max(spacing_um, overhang_um + MIN_SAME_LAYER_SPACING_UM)
    if runs == 2:
        return [max(spacing_um, 2.0 * overhang_um + MIN_SAME_LAYER_SPACING_UM)]
    body_um = max(spacing_um, poly_min_space_um)
    return [head_side_um] + [body_um] * (runs - 3) + [head_side_um]


def _res_serpentine_layout(
    length_um: float,
    width_um: float,
    spacing_um: float,
    runs: int,
    end_contact_um: tuple[float, float],
    head_len_um: float,
    grid_um: float,
    poly_min_space_um: float = 0.0,
) -> dict[str, Any]:
    """The serpentine body for ``runs`` (even, >= 2) runs and a total body
    length of ``length_um``, shaped like :func:`gen._res_array_layout`'s
    result (one ``cells`` entry, no dummies or jumpers) so ``_ResArrayPCell``
    draws it through its ordinary box/mask loop.

    The body length is ``sum(runs) + sum(gaps)``. Counting in ``grid_um``
    steps, every run gets the same length and the gaps absorb the remainder
    (fewer than ``runs`` steps, one extra step on that many of the
    ``runs - 1`` gaps), so the sum is exactly ``length_um`` on the grid. Each
    gap is its own :func:`_res_serpentine_gap_floors_um` floor (``spacing_um``
    widened only where a contacted head demands it) rounded up to the grid;
    ``poly_min_space_um`` is the deck's minimum poly spacing."""
    from .gen import _res_unit_layout

    ew, eh = end_contact_um
    probe = _res_unit_layout(length_um, width_um, 0.0, 0.0, ew, eh, 0.0, head_len_um)
    floors_um = [
        round(floor_um, 9)
        for floor_um in _res_serpentine_gap_floors_um(
            spacing_um, width_um, runs, probe["pad_height_um"], poly_min_space_um
        )
    ]
    gap_steps = [math.ceil(floor_um / grid_um - 1e-9) for floor_um in floors_um]
    gap_steps_total = sum(gap_steps)
    total_steps = math.floor(length_um / grid_um + 0.5 + 1e-9)
    run_steps = (total_steps - gap_steps_total) // runs
    run_um = round(run_steps * grid_um, 9)
    if run_steps < 1 or run_um < _MIN_RUN_WIDTHS * width_um - 1e-9:
        raise GenError(
            f"generator 'res_array': params.runs={runs} is too many for "
            f"params.length_um={length_um:g} at params.width_um={width_um:g}: "
            f"each run would be {max(run_um, 0.0):g}um long, below the "
            f"{_MIN_RUN_WIDTHS:g} x width = {_MIN_RUN_WIDTHS * width_um:g}um "
            f"bend minimum once the {runs - 1} run gap(s) totalling >= "
            f"{round(gap_steps_total * grid_um, 9):g}um are taken out -- lower "
            "params.runs or lengthen the resistor"
        )
    extra = total_steps - runs * run_steps - gap_steps_total
    gaps_um = [
        round((steps + (1 if k < extra else 0)) * grid_um, 9)
        for k, steps in enumerate(gap_steps)
    ]

    unit = _res_unit_layout(run_um, width_um, 0.0, 0.0, ew, eh, 0.0, head_len_um)
    boxes = unit["boxes_um"]
    head_um = boxes["marker"][0][0]  # contacted head length along the body axis
    far_um = head_um + run_um
    pad_y0, pad_y1 = unit["pad_y0_um"], unit["pad_y0_um"] + unit["pad_height_um"]
    run_y0 = [0.0]
    for gap in gaps_um:
        run_y0.append(run_y0[-1] + width_um + gap)
    head_runs = (0, runs - 1)

    poly, marker, contact, metal = [], [], [], []
    for i, y0 in enumerate(run_y0):
        poly.append((0.0 if i in head_runs else head_um, y0, far_um, y0 + width_um))
        marker.append((head_um, y0, far_um, y0 + width_um))
    for i in range(runs - 1):
        bx0 = far_um - width_um if i % 2 == 0 else head_um
        bridge = (bx0, run_y0[i] + width_um, bx0 + width_um, run_y0[i + 1])
        poly.append(bridge)
        marker.append(bridge)
    for i in head_runs:
        y0 = run_y0[i]
        if unit["pad_height_um"] > width_um:
            poly.append((0.0, y0 + pad_y0, head_um, y0 + pad_y1))
        contact.append(_shift_y(boxes["contact"][0], y0))
        metal.append(_shift_y(boxes["metal"][0], y0))

    return {
        "unit": {
            "total_len_um": far_um,
            "height_um": width_um,
            "pad_height_um": unit["pad_height_um"],
            "pad_y0_um": pad_y0,
            "boxes_um": {
                "poly": poly,
                "contact": contact,
                "metal": metal,
                "marker": marker,
            },
            "a_xy": (head_um / 2.0, run_y0[0] + width_um / 2.0),
            "b_xy": (head_um / 2.0, run_y0[-1] + width_um / 2.0),
        },
        "cells": [{"idx": 0, "x0_um": 0.0, "y0_um": 0.0, "direction": 1}],
        "dummy_cells": [],
        "jumpers": [],
        # The smallest gap floor: what `drc_hints.min_spacing_um` reports.
        "spacing_um": min(floors_um),
        # One body: a precision mask encloses all of it (heads included).
        "mask_bbox_um": (0.0, run_y0[0] + pad_y0, far_um, run_y0[-1] + pad_y1),
        "serpentine": {
            "runs": runs,
            "run_length_um": run_um,
            "gaps_um": gaps_um,
            "gap_floors_um": floors_um,
            "head_length_um": head_um,
            "body_length_um": round(runs * run_um + sum(gaps_um), 9),
            "requested_length_um": length_um,
            "bbox_um": {
                "x0": 0.0,
                "y0": run_y0[0] + pad_y0,
                "x1": far_um,
                "y1": run_y0[-1] + pad_y1,
            },
        },
    }


def _shift_y(
    box: tuple[float, float, float, float], dy: float
) -> tuple[float, float, float, float]:
    return (box[0], box[1] + dy, box[2], box[3] + dy)


def _res_serpentine_ports(
    info: dict[str, Any], metal_layer: dict[str, Any]
) -> list[dict[str, Any]]:
    """The two head pads, ``R0_A`` (first run) and ``R0_B`` (last run), both
    facing the same (west) side."""
    unit = info["unit"]
    return [
        {
            "name": f"R0_{suffix}",
            "net": None,
            "layer": metal_layer,
            "x_um": xy[0],
            "y_um": xy[1],
            "width_um": unit["pad_height_um"],
            "direction_deg": 180,
        }
        for suffix, xy in (("A", unit["a_xy"]), ("B", unit["b_xy"]))
    ]


def _res_serpentine_note(info: dict[str, Any], params: dict[str, Any]) -> str:
    """The ``drc_hints.notes`` disclosure of what was drawn and why."""
    s = info["serpentine"]
    notes = (
        f"runs={s['runs']}: one continuous serpentine body of "
        f"{s['body_length_um']:g}um (= {s['runs']} runs of "
        f"{s['run_length_um']:g}um + {len(s['gaps_um'])} gaps of "
        f"{min(s['gaps_um']):g}-{max(s['gaps_um']):g}um), width "
        f"{params['width_um']:g}um, contacted heads R0_A/R0_B on the same "
        "side; params.length_um is the total body length, as the straight "
        "path's is"
    )
    return notes + _res_serpentine_widening_note(s, params["spacing_um"])


def _res_serpentine_widening_note(s: dict[str, Any], requested_um: float) -> str:
    """The ``spacing_um`` widening disclosure: which gaps a floor raised above
    the request, and why -- ``""`` when every gap got what was asked."""
    floors = s["gap_floors_um"]
    raised = [floor_um > requested_um + 1e-9 for floor_um in floors]
    if not any(raised):
        return ""
    if s["runs"] == 2:
        return (
            f"; spacing_um widened from {requested_um:g}um to "
            f"{floors[0]:g}um to keep the contacted heads "
            f"{MIN_SAME_LAYER_SPACING_UM:g}um apart"
        )
    parts = []
    if raised[0]:
        parts.append(
            f"to {floors[0]:g}um at the 2 head-adjacent gaps (keeping the "
            f"contacted head pads {MIN_SAME_LAYER_SPACING_UM:g}um from the "
            "next run)"
        )
    if any(raised[1:-1]):
        parts.append(
            f"to {floors[1]:g}um at the {len(floors) - 2} interior gap(s) (the "
            "curated deck's minimum poly spacing)"
        )
    return f"; spacing_um widened from {requested_um:g}um " + " and ".join(parts)


def _res_serpentine_describe(
    params: dict[str, Any], dbu: float, pdk_info: dict[str, Any]
) -> dict[str, Any]:
    """``res_array`` describe for ``params.runs`` > 1 (issue #8605): one
    serpentine body, ports ``R0_A``/``R0_B`` on the same side, and the
    achieved body length / run / gap record in ``drc_hints.serpentine``."""
    from .gen_describe import (
        _fmt_um,
        _mfg_grid_warnings,
        _res_short_length_warnings,
    )

    family = pdk_family(pdk_info["variant"])
    flavor = params.get("flavor", _DEFAULT_RES_FLAVOR)
    end_contact = _res_end_contact_um(family, flavor)
    # Issue #9805: the head length `_resistor_layer_params` builds from (the PDK
    # table and the SalBlock-to-contact clearance, #5704/#9799), not the table alone.
    head_len_um = _res_unit_head_len_um(family, flavor)
    roles = PDK_ROLE_LAYERS[family]
    grid_um = _res_serpentine_grid_um(
        mfg_grid_um(family, roles.get("poly")), params.get("snap", True), dbu
    )
    info = _res_serpentine_layout(
        params["length_um"],
        params["width_um"],
        params["spacing_um"],
        params["runs"],
        end_contact,
        head_len_um,
        grid_um,
        _res_serpentine_poly_min_space_um(family),
    )
    metal_pair = roles["metal"]
    if metal_pair is None:
        raise GenError(f"PDK family '{family}' has no local-metal role for ports")
    metal_layer = {"layer": metal_pair[0], "datatype": metal_pair[1], "name": None}
    notes = [_res_serpentine_note(info, params)]
    if end_contact[0] > 0.0:
        notes.append(
            f"flavor '{flavor}' on PDK family '{family}' draws rectangular "
            f"{end_contact[0]}um x {end_contact[1]}um end contacts (licon.1b/c "
            "precision-resistor exception) on "
            f"{info['unit']['pad_height_um']}um-tall poly/local-metal end pads"
            + _res_head_note(head_len_um)
        )
    drawn_um = info["serpentine"]["body_length_um"]
    warnings = _mfg_grid_warnings(
        "res_array", family, params, checks=(("length_um", "poly"),)
    ) + _res_short_length_warnings(family, params)
    if abs(drawn_um - params["length_um"]) > 1e-9:
        warnings.append(
            f"generator 'res_array': params.runs={params['runs']} drew a body "
            f"length of {_fmt_um(drawn_um)} for params.length_um="
            f"{_fmt_um(params['length_um'])} (counted in {_fmt_um(grid_um)} "
            "steps) -- the extracted L will be the drawn value"
        )
    floors_um = info["serpentine"]["gap_floors_um"]
    snapped = _grid_snapped(dbu, params["length_um"], params["width_um"], *floors_um)
    return {
        "device_count": 1,
        "ports": _res_serpentine_ports(info, metal_layer),
        "drc_hints": {
            "min_spacing_um": info["spacing_um"],
            "foreign_clearance_um": MIN_SAME_LAYER_SPACING_UM,
            "matched_group_id": "res_array:1",
            "snapped_to_grid": snapped,
            "notes": notes,
            "serpentine": info["serpentine"],
        },
        "warnings": (
            ["one or more dimensions were rounded to the technology grid"]
            if snapped
            else []
        )
        + warnings,
    }


def _res_array_series_note(joints: list[dict[str, Any]], num: int) -> str:
    """The ``series=true`` advisory: joint count and per-joint jumper overhead."""
    in_row = [j["length_um"] for j in joints if j["kind"] == "row"]
    folds = [j["length_um"] for j in joints if j["kind"] == "fold"]
    overhead = []
    if in_row:
        overhead.append(f"{round(in_row[0], 9):.12g}um in-row (effective spacing_um)")
    if folds:
        overhead.append(
            f"{round(folds[0], 9):.12g}um at a row fold (row_pitch_um - pad_height_um)"
        )
    return (
        f"series=true: {len(joints)} joint jumper(s) (num - 1) join the "
        f"units end to end; only R0_A and R{num - 1}_B are reported as ports. "
        "Per-joint overhead (jumper length): "
        + (", ".join(overhead) if overhead else "none (num is 1)")
        + ". Compare against the schematic's single resistor with `klt lvs` "
        "options.combine_devices: true (default false: one device per unit)"
    )
