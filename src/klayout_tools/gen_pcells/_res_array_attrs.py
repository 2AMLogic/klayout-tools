"""Static types for the resistor array parameters installed by KLayout."""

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
        num: int
        poly_layer: kdb.LayerInfo
        res_contact_space_um: Any
        res_head_len_um: Any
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
