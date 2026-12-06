"""Salicide-block (SAB) geometry for ``res_array``'s poly body.

Sibling of :mod:`klayout_tools.gen_layer_params` in the oversized-module split
series (#1875, #3722, #5704, #8363), split out while landing issue #9085 so
the SAB minimum-area rule fits the per-file size ratchet. It holds the
per-family SAB table and its resolver, moved here from ``gen_layer_params``
(which re-imports both). Like :mod:`gen_layer_params_checks`, the resolver
reads the flavour table it needs from ``gen_layer_params`` lazily, inside the
function. This module imports nothing from ``gen``.
"""

from __future__ import annotations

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
    family: str, flavor: str, metal_level: int = 0
) -> tuple[float, float]:
    """``(contact_space_um, side_extension_um)`` of the poly-body salicide
    block for ``family`` (see :data:`_PDK_RES_SAB_UM`), or ``(0.0, 0.0)`` for
    a family without one or a ``metal_level`` (metal-body) request."""
    from .gen_layer_params import _PDK_RES_FLAVOR_LAYERS

    entry = _PDK_RES_SAB_UM.get(family)
    if entry is None or metal_level:
        return (0.0, 0.0)
    if entry["layer"] not in _PDK_RES_FLAVOR_LAYERS[family].get(flavor, ()):
        return (0.0, 0.0)
    return (entry["contact_space_um"], entry["side_extension_um"])
