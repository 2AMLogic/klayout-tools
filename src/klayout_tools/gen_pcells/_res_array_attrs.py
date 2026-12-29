"""Static types for the resistor array parameters installed by KLayout, and
the declaration of its generated requires-mask slots."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._common_params import DynamicPCellAttrs

if TYPE_CHECKING:
    import klayout.db as kdb

    class _ResArrayAttrs(DynamicPCellAttrs):
        contact_fixed_size_um: float
        contact_layer: kdb.LayerInfo
        dummy: int
        dummy_layer: kdb.LayerInfo
        dummy_present: bool
        end_contact_h_um: float
        end_contact_w_um: float
        flavor: str
        length_um: float
        metal_layer: kdb.LayerInfo
        metal_level: int
        metal_res_landing_grid_um: float
        metal_res_landing_min_um: float
        metal_res_via_enclosure_min_um: float
        metal_res_via_min_w_um: float
        metal_res_via_space_min_um: float
        mfg_grid_um: float
        npc_layer: kdb.LayerInfo
        npc_margin_um: float
        npc_min_space_um: float
        npc_present: bool
        num: int
        poly_layer: kdb.LayerInfo
        res_contact_space_um: float
        res_head_len_um: float
        res_mark_layer: kdb.LayerInfo
        res_mark_present: bool
        res_poly_heads_only: bool
        res_poly_min_space_um: float
        res_run_grid_um: float
        rows: int
        runs: int
        series: bool
        spacing_um: float
        width_um: float

else:
    _ResArrayAttrs = DynamicPCellAttrs


def declare_res_flavor_params(pcell: Any, kdb: Any, slots: int) -> None:
    """Declare ``res_array``'s ``slots`` ``res_flavor_<i>_*`` requires-mask
    slots (issue #1451). A KLayout PCell's parameter list is fixed at
    declaration time, so the count comes from ``_MAX_RES_FLAVOR_LAYERS``
    rather than the per-request flavour; a narrower flavour simply leaves its
    tail slots absent. Before #1451 these were two fixed
    ``res_implant``/``res_block`` slots, which could not express sg13g2's
    three-mask ``rppd`` / four-mask ``rhigh`` classes.

    Each slot carries its mask's placement, resolved per request by
    ``_resistor_layer_params`` and drawn by
    :func:`~klayout_tools.gen_res_head._res_flavor_mask_boxes_um`: over the
    body segment alone, over the contacted heads, or over the whole unit, and
    how far it runs past that box across and along the body axis.
    """
    for i in range(slots):
        pcell.param(
            f"res_flavor_{i}_layer",
            pcell.TypeLayer,
            f"Flavour requires-mask #{i} (implant / precision-resistor "
            "/ salicide-block layer, e.g. gf180mcu's Pplus or SAB) "
            "drawn over the body segment for device recognition "
            f"(only used when res_flavor_{i}_present)",
            default=kdb.LayerInfo(0, 0),
            hidden=True,
        )
        pcell.param(
            f"res_flavor_{i}_present",
            pcell.TypeBoolean,
            f"Whether res_flavor_{i}_layer is a real, DRC-checked "
            "layer the resolved PDK's requested flavour requires",
            default=False,
            hidden=True,
        )
        # Issue #2449: > 0.0 draws this mask over the whole unit
        # (body + end heads) at this enclosure instead of the
        # body-only marker box -- see gen_res_head._res_flavor_mask_box_um.
        pcell.param(
            f"res_flavor_{i}_head_enclosure_um",
            pcell.TypeDouble,
            f"Enclosure (um) of the whole unit (end heads included) by "
            f"res_flavor_{i}_layer -- 0.0 covers the body segment only",
            default=0.0,
            hidden=True,
        )
        # Issue #10214: > 0.0 draws this mask over the two contacted
        # end heads only, at this enclosure -- see
        # gen_res_head._res_head_implant_boxes_um.
        pcell.param(
            f"res_flavor_{i}_head_implant_um",
            pcell.TypeDouble,
            f"Enclosure (um) of each contacted end head by res_flavor_{i}_layer, "
            "drawn over the two end heads only -- 0.0 draws neither",
            default=0.0,
            hidden=True,
        )
        # Issue #3000: > 0.0 grows this mask across the body axis,
        # beyond the poly body (gf180mcu SAB, SB.9/SB.10).
        pcell.param(
            f"res_flavor_{i}_side_extension_um",
            pcell.TypeDouble,
            f"Extension (um) of res_flavor_{i}_layer past the body "
            "edges across the current-flow axis -- 0.0 matches the body",
            default=0.0,
            hidden=True,
        )
        # Issue #10214: > 0.0 grows this mask along the body axis into
        # the end heads (gf180mcu high-sheet SAB, HRES.10).
        pcell.param(
            f"res_flavor_{i}_end_extension_um",
            pcell.TypeDouble,
            f"Extension (um) of res_flavor_{i}_layer past the body "
            "segment's ends along the current-flow axis -- 0.0 matches the body",
            default=0.0,
            hidden=True,
        )
