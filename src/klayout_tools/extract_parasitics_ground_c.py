"""Post-coupling ground capacitance for the parasitic net report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .decks import ParasiticsDeck

if TYPE_CHECKING:
    import klayout.db as kdb

    from .extract_parasitics import _GroundMeasurements


def _finalize_net_ground_c(
    net: kdb.Net,
    parasitics_deck: ParasiticsDeck,
    state: _GroundMeasurements,
    deduction_um2: Mapping[tuple[kdb.Net, int], float],
) -> tuple[float, dict[int, float]]:
    """Apply overlap deductions to metal area and return the net total and the
    per-metal contributions used in its ``by_layer`` breakdown."""
    c_ff = state.base_c_ff[net]
    metal_c_ff: dict[int, float] = {}
    for i in range(state.num_metals):
        layer_rc = parasitics_deck.metals[i]
        if layer_rc is None:
            continue
        area_um2 = state.net_metal_area_um2.get((net, i))
        if area_um2 is None:
            continue
        perim_um = state.net_metal_perim_um[(net, i)]
        deduction = deduction_um2.get((net, i), 0.0)
        effective_area_um2 = max(0.0, area_um2 - deduction)
        metal_c = (
            effective_area_um2 * layer_rc.cap_area_ff_um2
            + perim_um * layer_rc.cap_perim_ff_um
        )
        c_ff += metal_c
        metal_c_ff[i] = metal_c
    return c_ff, metal_c_ff
