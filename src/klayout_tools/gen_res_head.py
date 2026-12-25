"""Precision-poly-resistor end-head geometry for ``res_array``.

Sibling of :mod:`klayout_tools.gen_layer_params` and :mod:`klayout_tools.gen`
in the oversized-module split series (#1875, #3722), split out while landing
issue #5704 so the new head-length rule fits the per-file size ratchet. It
holds everything that decides how a contacted end head is drawn: the
per-(PDK family, flavor) rectangular end-contact size (issue #2449), the
minimum end-head length (issue #5704), their two resolvers, the note that
discloses a non-default head length, and the requires-mask box that must cover
the heads (issue #2449). The tables and resolvers moved here from
``gen_layer_params`` (which imports the two resolvers it still calls) and the
mask-box helper from ``gen``; their bodies are unchanged. Issue #9799 added the
per-family mask-enclosure table (moved here from ``gen_layer_params``, with
sg13g2's entries), its resolver, ``_res_body_masks`` and
``_res_unit_head_len_um``, which also folds in the SalBlock-to-contact head
length of :mod:`klayout_tools.gen_res_sab`. Issue #10214 added the third
placement, the contacted-head implant (gf180mcu high-sheet Pplus), with its
table and box helper, and ``_res_flavor_mask_boxes_um``, the one placement
dispatch the ``res_array`` PCell draws its flavour masks through. This module
imports nothing from ``gen``.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_res_sab import _res_sab_head_len_um

#: Context-dependent **rectangular** end-contact size per ``(family, flavor)``
#: for ``res_array``'s poly-body path (issue #2449), as ``(w_um, h_um)`` --
#: ``w_um`` along the current-flow axis, ``h_um`` across it.
#:
#: sky130's precision poly resistors (``flavor="high"``/``"xhigh"``, the only
#: ones drawn under ``rpm``/``urpm``) are exempt from the ordinary 0.17um licon
#: rule: ``sky130.lydrc`` ``licon.1b/c`` ("minimum/maximum width/length of
#: licon inside poly resistor : 2.0/0.19um") demands every such licon have
#: edges of exactly 0.19um and 2.0um, i.e. a 0.19um x 2.0um slot. The rule
#: constrains the edge lengths only, not which axis is long; the generator
#: draws the 2.0um edge across the current flow (y), so the slot spans the
#: full resistor head. (The foundry's own ``res_high_po``/``res_xhigh_po``
#: cells draw a *body-width* head with the contact at its far end -- there
#: is no dogbone; ``sky130A.tcl``'s ``res_draw`` sets ``hepl = w/2``, so the
#: head is exactly the resistor body width. The generator keeps its centred
#: slot instead -- issue #5704.) The pitch to a neighbouring
#: contact (``licon.2b``/``licon.2c``: 0.35um / 0.51um) stays met by the
#: unit pitch. An empty/absent entry means the ordinary layer-keyed cut size
#: applies.
_PDK_RES_FLAVOR_END_CONTACT_UM: dict[str, dict[str, tuple[float, float]]] = {
    "sky130": {
        "high": (0.19, 2.0),
        "xhigh": (0.19, 2.0),
    },
}


#: Minimum end-head length (um) along the current-flow axis per
#: ``(family, flavor)`` for ``res_array``'s poly-body path (issue #5704) --
#: how far the contacted end head must extend the resistor body. Resolved as
#: a ``max()`` over the enclosure-derived region :func:`_res_unit_layout`
#: would draw anyway, so a family/flavour absent here keeps the generic
#: enclosure-derived head unchanged.
#:
#: sky130's precision poly resistors (``flavor="high"``/``"xhigh"``) are the
#: only entries: open_pdks ``sky130A.tech``'s DRC (``c6d73a35f524``, inside
#: the ``variants (fast),(full)`` POLY block, so it fires under ``drc(fast)``
#: -- Magic's default style -- as well as ``drc(full)``) demands ``extend
#: xpc/a xhrpoly,uhrpoly 2160`` -- "poly contact extends poly resistor by <
#: 2.16um (licon.1c + li.5)" -- one violation per too-short head. 2.16um is
#: exactly what the foundry's own cells draw: ``sky130A.tcl``'s
#: ``res_to_endcont 1.985`` + ``end_contact_size/2`` 0.095 +
#: ``poly_surround`` 0.08, identical at all five widths and both flavours.
#: Measured 2026-11-15: the generator's previous 0.39um head reported the
#: rule twice per unit; heads >= 2.08um measure clean, and the foundry's
#: 2.16um is taken in preference to that unexplained 0.08um slack below the
#: stated rule.
_PDK_RES_FLAVOR_HEAD_LEN_UM: dict[str, dict[str, float]] = {
    "sky130": {
        "high": 2.16,
        "xhigh": 2.16,
    },
}


# Both IHP maximal decks measure GatPoly | PolyRes, including the end heads.
_IHP_RES_MASK_ENCLOSURE_UM = {
    (111, 0): 0.18,  # EXTBlock -- Rsil.e / Rppd.d / Rhi.e
    (14, 0): 0.18,  # pSD      -- Rppd.b / pSD.n / Rhi.c
    (7, 0): 0.18,  # nSD      -- Rhi.c
}

#: Enclosure (um) of the whole poly resistor -- body *and* contacted end
#: heads -- by each requires-mask, keyed by family then mask layer (issues
#: #2449, #9799). A mask absent here keeps the body-only marker box. The
#: resistor-ID marker (sky130 ``poly.res`` 66/13, sg13g2 ``PolyRes`` 128/0)
#: always stays on the body only. Neighbouring units' boxes abut, so the
#: per-mask width/space rules (``npc.1``/``npc.2``, ``EXTB.b``) are met.
#:
#: sky130 (issue #2449): upstream ``sky130A_mr.drc`` exempts a licon from
#: ``licon.1`` only inside ``(rpm | urpm) & psdm & poly.interacting(poly_rs)``,
#: so the masks must cover the end-pad licons. Values are the periphery rules
#: ``rpm.3`` (rpm/urpm enclosure of the poly resistor, 0.2um) and ``rpm.4``
#: (psdm enclosure, 0.11um); npc (issue #3077) takes the 0.095um with which
#: ``sky130A.tech``'s own ``cifoutput`` grows NPC around ``xpc`` / ``xhrpoly``
#: / ``uhrpoly``.
#:
#: sg13g2 (issue #9799): the resistor the deck measures is ``GatPoly_res =
#: GatPoly | PolyRes`` -- heads *and* body -- and ``sg13g2_maximal.drc`` wants
#: it enclosed by 0.18um on every side by EXTBlock (``Rsil.e``/``Rppd.d``/
#: ``Rhi.e``), pSD (``Rppd.b``, ``pSD.n``, ``Rhi.c``) and nSD (``Rhi.c``; with
#: ``Rhi.b`` pinning nSD to pSD). Drawn over the body alone, as before, none of
#: them reached the heads. SalBlock is *not* here: it covers the body only (see
#: :data:`~.gen_res_sab._PDK_RES_SAB_UM`).
#:
#: gf180mcu (issue #10214): the native ``rule_decks/hres.rb`` measures the
#: Resistor high-sheet marker (62/0) on the whole contacted poly bar --
#: ``HRES.4``, RESISTOR overlap of the resistor poly >= 0.4um -- which is
#: also how the foundry's ``draw_ppolyf_u_high_Rs_res`` draws it
#: (``resistor_poly_enc``). Neighbouring units' markers merge, as ``HRES.1``
#: allows ("merge if the spacing is less than 0.4um").
#:
#: gf180mcu (issue #10168): the runset measures the resistor as ``Poly2 & Pplus``
#: that interacts with SAB and ``RES_MK``, so Pplus decides what ``PRES.*`` see.
#: ``PRES.5`` wants Pplus 0.3um past that poly on every side, heads included
#: (``PP.9``'s 0.18um is then met too); drawn over the body alone, Pplus was
#: flush with the poly's long edges and stopped on the SAB ends.
_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM: dict[str, dict[tuple[int, int], float]] = {
    "sky130": {
        (86, 20): 0.2,  # rpm  -- rpm.3
        (79, 20): 0.2,  # urpm -- rpm.3
        (94, 20): 0.11,  # psdm -- rpm.4
        (95, 20): 0.095,  # npc  -- sky130A.tech cifoutput "xpc surrounds ... 0.095um"
    },
    "gf180mcu": {
        (31, 0): 0.3,  # Pplus -- PRES.5 (generic whole-unit implant)
        (62, 0): 0.4,  # Resistor -- HRES.4
    },
    "sg13g2": _IHP_RES_MASK_ENCLOSURE_UM,
    "sg13cmos5l": _IHP_RES_MASK_ENCLOSURE_UM,
}


#: Manufacturing grid (um) a resistor mask's outer edges are rounded outward to
#: when ``family``'s curated deck declares no ``ongrid`` rule on its layer
#: (issue #10431): sky130 urpm, and the IHP pSD, nSD and EXTBlock. sky130A_mr.drc
#: itself grid-checks every neighbouring mask (``x.1b`` OFFGRID, 0.005um) but not
#: urpm, so there is no urpm rule to curate. IHP's native decks do check its
#: three layers at 5 nm (``geometry/3_1_offgrid.drc``; ``OffGrid.*`` in
#: ``sg13cmos5l_maximal.drc``), the ``"grid": 0.005`` of ``sg13g2_tech.json`` and
#: ``sg13cmos5l_tech.json``; the curated decks do not carry those rules.
_PDK_RES_MASK_FALLBACK_GRID_UM: dict[str, float] = {
    "sky130": 0.005,
    "sg13g2": 0.005,
    "sg13cmos5l": 0.005,
}


def _res_mask_grid_um(family: str, pair: tuple[int, int] | None) -> float:
    """The grid (um) requires-mask ``pair`` of ``family`` is rounded outward to:
    the curated deck's own, else :data:`_PDK_RES_MASK_FALLBACK_GRID_UM`'s --
    ``0.0`` for ``pair=None``, an unused mask slot."""
    from .gen_layer_params import mfg_grid_um

    if pair is None:
        return 0.0
    return mfg_grid_um(family, pair) or _PDK_RES_MASK_FALLBACK_GRID_UM.get(family, 0.0)


def _res_mask_head_enclosure_um(family: str, pair: tuple[int, int] | None) -> float:
    """Enclosure (um) of the whole unit -- end heads included -- by the
    requires-mask ``pair`` on ``family`` (see
    :data:`_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM`), or ``0.0`` for a mask drawn
    over the body segment only (and for ``pair=None``, an unused mask slot)."""
    if pair is None:
        return 0.0
    return _PDK_RES_FLAVOR_MASK_ENCLOSURE_UM.get(family, {}).get(pair, 0.0)


#: Per (PDK family, flavour): the implant a poly resistor draws over each
#: *contacted end head* -- ``{mask layer: enclosure of the head}`` in um (issue
#: #10214) -- a third placement beside the body-only marker box and the
#: whole-unit box of :data:`_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM`. The mask
#: covers the head's poly, grows by its enclosure on the end away from the
#: body and across the body axis, and ends flush with the body segment, so
#: ``poly AND NOT implant`` is exactly the resistive body. It is not part of
#: the flavour's ``requires`` set: the extraction decks never key off it.
#:
#: gf180mcu's high-sheet flavours: Pplus (31/0) over both contacted heads at
#: 0.18um, as the foundry's own ``draw_ppolyf_u_high_Rs_res`` draws it
#: (``implant_poly_enc``, open_pdks ``f6eeac7d``). The native runset's
#: ``rule_decks/hres.rb`` selects the body with ``poly2_drawn
#: .interacting(pplus).interacting(sab).interacting(res_mk)``: without the
#: head implant no ``HRES.*`` rule evaluates the resistor, whatever else is
#: wrong with it. ``HRES.7`` wants Pplus to enclose each contact by 0.2um; the
#: contact sits 0.32um inside the head (``HRES.8``'s head length,
#: :data:`~.gen_res_sab._GF180MCU_HRES_SAB_UM`), and
#: :func:`_res_head_implant_boxes_um` grows the implant to half the row gap
#: across the body axis, so 0.18um leaves at least 0.30um on the narrowest
#: allowed body. ``HRES.12a`` wants RES_MK to coincide with the Pplus-defined
#: body, which is why the implant stops at the RES_MK edge rather than
#: covering the body.
_GF180MCU_HRES_HEAD_IMPLANT_UM: dict[tuple[int, int], float] = {(31, 0): 0.18}
_PDK_RES_FLAVOR_HEAD_IMPLANT_UM: dict[str, dict[str, dict[tuple[int, int], float]]] = {
    "gf180mcu": {
        flavor: _GF180MCU_HRES_HEAD_IMPLANT_UM for flavor in ("1k", "2k", "3k")
    },
}

#: ``HRES.2``: the minimum Poly2 resistor width the native gf180mcu deck
#: checks once it has selected a high-sheet body; reported, never enforced
#: (:func:`~.gen_res_rounding._res_hres_width_warnings`).
_GF180MCU_HRES_POLY_WIDTH_UM = 1.0


def _res_flavor_head_implant_layers(
    family: str, flavor: str
) -> tuple[tuple[int, int], ...]:
    """The contacted-head implant masks of ``flavor`` on ``family`` (see
    :data:`_PDK_RES_FLAVOR_HEAD_IMPLANT_UM`), in table order -- empty for a
    flavour without one."""
    return tuple(_PDK_RES_FLAVOR_HEAD_IMPLANT_UM.get(family, {}).get(flavor, {}))


def _res_mask_head_implant_um(
    family: str, flavor: str, pair: tuple[int, int] | None
) -> float:
    """Enclosure (um) of each contacted end head by requires-mask ``pair`` of
    ``flavor`` on ``family`` (see :data:`_PDK_RES_FLAVOR_HEAD_IMPLANT_UM`), or
    ``0.0`` for a mask drawn over the body segment or the whole unit instead
    (and for ``pair=None``, an unused mask slot)."""
    if pair is None:
        return 0.0
    return (
        _PDK_RES_FLAVOR_HEAD_IMPLANT_UM.get(family, {}).get(flavor, {}).get(pair, 0.0)
    )


def _res_flavor_slot_params(
    family: str,
    flavor: str,
    layers: tuple[tuple[int, int], ...],
    sab_layer: tuple[int, int] | None,
    sab_geometry_um: tuple[float, float],
) -> dict[str, Any]:
    """The ``res_flavor_<i>_*`` PCell params of a poly-body ``res_array``
    (issue #1451): one ``layer``/``present``/placement group per mask of
    ``layers`` -- the flavour's ``requires`` masks, then its contacted-head
    implant -- over ``_MAX_RES_FLAVOR_LAYERS`` slots, the tail of a narrower
    list left absent (``present`` false, every placement 0.0), as the
    ``well_present``/``bjt_mark_present`` precedent. The mask equal to
    ``sab_layer`` is the salicide block and takes ``sab_geometry_um``, its
    ``(side_extension_um, end_extension_um)`` past the body segment (issues
    #3000, #10214). An empty ``layers`` -- a ``metal_level`` request -- leaves
    every slot absent."""
    import klayout.db as kdb

    from .gen_layer_params import _MAX_RES_FLAVOR_LAYERS

    side_ext_um, end_ext_um = sab_geometry_um
    resolved: dict[str, Any] = {}
    for i in range(_MAX_RES_FLAVOR_LAYERS):
        pair = layers[i] if i < len(layers) else None
        present = pair is not None
        is_sab = present and pair == sab_layer
        resolved[f"res_flavor_{i}_layer"] = (
            kdb.LayerInfo(*pair) if pair is not None else kdb.LayerInfo(0, 0)
        )
        resolved[f"res_flavor_{i}_present"] = present
        resolved[f"res_flavor_{i}_grid_um"] = _res_mask_grid_um(family, pair)
        resolved[f"res_flavor_{i}_head_implant_um"] = _res_mask_head_implant_um(
            family, flavor, pair
        )
        resolved[f"res_flavor_{i}_head_enclosure_um"] = _res_mask_head_enclosure_um(
            family, pair
        )
        resolved[f"res_flavor_{i}_side_extension_um"] = side_ext_um if is_sab else 0.0
        resolved[f"res_flavor_{i}_end_extension_um"] = end_ext_um if is_sab else 0.0
    return resolved


def _res_body_masks(family: str, flavor: str) -> tuple[tuple[int, int], ...]:
    """The requires-masks of ``flavor`` on ``family`` drawn over the resistor
    body segment alone -- those whose width tracks ``length_um`` -- i.e. the
    flavour's masks minus the whole-unit ones of
    :data:`_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM`."""
    from .gen_layer_params import _res_flavor_layers

    return tuple(
        pair
        for pair in _res_flavor_layers(family, flavor)
        if _res_mask_head_enclosure_um(family, pair) == 0.0
    )


def _res_end_contact_um(
    family: str, flavor: str, metal_level: int = 0
) -> tuple[float, float]:
    """``(w_um, h_um)`` of ``res_array``'s rectangular precision-poly end
    contact for this request (see :data:`_PDK_RES_FLAVOR_END_CONTACT_UM`), or
    ``(0.0, 0.0)`` when the ordinary square cut applies -- always for
    ``metal_level != 0`` (metal resistors ignore ``flavor``)."""
    if metal_level:
        return (0.0, 0.0)
    return _PDK_RES_FLAVOR_END_CONTACT_UM.get(family, {}).get(flavor, (0.0, 0.0))


def _res_head_len_um(family: str, flavor: str, metal_level: int = 0) -> float:
    """Minimum end-head length (um) along the current-flow axis for this
    request (see :data:`_PDK_RES_FLAVOR_HEAD_LEN_UM`), or ``0.0`` when the
    generic enclosure-derived head applies -- always for ``metal_level != 0``
    (metal resistors ignore ``flavor``)."""
    if metal_level:
        return 0.0
    return _PDK_RES_FLAVOR_HEAD_LEN_UM.get(family, {}).get(flavor, 0.0)


def _res_unit_head_len_um(family: str, flavor: str, metal_level: int = 0) -> float:
    """The end-head length (um) ``res_array`` draws for this request: the
    larger of :func:`_res_head_len_um`'s PDK table (sky130 precision poly,
    issue #5704) and :func:`~klayout_tools.gen_res_sab._res_sab_head_len_um`'s
    exact SalBlock-to-contact clearance (sg13g2 ``rppd``/``rhigh``, issue
    #9799). ``0.0`` -- the generic enclosure-derived head -- for any other
    request, always for ``metal_level != 0``."""
    return max(
        _res_head_len_um(family, flavor, metal_level),
        _res_sab_head_len_um(family, flavor, metal_level),
    )


def _res_head_note(head_len_um: float) -> str:
    """Suffix for ``res_array``'s end-contact ``drc_hints`` note disclosing a
    non-default end-head length (issue #5704), or ``""`` for the generic head."""
    if head_len_um <= 0.0:
        return ""
    return (
        f", extended to {head_len_um}um along the body axis (the PDK's "
        "licon.1c + li.5 precision-resistor contact-extension rule; the unit "
        "pitch grows accordingly)"
    )


def _res_flavor_mask_box_um(
    info: dict[str, Any],
    enclosure_um: float,
    grid_um: float,
    origin_um: tuple[float, float],
) -> tuple[float, float, float, float]:
    """Per-unit box (unit-local um) for a precision-resistor requires-mask
    that must cover the *whole* unit -- body plus contacted dogbone heads --
    rather than just :func:`_res_unit_layout`'s body-only ``"marker"`` box
    (issue #2449).

    sky130's upstream deck only exempts a licon from the ordinary 0.17um
    ``licon.1`` rule inside ``prec_resistor = (rpm | urpm) & psdm &
    poly.interacting(poly_rs)`` (``sky130A_mr.drc``), so ``rpm``/``urpm`` and
    ``psdm`` must enclose the end-pad licons too, as the foundry
    ``res_high_po``/``res_xhigh_po`` cells do. ``enclosure_um`` is the
    official enclosure of the poly resistor by that mask (``rpm.3`` 0.2um,
    ``rpm.4`` 0.11um for ``psdm``). Toward a neighbouring unit (within a row
    or across a row fold) the box grows to half the gap when that is larger,
    so neighbouring masks abut and merge instead of leaving a sliver gap
    below ``rpm.2``'s 0.84um / ``psdm``'s 0.38um spacing floor.

    With a mask grid (``grid_um`` > 0, issue #10403) the outer edges are
    rounded outward onto it where the unit is drawn, at ``origin_um``: the
    returned box is still unit-local, and its edges land on the grid once the
    unit's placement offset is added.

    A serpentine body (``params.runs`` > 1, issue #8605) is one unit with no
    neighbour to merge with: its ``mask_bbox_um`` (the whole body, heads
    included) is simply grown by ``enclosure_um``.
    """
    bbox = info.get("mask_bbox_um")
    if bbox is not None:
        x0, y0, x1, y1 = bbox
        return (
            x0 - enclosure_um,
            y0 - enclosure_um,
            x1 + enclosure_um,
            y1 + enclosure_um,
        )
    unit = info["unit"]
    pad_y0 = unit["pad_y0_um"]
    pad_y1 = pad_y0 + unit["pad_height_um"]
    ext_x = max(enclosure_um, info["spacing_um"] / 2.0)
    ext_y = max(enclosure_um, (info["row_pitch_um"] - unit["pad_height_um"]) / 2.0)
    x0, y0 = -ext_x, pad_y0 - ext_y
    x1, y1 = unit["total_len_um"] + ext_x, pad_y1 + ext_y
    if grid_um <= 0.0:
        return (x0, y0, x1, y1)
    # A gap of an odd number of grid steps has no on-grid midpoint.
    # Round outward so facing masks overlap and the enclosure is always met.
    # Round the placed edge, not the unit-local one: on an off-grid unit pitch
    # (``snap: false`` or an off-grid ``spacing_um``) the placement offset
    # would carry a unit-local grid edge back off the grid.
    ox, oy = origin_um
    return (
        math.floor((x0 + ox) / grid_um + 1e-9) * grid_um - ox,
        math.floor((y0 + oy) / grid_um + 1e-9) * grid_um - oy,
        math.ceil((x1 + ox) / grid_um - 1e-9) * grid_um - ox,
        math.ceil((y1 + oy) / grid_um - 1e-9) * grid_um - oy,
    )


def _res_head_implant_boxes_um(
    info: dict[str, Any],
    enclosure_um: float,
    grid_um: float,
    origin_um: tuple[float, float],
) -> list[tuple[float, float, float, float]]:
    """Per-unit boxes (unit-local um) of a contacted-head implant drawn at
    ``enclosure_um`` (see :data:`_PDK_RES_FLAVOR_HEAD_IMPLANT_UM`, issue
    #10214): one over each end head's poly pad, grown by the enclosure on its
    three outward sides -- the end away from the body and both sides across
    the body axis -- and ending flush with the body segment.

    Toward a neighbouring unit the box grows to half the gap when that is
    larger, as :func:`_res_flavor_mask_box_um` does, so neighbouring implants
    abut and merge instead of leaving a sliver gap below the deck's implant
    spacing floor (gf180mcu ``PP.2``, 0.4um). That growth is what keeps the
    implant 0.2um past a contact on the narrowest body, across the body axis.
    """
    unit = info["unit"]
    left, bottom, right, top = _res_flavor_mask_box_um(
        info, enclosure_um, grid_um, origin_um
    )
    boxes = []
    for x0, _, x1, _ in unit["boxes_um"]["metal"]:
        if x0 <= 0.0:
            boxes.append((left, bottom, x1, top))
        if x1 >= unit["total_len_um"]:
            boxes.append((x0, bottom, right, top))
    return boxes


def _grow_boxes_across_axis(
    boxes: list[tuple[float, float, float, float]], extension_um: float
) -> list[tuple[float, float, float, float]]:
    """Grow each box by ``extension_um`` on both y sides (0.0 = unchanged)."""
    return [(x0, y0 - extension_um, x1, y1 + extension_um) for x0, y0, x1, y1 in boxes]


def _grow_boxes_along_axis(
    boxes: list[tuple[float, float, float, float]], extension_um: float
) -> list[tuple[float, float, float, float]]:
    """Grow each box by ``extension_um`` on both x sides (0.0 = unchanged)."""
    return [(x0 - extension_um, y0, x1 + extension_um, y1) for x0, y0, x1, y1 in boxes]


def _res_flavor_mask_boxes_um(
    info: dict[str, Any],
    marker_boxes: list[tuple[float, float, float, float]],
    origin_um: tuple[float, float],
    head_implant_um: float,
    head_enclosure_um: float,
    side_extension_um: float,
    end_extension_um: float,
    grid_um: float,
) -> list[tuple[float, float, float, float]]:
    """The boxes (unit-local um) a requires-mask is drawn on for the unit at
    ``origin_um``, by the placement ``_resistor_layer_params`` resolved for
    its slot: over the two contacted heads
    (:data:`_PDK_RES_FLAVOR_HEAD_IMPLANT_UM`), else over the whole unit
    (:data:`_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM`), else over the body-segment
    ``marker_boxes`` -- the last two then grown by ``side_extension_um``
    across and ``end_extension_um`` along the body axis (the gf180mcu SAB,
    :data:`~.gen_res_sab._PDK_RES_FLAVOR_SAB_UM`).
    """
    if head_implant_um > 0.0:
        return _res_head_implant_boxes_um(info, head_implant_um, grid_um, origin_um)
    if head_enclosure_um > 0.0:
        boxes = [_res_flavor_mask_box_um(info, head_enclosure_um, grid_um, origin_um)]
    else:
        boxes = marker_boxes
    return _grow_boxes_across_axis(
        _grow_boxes_along_axis(boxes, end_extension_um), side_extension_um
    )
