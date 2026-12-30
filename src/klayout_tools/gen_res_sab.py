"""Salicide-block (SAB) geometry for ``res_array``'s poly body.

Sibling of :mod:`klayout_tools.gen_layer_params` in the oversized-module split
series (#1875, #3722, #5704, #8363), split out while landing issue #9085 so
the SAB minimum-area rule fits the per-file size ratchet. It holds the
per-family SAB table and its resolver, moved here from ``gen_layer_params``
(which re-imports both), the per-flavour overrides of that table (issue
#10214), plus what #9085 adds: the side extension that keeps
each unit's SAB over the deck's minimum area. Like
:mod:`gen_layer_params_checks`, the resolver reads the flavour tables and the
manufacturing-grid lookup it needs from ``gen_layer_params`` lazily, inside
the function. This module imports nothing from ``gen``.
"""

from __future__ import annotations

import math
from typing import Any

# Sal.c (poly enclosure), Sal.e and Rppd.c/Rhi.d (exact contact clearance)
# agree in the sg13g2 and sg13cmos5l maximal decks.
_IHP_RES_SAB_UM = {
    "layer": (28, 0),
    "contact_exact_space_um": 0.20,
    "side_extension_um": 0.20,
}

#: Salicide-block (SAB) geometry for ``res_array``'s poly body, keyed by family:
#: gf180mcu (#3000), sg13g2 (#9799) and sg13cmos5l (#9804). gf180mcu's ``sab.drc``
#: constrains an unsalicided poly resistor in two directions the body-only
#: marker box violated:
#:
#: - ``contact_space_um``: ``SB.4``, SAB-to-contact space >= 0.15um. The SAB is
#:   drawn on the body segment, so the end head is lengthened until the
#:   contact edge sits this far from the body (the generic enclosure margin
#:   left 0.10um). Body length, and so the extracted ``L``, is unchanged.
#: - ``side_extension_um``: ``SB.9``/``SB.10`` -- the SAB must run >= 0.22um
#:   past the poly body's long edges (a SAB edge flush with the poly edge is
#:   what ``SB.10`` flagged). Folded rows are 0.4um apart, so the extended
#:   SABs of adjacent rows overlap and merge instead of tripping ``SB.2``.
#:   It is a minimum: a unit's SAB is ``length_um`` by ``width_um + 2 *`` the
#:   extension, so :func:`_res_sab_geometry_um` widens it further wherever the
#:   deck's minimum-area rule on the SAB layer (gf180mcu ``SB.13``, issue
#:   #9059) needs more -- the default body's 1.72um^2 SAB (issue #9085).
#: - ``contact_exact_space_um`` (issue #9799): a SAB-to-contact space that is a
#:   minimum *and* a maximum, so the head cannot simply be lengthened until the
#:   rule is met. IHP sg13g2's ``Sal.e`` is 0.20um and ``Rppd.c``/``Rhi.d`` pin
#:   the same 0.20um from above ("Min. and max. SalBlock space to Cont"). The
#:   drawn cut is the PDK's fixed 0.16um, not the generic 0.22um the
#:   ``contact_space_um`` path sizes the head from, so the head is instead
#:   ``cut + 2 * space`` long (:func:`_res_sab_head_len_um`) and its centred cut
#:   lands exactly ``space`` from the SAB. ``Sal.c`` (SAB extension over
#:   GatPoly, 0.20um) is the ``side_extension_um``.
#:
#: Values are from the open GF180MCU DRM / ``sab.drc`` (SB.4: 0.15um,
#: SB.9/SB.10: 0.22um), ``pres.rb`` (PRES.6: 0.28um, PRES.7: 0.22um) and
#: IHP-Open-PDK 0.3.0's ``sg13g2_maximal.drc``. A family absent here draws the
#: body-only SAB.
_PDK_RES_SAB_UM: dict[str, dict[str, Any]] = {
    "gf180mcu": {
        "layer": (49, 0),
        "contact_space_um": 0.15,
        "side_extension_um": 0.22,
    },
    "sg13g2": _IHP_RES_SAB_UM,
    "sg13cmos5l": _IHP_RES_SAB_UM,
}

#: Per (PDK family, flavour) overrides of :data:`_PDK_RES_SAB_UM`, for a
#: flavour whose salicide block the PDK's own deck measures differently from
#: the family's generic one (issue #10214), plus one key the family entry has
#: no use for:
#:
#: - ``end_extension_um``: how far the SAB runs past the body segment's ends
#:   into the contacted heads (:func:`_res_sab_end_extension_um`). Absent, or
#:   0.0, keeps it flush with the body.
#:
#: gf180mcu generic (issue #10168): ``PRES.6`` needs 0.28um across the
#: width, and ``PRES.7`` needs 0.22um between SAB and contact. Its whole-unit
#: Pplus covers the body and heads; SAB still ends at the body edge.
#:
#: gf180mcu's high-sheet flavours, as the native runset's ``rule_decks/hres.rb``
#: checks them (open_pdks ``f6eeac7d``; the foundry's own
#: ``draw_ppolyf_u_high_Rs_res`` draws the same stack):
#:
#: - ``contact_space_um``: ``HRES.8``, SAB to contact >= 0.22um, where the
#:   generic flavour uses the same clearance for PRES.7. Measured from the
#:   body edge, so it includes the ``end_extension_um`` into the head.
#: - ``side_extension_um``: ``HRES.9``, SAB overlap of the resistor poly in
#:   width >= 0.28um (over ``SB.9``/``SB.10``'s 0.22um). Still a minimum: the
#:   ``SB.13`` area floor (:func:`_sab_area_side_extension_um`) widens it
#:   further, as for every flavour.
#: - ``end_extension_um``: ``HRES.10``, minimum *and* maximum Pplus overlap of
#:   SAB is 0.1um. The head Pplus ends at the RES_MK edge (``HRES.12a``), so
#:   the SAB is what runs 0.1um into the head; flush with the body it would
#:   leave the head's poly outside the block (``HRES.5``).
_GF180MCU_HRES_SAB_UM: dict[str, Any] = {
    "contact_space_um": 0.32,  # HRES.8 0.22 + end_extension_um 0.1
    "side_extension_um": 0.28,
    "end_extension_um": 0.1,
}
_PDK_RES_FLAVOR_SAB_UM: dict[str, dict[str, dict[str, Any]]] = {
    "gf180mcu": {
        "generic": {"contact_space_um": 0.22, "side_extension_um": 0.28},
        **{flavor: _GF180MCU_HRES_SAB_UM for flavor in ("1k", "2k", "3k")},
    },
}


def _sab_entry(family: str, flavor: str, metal_level: int = 0) -> dict[str, Any] | None:
    """The salicide-block table entry of ``flavor`` on ``family`` --
    :data:`_PDK_RES_SAB_UM` under the flavour's :data:`_PDK_RES_FLAVOR_SAB_UM`
    overrides -- or ``None`` where the request draws no SAB: a family without
    a table, a flavour that does not require the SAB layer, or a
    ``metal_level`` (metal-body) request."""
    from .gen_layer_params import _PDK_RES_FLAVOR_LAYERS

    entry = _PDK_RES_SAB_UM.get(family)
    if entry is None or metal_level:
        return None
    if entry["layer"] not in _PDK_RES_FLAVOR_LAYERS[family].get(flavor, ()):
        return None
    return {**entry, **_PDK_RES_FLAVOR_SAB_UM.get(family, {}).get(flavor, {})}


def _res_sab_end_extension_um(family: str, flavor: str, metal_level: int = 0) -> float:
    """How far (um) ``family``'s salicide block for ``flavor`` runs past the
    body segment's ends into the contacted heads (see
    :data:`_PDK_RES_FLAVOR_SAB_UM`; gf180mcu ``HRES.10``, issue #10214), or
    ``0.0`` where it stays flush with the body."""
    entry = _sab_entry(family, flavor, metal_level)
    return entry.get("end_extension_um", 0.0) if entry else 0.0


def _res_sab_geometry_um(
    family: str,
    flavor: str,
    metal_level: int = 0,
    length_um: float | None = None,
    width_um: float = 0.0,
) -> tuple[float, float]:
    """``(contact_space_um, side_extension_um)`` of the poly-body salicide
    block for ``family`` (see :data:`_PDK_RES_SAB_UM` and the per-flavour
    overrides in :data:`_PDK_RES_FLAVOR_SAB_UM`), or ``(0.0, 0.0)`` for a
    family without one or a ``metal_level`` (metal-body) request.

    Given the body's ``length_um`` (issue #9085), ``side_extension_um`` also
    clears the deck's minimum-area rule on the SAB layer: it is the table's
    minimum or :func:`_sab_area_side_extension_um`, whichever is larger, so
    the ``length_um * (width_um + 2 * side_extension_um)`` SAB of each unit
    passes. Without ``length_um`` it is the table's minimum alone."""
    entry = _sab_entry(family, flavor, metal_level)
    if entry is None:
        return (0.0, 0.0)
    contact_space_um = entry.get("contact_space_um", 0.0)
    side_extension_um = entry["side_extension_um"]
    if length_um:
        side_extension_um = max(
            side_extension_um,
            _sab_area_side_extension_um(family, entry["layer"], length_um, width_um),
        )
    return (contact_space_um, side_extension_um)


def _res_sab_head_len_um(family: str, flavor: str, metal_level: int = 0) -> float:
    """Minimum end-head length (um) that puts each end contact exactly the
    table's ``contact_exact_space_um`` from the salicide block (issue #9799),
    or ``0.0`` for a family without one, a flavour that draws no SAB, or a
    ``metal_level`` (metal-body) request.

    The head is ``cut + 2 * space``: the contact is centred in it, so one
    ``space`` of poly sits between the cut and the body (where the SAB ends)
    and one beyond the cut, which also keeps the poly's far-side contact
    enclosure at ``space``. ``cut`` is the side the cut is finally clamped to
    (:func:`~klayout_tools.gen_layer_params._square_contact_fixed_size_um`). A layer
    with no fixed size leaves nothing to size the head from, so ``0.0``."""
    from .gen_layer_params import _PDK_RES_FLAVOR_LAYERS, _square_contact_fixed_size_um

    entry = _PDK_RES_SAB_UM.get(family)
    if entry is None or metal_level or "contact_exact_space_um" not in entry:
        return 0.0
    if entry["layer"] not in _PDK_RES_FLAVOR_LAYERS[family].get(flavor, ()):
        return 0.0
    cut_um = _square_contact_fixed_size_um(family)
    if cut_um <= 0.0:
        return 0.0
    return round(cut_um + 2 * entry["contact_exact_space_um"], 9)


def _sab_area_side_extension_um(
    family: str, layer: tuple[int, int], length_um: float, width_um: float
) -> float:
    """The per-side SAB extension (um) that makes the salicide block of a
    ``length_um`` by ``width_um`` body clear ``family``'s deck minimum-area
    rule on ``layer`` (issue #9085; gf180mcu ``sab.area.1``, 2um^2), or
    ``0.0`` where the deck declares none.

    The minimum is read from the deck rule, never restated. One manufacturing
    grid step of the SAB layer is added before rounding up to that grid, so
    both SAB edges land on it and the area keeps a margin of at least
    ``length_um * grid`` -- what rounding an off-grid ``width_um`` to the dbu
    can cost at any dbu no finer than the grid."""
    from .gen_layer_params import mfg_grid_um

    area = _deck_min_area_um2(family, layer)
    if area is None:
        return 0.0
    extension_um = max(0.0, (area[1] / length_um - width_um) / 2.0)
    grid_um = mfg_grid_um(family, layer)
    if grid_um <= 0.0:
        return extension_um
    return round(math.ceil((extension_um + grid_um) / grid_um - 1e-9) * grid_um, 9)


def _deck_min_area_um2(family: str, layer: tuple[int, int]) -> tuple[str, float] | None:
    """``(rule id, um^2)`` of the plain ``"area"`` rule in ``family``'s curated
    deck with the largest minimum on ``layer`` (issue #9085), or ``None`` when
    the deck declares none (or ``family`` has no registered deck)."""
    from .decks import UnknownDeckError, get_deck, get_nominal_dbu

    try:
        rules = get_deck(family)
        nominal_dbu_um = get_nominal_dbu(family)
    except UnknownDeckError:
        return None
    mins = [
        (rule.id, round(rule.area_min_dbu2 * nominal_dbu_um**2, 9))
        for rule in rules
        if rule.check == "area"
        and rule.layer == layer
        and rule.other_layer is None
        and rule.derived_layer is None
        and rule.area_min_dbu2 is not None
    ]
    return max(mins, key=lambda m: m[1]) if mins else None
