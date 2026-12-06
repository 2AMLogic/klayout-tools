"""Salicide-block (SAB) geometry for ``res_array``'s poly body.

Sibling of :mod:`klayout_tools.gen_layer_params` in the oversized-module split
series (#1875, #3722, #5704, #8363), split out while landing issue #9085 so
the SAB minimum-area rule fits the per-file size ratchet. It holds the
per-family SAB table and its resolver, moved here from ``gen_layer_params``
(which re-imports both), plus what #9085 adds: the side extension that keeps
each unit's SAB over the deck's minimum area. Like
:mod:`gen_layer_params_checks`, the resolver reads the flavour tables and the
manufacturing-grid lookup it needs from ``gen_layer_params`` lazily, inside
the function. This module imports nothing from ``gen``.
"""

from __future__ import annotations

import math
from typing import Any

#: gf180mcu salicide-block (SAB) geometry for ``res_array``'s poly body (issue
#: #3000), keyed by family. The runset's ``sab.drc`` constrains an unsalicided
#: poly resistor in two directions the body-only marker box violated:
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
#:
#: Values are from the open GF180MCU DRM / ``sab.drc`` (SB.4: 0.15um,
#: SB.9/SB.10: 0.22um). A family absent here draws the body-only SAB.
_PDK_RES_SAB_UM: dict[str, dict[str, Any]] = {
    "gf180mcu": {
        "layer": (49, 0),
        "contact_space_um": 0.15,
        "side_extension_um": 0.22,
    },
}


def _res_sab_geometry_um(
    family: str,
    flavor: str,
    metal_level: int = 0,
    length_um: float | None = None,
    width_um: float = 0.0,
) -> tuple[float, float]:
    """``(contact_space_um, side_extension_um)`` of the poly-body salicide
    block for ``family`` (see :data:`_PDK_RES_SAB_UM`), or ``(0.0, 0.0)`` for
    a family without one or a ``metal_level`` (metal-body) request.

    Given the body's ``length_um`` (issue #9085), ``side_extension_um`` also
    clears the deck's minimum-area rule on the SAB layer: it is the table's
    minimum or :func:`_sab_area_side_extension_um`, whichever is larger, so
    the ``length_um * (width_um + 2 * side_extension_um)`` SAB of each unit
    passes. Without ``length_um`` it is the table's minimum alone."""
    from .gen_layer_params import _PDK_RES_FLAVOR_LAYERS

    entry = _PDK_RES_SAB_UM.get(family)
    if entry is None or metal_level:
        return (0.0, 0.0)
    if entry["layer"] not in _PDK_RES_FLAVOR_LAYERS[family].get(flavor, ()):
        return (0.0, 0.0)
    side_extension_um = entry["side_extension_um"]
    if length_um:
        side_extension_um = max(
            side_extension_um,
            _sab_area_side_extension_um(family, entry["layer"], length_um, width_um),
        )
    return (entry["contact_space_um"], side_extension_um)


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
