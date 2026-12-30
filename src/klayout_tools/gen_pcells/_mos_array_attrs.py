"""Typing-only attribute declarations for the ``mos_array`` PCell (issue #8418).

Split out of ``mos_array.py`` to keep that file under the per-file size
ratchet. :class:`_MosArrayAttrs` annotates the PCell params the harness and
``self.param(...)`` install dynamically, so ``mypy`` checks their real types
and still rejects misspelled attributes (there is deliberately no
``__getattr__`` fallback). At runtime the name is just
:class:`~klayout_tools.gen_pcells._common_params.DynamicPCellAttrs`, so
nothing about the PCell class or its registration changes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._common_params import DynamicPCellAttrs

if TYPE_CHECKING:
    import klayout.db as kdb

    class _MosArrayAttrs(DynamicPCellAttrs):
        active_layer: kdb.LayerInfo
        add_guard_ring: bool
        bottom_endcap_um: float
        cols: int
        contact_fixed_size_um: float
        contact_gate_offset_um: float
        contact_layer: kdb.LayerInfo
        device_well_enclosure_um: float
        dogbone_terminals: bool
        dummy: int
        dummy_layer: kdb.LayerInfo
        dummy_marker: bool
        dummy_present: bool
        dummy_rows: int
        finger_topology: str
        fingers: int
        flavor: str
        gate_contact: bool
        gate_contacts: str
        gate_pad_clearance_um: float
        interior_channel_um: float
        l_um: float
        metal_label_layer: kdb.LayerInfo
        metal_label_present: bool
        metal_layer: kdb.LayerInfo
        mfg_grid_um: float
        mirror: bool
        npc_layer: kdb.LayerInfo
        npc_margin_um: float
        npc_min_space_um: float
        npc_present: bool
        pitch_x_um: float
        pitch_y_um: float
        poly_layer: kdb.LayerInfo
        ring_gap_offset_um: float
        ring_gap_side: str
        ring_gap_um: float
        ring_padding_um: float
        rows: int
        sd_implant_layer: kdb.LayerInfo
        sd_implant_margin_um: float
        sd_implant_min_space_um: float
        sd_implant_present: bool
        share_sd: bool
        tap_layer: kdb.LayerInfo
        tap_poly_space_um: float
        gap_contact_enclosure_um: float
        tap_pad_um: float
        top_endcap_um: float
        topology: str
        voltage_flavor_extra_mark_layer: kdb.LayerInfo
        voltage_flavor_extra_mark_present: bool
        voltage_flavor_mark_layer: kdb.LayerInfo
        voltage_flavor_mark_margin_um: float
        voltage_flavor_mark_present: bool
        w_um: float
        well_layer: kdb.LayerInfo
        well_present: bool
        well_tap_implant_layer: kdb.LayerInfo
        well_tap_implant_present: bool

else:
    _MosArrayAttrs = DynamicPCellAttrs
