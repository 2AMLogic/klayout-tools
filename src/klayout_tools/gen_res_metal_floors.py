"""Per-level geometry floors and stack gating for ``res_array``'s ``metal_level``.

Sibling of :mod:`klayout_tools.gen_layer_params` in the oversized-module split
series (#1875, #3722, #5704), split out while landing issue #8363 so the
gf180mcu ``rm4`` rules fit the per-file size ratchet. It holds the metal-
resistor geometry-floor table and its key tuple, moved here from
``gen_layer_params`` (which re-imports them), plus what #8363 adds: the
gf180mcu level-4 floor entry, the allow-list of PDK variants a level may be
drawn on, and the variant-keyed Metal5 landing floors derived from the native
top-metal rules. It also holds the small ``res_array`` placement and note
helpers (column pitch, dummy flanks, spacing-widened reason) moved out of
``gen``/``gen_describe`` to stay under the size ratchet (#9076). This module
imports nothing from ``gen_layer_params`` or ``gen``.
"""

from __future__ import annotations

import math

from . import pdk_top_metal_floors as _top_metal_floors
from .gen_base import GenError
from .gen_snap import _mfg_grid_neighbours

#: Per-PDK-family, per-``metal_level`` geometry floors (um) for the end
#: via/landing-pad stack :func:`_res_unit_layout` draws when ``metal_level``
#: is set (issue #1639) -- the metal-resistor sibling of
#: :data:`_PDK_CAP_GEOMETRY_MIN_UM`, applied the same ``max(generic, floor)``
#: way so a level/family absent from this table draws exactly the generic
#: :data:`CONTACT_SIZE_UM`/:data:`ENCLOSURE_MARGIN_UM`/
#: :data:`MIN_SAME_LAYER_SPACING_UM` geometry :func:`_res_unit_layout` already
#: uses for the poly case.
#:
#: Keys (all optional per level, ``0.0`` when absent -- see
#: :func:`_metal_res_geometry_min_um`):
#:
#: - ``via_min_w_um`` -- minimum drawn side of the end via connecting the
#:   body down to the landing metal.
#: - ``via_enclosure_min_um`` -- minimum enclosure of that via by *both* the
#:   body and the landing metal (the stricter of sky130's two per-via
#:   enclosure rules is used for both sides, matching this deck's own
#:   documented "primary rule only" approximation elsewhere).
#: - ``via_space_min_um`` -- minimum spacing between two adjacent unit
#:   resistors' end vias *and* between their body-layer shapes (the stricter
#:   of the two binds, since the body spans the full unit -- including both
#:   end vias -- so widening ``params.spacing_um`` widens both gaps at once),
#:   floored under ``params.spacing_um`` exactly like
#:   :data:`_PDK_CAP_GEOMETRY_MIN_UM`'s own ``cap_min_spacing_um``.
#: - ``body_width_min_um`` -- minimum drawn width (``params.width_um``) this
#:   level's own body-layer width rule requires. Unlike the three keys above,
#:   this is *never* applied to drawn geometry (``width_um`` stays exactly
#:   what the request asks for, matching every other generator's "the caller
#:   owns the primary requested dimension" convention -- see `mos_array`'s
#:   `w_um`/`cap_array`'s `plate_w_um`/`plate_h_um`) -- it is surfaced as a
#:   ``drc_hints.notes`` entry instead when the request falls short, mirroring
#:   the existing ``spacing_um``-below-margin note.
#:
#: sky130 levels 1-4 need no entry at all: every DRC rule those levels' own
#: via/enclosure/spacing/width checks impose (``mcon``/``via``/``via2``/
#: ``via3`` and their enclosing ``met1``..``met4`` rules,
#: ``klayout_tools.decks.sky130``) is already looser than the generic
#: :data:`CONTACT_SIZE_UM` (0.22um) / :data:`ENCLOSURE_MARGIN_UM` (0.1um) /
#: :data:`MIN_SAME_LAYER_SPACING_UM` (0.4um) / :data:`UNIT_MIN_W_UM` (0.42um)
#: constants every other generator already relies on. Level 5 (``met5``/
#: ``via4``) is the one exception -- sky130's top redistribution metal carries
#: markedly coarser rules than every level below it:
#:
#: - ``via_min_w_um`` 0.8um -- ``via4.width.1`` (``sky130A_mr.drc`` rule
#:   ``via4.1_a``).
#: - ``via_enclosure_min_um`` 0.31um -- ``met5.enclosing.via4.1``
#:   (``sky130A_mr.drc`` rule ``m5.3``; ``met4``'s own enclosure of the same
#:   via, ``met4.enclosing.via4.1``/``via4.4``, is looser at 0.19um, so using
#:   the stricter value for both sides is conservative, never a violation).
#: - ``via_space_min_um`` 1.6um -- the *stricter* of ``via4.space.1``
#:   (``sky130A_mr.drc`` rule ``via4.2``, 0.8um, the end-via-to-end-via gap)
#:   and ``met5.space.1`` (rule ``m5.2``, 1.6um, the met5 body-to-body gap the
#:   same ``params.spacing_um`` also controls, since the body spans the
#:   entire unit including both end vias) -- 1.6um binds.
#: - ``body_width_min_um`` 1.6um -- ``met5.width.1`` (``sky130A_mr.drc`` rule
#:   ``m5.1``).
#:
#: sg13g2 (issue #1758) needs no entry for either of its two levels either,
#: the same "generic floor already wins" reason as sky130's levels 1-4:
#: every rule `klayout_tools.decks.sg13g2` declares for the Metal1/Via1/
#: Metal2/Via2/Metal3 stack those two levels draw on is looser than the
#: generic constants --
#:
#: - ``via_min_w_um``: ``via1.width.1``/``via2.width.1`` are both 0.19um,
#:   under :data:`CONTACT_SIZE_UM` (0.22um).
#: - ``via_enclosure_min_um``: ``metal1.enclosing.via1.1``/
#:   ``metal2.enclosing.via2.1`` are 0.01um/0.005um, under
#:   :data:`ENCLOSURE_MARGIN_UM` (0.1um) -- sg13g2's own via-enclosure rules
#:   check only the *lower* metal (this table's ``body`` side for a
#:   landing-up level, see :data:`_PDK_METAL_RES_LEVELS`'s own docstring), so
#:   there is no second, ``landing``-side enclosure rule to compare against
#:   at all.
#: - ``via_space_min_um``: the stricter of ``via1.space.1``/``via2.space.1``
#:   (0.22um both) and ``metal1.space.1``/``metal2.space.1`` (0.18um/0.21um)
#:   is 0.22um, under :data:`MIN_SAME_LAYER_SPACING_UM` (0.4um).
#: - ``body_width_min_um``: ``metal1.width.1``/``metal2.width.1`` are
#:   0.16um/0.20um, under :data:`UNIT_MIN_W_UM` (0.42um).
#:
#: gf180mcu (issues #1731, #8363) needs a ``via_min_w_um`` entry at all four of
#: its levels -- unlike sky130's levels 1-4 and both sg13g2 levels, its via size
#: rule is *stricter* than the generic floor:
#:
#: - ``via_min_w_um`` 0.26um at levels 1-4 -- ``via1.width.1``..
#:   ``via4.width.1`` (DRM 7.14 Vian rule ``Vn.1``, a *fixed* 0.26um cut) are
#:   all 0.26um, over :data:`CONTACT_SIZE_UM` (0.22um) -- so, unlike every other
#:   populated family/level, drawing this generic 0.22um square here would be
#:   DRC-dirty against gf180mcu's own via rule.
#: - ``via_enclosure_min_um``: needs no entry -- ``metal1.enclosing.via1.1``/
#:   ``metal2.enclosing.via1.1`` (0.0um/0.01um), ``metal2.enclosing.via2.1``/
#:   ``metal3.enclosing.via2.1`` (0.01um/0.01um),
#:   ``metal3.enclosing.via3.1``/``metal4.enclosing.via3.1`` (0.01um/0.01um)
#:   and ``metal4.enclosing.via4.1``/``metal5.enclosing.via4.1`` (0.01um/
#:   0.01um) are all under :data:`ENCLOSURE_MARGIN_UM` (0.1um).
#: - ``via_space_min_um``: needs no entry from this table -- the stricter of
#:   ``vian.space.1`` (0.26um, all four levels) and ``metalN.space.1``
#:   (0.23um for Metal1, 0.28um for Metal2..Metal4) is 0.28um, under
#:   :data:`MIN_SAME_LAYER_SPACING_UM` (0.4um). Level 4's *Metal5 landing*
#:   is the exception, and is not a per-family constant: the native runset's
#:   ``MT.2a`` (0.46um) binds there on the 5LM variants, so it is resolved per
#:   variant by :func:`_metal_res_landing_floors_um` and folded into this key.
#: - ``body_width_min_um``: needs no entry -- ``metal1.width.1``..
#:   ``metal4.width.1`` (0.23um/0.28um/0.28um/0.28um) are all under
#:   :data:`UNIT_MIN_W_UM` (0.42um).
#: - ``landing_min_um`` (not a table key; resolved per *variant* by
#:   :func:`_metal_res_landing_floors_um`, ``0.0`` unless a variant-keyed
#:   top-metal floor applies) -- minimum drawn side of the end landing pad in
#:   *both* dimensions, applied by :func:`_res_unit_layout` to the landing
#:   layer and, because the pad grows the unit's end head, to the body layer's
#:   end pad too. Only level 4 on ``gf180mcuC``/``gf180mcuD`` has one (0.75um,
#:   from the native ``MT.1``/``MT.4`` rules on Metal5, the 5LM top metal); the
#:   curated deck cannot express either rule.
_PDK_METAL_RES_LEVEL_MIN_UM: dict[str, dict[int, dict[str, float]]] = {
    "sky130": {
        5: {
            "via_min_w_um": 0.8,  # via4.width.1 (via4.1_a)
            "via_enclosure_min_um": 0.31,  # met5.enclosing.via4.1 (m5.3)
            "via_space_min_um": 1.6,  # max(via4.space.1=0.8, met5.space.1=1.6)
            "body_width_min_um": 1.6,  # met5.width.1 (m5.1)
        },
    },
    "gf180mcu": {
        1: {"via_min_w_um": 0.26},  # via1.width.1 (Vn.1)
        2: {"via_min_w_um": 0.26},  # via2.width.1 (Vn.1)
        3: {"via_min_w_um": 0.26},  # via3.width.1 (Vn.1)
        4: {"via_min_w_um": 0.26},  # via4.width.1 (Vn.1)
    },
}

#: Every geometry-floor key :data:`_PDK_METAL_RES_LEVEL_MIN_UM` may carry,
#: plus the variant-derived ``landing_min_um`` and the landing layer's
#: manufacturing grid ``landing_grid_um`` (``0.0`` = none). All but
#: ``body_width_min_um`` also name the exact hidden PCell params
#: :func:`_resistor_layer_params`
#: resolves and ``_ResArrayPCell`` declares (the ``metal_res_`` prefix
#: distinguishes them there, mirroring :data:`_CAP_GEOMETRY_MIN_KEYS`'s own
#: role) -- ``body_width_min_um`` is describe()-only (see the table's own
#: docstring above) and is never passed to the PCell.
_METAL_RES_GEOMETRY_MIN_KEYS = (
    "via_min_w_um",
    "via_enclosure_min_um",
    "via_space_min_um",
    "body_width_min_um",
    "landing_min_um",
    "landing_grid_um",
)

#: ``(family, level)`` -> the exact PDK variants allowed to draw that level
#: (issue #8363). A level absent here is drawable on every variant of its
#: family. gf180mcu level 4 is ``rm4`` -- Metal4 body, Via4, Metal5 landing --
#: which is the plain two-terminal device only on the 5LM stack (the
#: ``gf180mcuC`` 9K / ``gf180mcuD`` 11K variants, whose native runset selects
#: ``5LM``). On ``gf180mcuB`` (4LM) the *same* Metal4 strip is the top metal
#: and extracts as ``tm11k`` instead -- measured at 0.24 ohm against 0.54 ohm
#: as ``rm4`` for one six-square strip -- and ``gf180mcuA`` (3LM) has no Metal4
#: at all, so neither is a supported way to draw ``rm4``.
_PDK_METAL_RES_LEVEL_VARIANTS: dict[tuple[str, int], tuple[str, ...]] = {
    ("gf180mcu", 4): ("gf180mcuC", "gf180mcuD"),
}

#: gf180mcu variant -> the metal stack its native runset selects, for the
#: refusal message only (the allow-list above is what gates drawing).
_GF180MCU_VARIANT_STACK: dict[str, str] = {
    "gf180mcuA": "3LM",
    "gf180mcuB": "4LM",
    "gf180mcuC": "5LM, 9K",
    "gf180mcuD": "5LM, 11K",
}


def _check_metal_res_variant(family: str, variant: str, level: int) -> None:
    """Raise :class:`GenError` when ``level`` may not be drawn on ``variant``
    (see :data:`_PDK_METAL_RES_LEVEL_VARIANTS`) -- before any output exists,
    naming the offending variant and the stack the level requires."""
    allowed = _PDK_METAL_RES_LEVEL_VARIANTS.get((family, level))
    if allowed is None or variant in allowed:
        return
    stack = _GF180MCU_VARIANT_STACK.get(variant)
    raise GenError(
        f"generator 'res_array': params.metal_level {level} is not supported "
        f"on PDK variant '{variant}'"
        + (f" ({stack})" if stack else "")
        + f" -- it draws rm4 (Metal4 body, Via4, Metal5 landing), which is valid "
        f"only on the 5LM stack ({', '.join(allowed)}). On the native 4LM "
        "stack the same Metal4 strip is the top metal and extracts as tm11k "
        "(0.24 ohm against 0.54 ohm as rm4 for one six-square strip), so it "
        f"would not be the requested device; use {' or '.join(allowed)}"
    )


def _metal_res_landing_floors_um(
    variant: str, landing: tuple[int, int]
) -> tuple[float, float]:
    """``(side_um, space_um)`` the native top-metal rules impose on a
    ``res_array`` landing pad drawn on ``landing`` on ``variant`` -- ``(0.0,
    0.0)`` ("no floor, draw the generic pad") unless ``landing`` is that
    variant's top metal (issue #8363).

    ``side_um`` floors *both* pad dimensions: ``MT.1`` (minimum width) and
    ``MT.4`` (minimum area, so a square pad needs ``sqrt(area)``), whichever
    is larger. ``space_um`` is ``MT.2a``, the same-layer edge spacing between
    neighbouring pads. All three values are read from
    :mod:`.pdk_top_metal_floors` -- the values ``klt gen-compose``
    already floors its own top-metal landing pads at -- never restated here.

    Applying only when *all three* tables key the variant and plane keeps
    every other variant/level exactly as before: ``gf180mcuC``/``gf180mcuD``
    level 3 lands on Metal4, which is not their top metal; ``gf180mcuB`` has a
    space entry (its Metal4 is the 4LM top metal) but no width/area entry and
    cannot draw level 4 at all."""
    width = _top_metal_floors.TOP_METAL_LANDING_WIDTH_FLOOR_UM.get(variant)
    area = _top_metal_floors.TOP_METAL_LANDING_AREA_FLOOR_UM2.get(variant)
    space = _top_metal_floors.TOP_METAL_LANDING_SPACE_FLOOR_UM.get((variant, landing))
    if width is None or area is None or space is None:
        return 0.0, 0.0
    return round(max(width, math.sqrt(area)), 9), space


#: Float slack when counting whole manufacturing-grid steps (values arrive
#: already rounded to 9 places, so anything inside this is representation noise).
_GRID_EPS = 1e-9


def _landing_pad_um(
    width_um: float, landing_min_um: float, grid_um: float
) -> tuple[float, float, float, float]:
    """``(landing_um, pad_y0_um, pad_h_um, centre_um)`` for ``_res_unit_layout``'s
    end pad across the body axis (issue #8363), the body spanning
    ``0..width_um``; ``centre_um`` is where the contact and the port sit.

    With a landing floor *and* a manufacturing grid, the floor is rounded up to
    the grid and both pad edges land on it: centring a 0.75um pad on a 0.505um
    body would put them at -0.1225um/0.6275um (off the 0.005um grid, so the
    drawn edges round to 0.749um and the native ``MT.4`` area minimum fails),
    and the folded row pitch built from such a pad would miss ``MT.2a``. The
    pad's low edge is the centred one rounded *down* to the grid and its high
    edge is at least the body's top, so it always encloses the body and is
    never narrower than the floor; the body width is never touched. Otherwise
    (no floor, or no grid) it is the plain centred ``max(width, floor)`` pad
    on the body's own centre, exactly as before."""
    if landing_min_um <= 0.0 or grid_um <= 0.0:
        pad_h_um = max(width_um, landing_min_um)
        return landing_min_um, (width_um - pad_h_um) / 2.0, pad_h_um, width_um / 2.0
    body = width_um / grid_um
    floor = math.ceil(landing_min_um / grid_um - _GRID_EPS)
    low = min(0, math.floor((body - floor) / 2.0 + _GRID_EPS))
    high = max(math.ceil(body - _GRID_EPS), low + floor)
    return (
        round(floor * grid_um, 9),
        round(low * grid_um, 9),
        round((high - low) * grid_um, 9),
        round((low + high) / 2.0 * grid_um, 9),
    )


def _res_column_pitch_um(
    unit_length_um: float, gap_um: float, grid_um: float
) -> tuple[float, float]:
    """Column pitch and realised gap, shared by placements and port reporting.

    ``grid_um`` is the grid the pitch rounds *up* onto (``0.0`` = unsnapped):
    the landing grid for a floored ``metal_level``, else the layout dbu (issue
    #9076). Unsnapped, an off-dbu ``spacing_um`` put each later column on a
    half-dbu offset, so ``_insert_boxes`` rounded a unit's two body edges in
    opposite directions, drawing some bodies 1 dbu long or short with the ports
    half a dbu off their pads.
    """
    if grid_um <= 0.0:
        return unit_length_um + gap_um, gap_um
    # The validated body and both end heads span whole grid steps.
    # Round the whole pitch up once so that even distant columns translate
    # intact pads, and so the realised gap never falls below the request when
    # the unit length is itself off the grid (issue #9076): rounding the two
    # apart could take a half step off the unit and hand it to the gap.
    pitch_um = round(
        math.ceil((unit_length_um + gap_um) / grid_um - _GRID_EPS) * grid_um, 9
    )
    return pitch_um, max(0.0, round(pitch_um - unit_length_um, 9))


def _res_dummy_cells(
    first: tuple[int, int, int],
    last: tuple[int, int, int],
    dummy: int,
    pitch_um: float,
    row_pitch_um: float,
) -> list[dict[str, float]]:
    """Origins of the ``dummy`` flank units at each end of a ``res_array``.

    ``first``/``last`` are the first and last real unit's ``(row, column,
    direction)``; each dummy continues its row's own fold direction away from
    the unit it flanks (``dummy=0`` gives none).
    """
    first_row, first_column, first_direction = first
    last_row, last_column, last_direction = last
    cells = []
    for dc in range(1, dummy + 1):
        cells.append(
            {
                "x0_um": (first_column - first_direction * dc) * pitch_um,
                "y0_um": first_row * row_pitch_um,
            }
        )
        cells.append(
            {
                "x0_um": (last_column + last_direction * dc) * pitch_um,
                "y0_um": last_row * row_pitch_um,
            }
        )
    return cells


def _res_spacing_widen_reason(
    spacing_snapped: bool, metal_level: int, floors: dict[str, float], grid_um: float
) -> str:
    """Why ``res_array`` drew a wider ``spacing_um`` than requested.

    ``spacing_snapped`` is False when the ``metal_level`` spacing floor alone
    set the gap; otherwise a grid round did, the landing grid if the level has
    a landing floor, else ``grid_um`` (the layout dbu, issue #9076).
    """
    if not spacing_snapped:
        return (
            f"metal_level {metal_level}'s own end-via/landing spacing floor "
            "(sky130 met5.space.1, gf180mcu MT.2a) binds above the requested value"
        )
    if floors["landing_min_um"]:
        return (
            f"to align landings to the {floors['landing_grid_um']}um manufacturing grid"
        )
    return (
        f"to round the column pitch up onto the {grid_um}um layout grid, so every "
        "unit starts on the grid and the gap never shrinks"
    )


def _check_metal_res_body(
    length_um: float, width_um: float, floors: dict[str, float]
) -> None:
    """Check the marked body's exact dimensions before the PCell writes any GDS."""
    if not floors["landing_min_um"]:
        return
    space_um = floors["via_space_min_um"]
    if length_um < space_um - _GRID_EPS:
        raise GenError(
            f"generator 'res_array': params.length_um {length_um} is below "
            f"{space_um}um -- the native "
            f"{_top_metal_floors.TOP_METAL_LANDING_SPACE_FLOOR_RULE_ID} spacing "
            "between the two landing pads of one resistor, whose inner edges are "
            f"length_um apart; raise length_um to at least {space_um}"
        )
    grid_um = floors["landing_grid_um"]
    for name, value in (("length_um", length_um), ("width_um", width_um)):
        neighbours = _mfg_grid_neighbours(grid_um, value)
        if neighbours is not None:
            raise GenError(
                f"generator 'res_array': params.{name} {value}um cannot be drawn "
                f"on the {grid_um}um manufacturing grid for rm4. "
                f"Choose an on-grid {name}, such as {neighbours[1]}um."
            )
