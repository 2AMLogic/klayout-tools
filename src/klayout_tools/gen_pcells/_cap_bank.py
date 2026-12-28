"""The separate-plate bank's hidden PCell declarations and produce step
(issue #8882).

The ``cap_array`` factory declares the bank's harness-computed floors and
draws :func:`~klayout_tools.gen_cap_bank.cap_bank_layout` through these
helpers, the way ``_common_params.py`` shares plumbing declarations.
``klayout.db`` is only touched through the PCell object itself, so importing
``klayout_tools.gen`` never pays its load cost.
"""

from __future__ import annotations

from typing import Any

from klayout_tools.gen_cap_bank import _CAP_BANK_PCELL_KEYS


def declare_cap_bank_params(pcell: Any) -> None:
    """Declare the separate-plate bank's hidden geometry params (issue
    #8882), harness-computed by ``_cap_array_layer_params`` from the
    resolved PDK variant and never request-facing."""
    pcell.param(
        "cap_bank_present",
        pcell.TypeBoolean,
        "Whether the resolved PDK variant draws the separate-plate bank for "
        "connect='parallel'",
        default=False,
        hidden=True,
    )
    descriptions = (
        ("cap_bank_metal_min_w_um", "Landing-metal minimum width (um)"),
        ("cap_bank_metal_space_um", "Landing-metal minimum spacing (um)"),
        (
            "cap_bank_plate_enclose_via_um",
            "Bottom-plate minimum enclosure of its contact via (um)",
        ),
    )
    for key, description in descriptions:
        pcell.param(
            key,
            pcell.TypeDouble,
            "Separate-plate bank: " + description,
            default=0.0,
            hidden=True,
        )


def cap_bank_pcell_geometry(pcell: Any) -> dict[str, float] | None:
    """:func:`cap_bank_geometry`'s floors as read back off a PCell, or
    ``None`` when the resolved variant draws no bank."""
    if not pcell.cap_bank_present:
        return None
    return {key: getattr(pcell, key) for key in _CAP_BANK_PCELL_KEYS}


def produce_cap_bank(pcell: Any, bank: dict[str, Any], top_requires: list) -> None:
    """Draw :func:`cap_bank_layout`'s boxes in absolute coordinates: both
    via sets on the family's top-plate via layer and both ``Metal5``
    networks on its landing metal, plus every recognition mask over each
    ``FuseTop`` plate."""
    from klayout_tools.gen import _insert_boxes

    via_layer = pcell.layout.layer(pcell.cap_top_via_layer)
    metal_layer = pcell.layout.layer(pcell.cap_top_via_metal_layer)
    layers = {
        "bottom_plate": pcell.layout.layer(pcell.cap_bottom_plate_layer),
        "top_plate": pcell.layout.layer(pcell.cap_top_plate_layer),
        "top_via": via_layer,
        "top_via_metal": metal_layer,
        "bottom_via": via_layer,
        "bottom_via_metal": metal_layer,
    }
    boxes = bank["boxes_um"]
    for key, layer_index in layers.items():
        _insert_boxes(pcell.cell, layer_index, pcell.layout.dbu, boxes[key])
    for layer_param in top_requires:
        _insert_boxes(
            pcell.cell,
            pcell.layout.layer(layer_param),
            pcell.layout.dbu,
            boxes["top_plate"],
        )
