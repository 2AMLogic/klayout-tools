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
length of :mod:`klayout_tools.gen_res_sab`. This module imports nothing from
``gen``.
"""

from __future__ import annotations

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
        (31, 0): 0.3,  # Pplus -- PRES.5
    },
    "sg13g2": _IHP_RES_MASK_ENCLOSURE_UM,
    "sg13cmos5l": _IHP_RES_MASK_ENCLOSURE_UM,
}


def _res_mask_head_enclosure_um(family: str, pair: tuple[int, int] | None) -> float:
    """Enclosure (um) of the whole unit -- end heads included -- by the
    requires-mask ``pair`` on ``family`` (see
    :data:`_PDK_RES_FLAVOR_MASK_ENCLOSURE_UM`), or ``0.0`` for a mask drawn
    over the body segment only (and for ``pair=None``, an unused mask slot)."""
    if pair is None:
        return 0.0
    return _PDK_RES_FLAVOR_MASK_ENCLOSURE_UM.get(family, {}).get(pair, 0.0)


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
    info: dict[str, Any], enclosure_um: float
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
    return (-ext_x, pad_y0 - ext_y, unit["total_len_um"] + ext_x, pad_y1 + ext_y)
