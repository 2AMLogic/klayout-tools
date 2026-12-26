"""Pass 3's ground-capacitance arithmetic for ``--parasitics``, moved verbatim
out of :mod:`klayout_tools.extract_parasitics` (which is under a file-size
ratchet) when issue #11236 extended its net-inclusion test."""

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
) -> tuple[float, float, dict[int, float]]:
    """Pass 3's capacitance arithmetic for one net, as ``(raw_c_ff, c_ff,
    metal_c_ff)``.

    ``raw_c_ff`` is the net's pre-coupling ground capacitance -- every
    role's full area *and* perimeter term, no coupling deduction -- the
    net-inclusion test :func:`_build_ground_entries` applies. ``c_ff`` is
    the same with the coupling deduction applied to the metal-level *area*
    terms only (perimeter/fringe and every non-metal role are untouched by
    coupling). ``metal_c_ff[i]`` is each metal level's *effective*
    (post-coupling-deduction) capacitance contribution -- exactly the term
    folded into ``c_ff`` -- handed back purely so the ``by_layer[]``
    breakdown (:func:`_build_net_by_layer`) reports the same number the
    net's scalar total was actually built from (issue #1701), rather than
    re-deriving it from the raw (pre-deduction) area a second time."""
    raw_c_ff = state.base_c_ff.get(net, 0.0)
    c_ff = raw_c_ff
    metal_c_ff: dict[int, float] = {}
    for i in range(state.num_metals):
        layer_rc = parasitics_deck.metals[i]
        if layer_rc is None:
            continue
        area_um2 = state.net_metal_area_um2.get((net, i))
        if area_um2 is None:
            continue
        perim_um = state.net_metal_perim_um[(net, i)]
        raw_c_ff += (
            area_um2 * layer_rc.cap_area_ff_um2 + perim_um * layer_rc.cap_perim_ff_um
        )
        deduction = deduction_um2.get((net, i), 0.0)
        effective_area_um2 = max(0.0, area_um2 - deduction)
        metal_c = (
            effective_area_um2 * layer_rc.cap_area_ff_um2
            + perim_um * layer_rc.cap_perim_ff_um
        )
        c_ff += metal_c
        metal_c_ff[i] = metal_c
    return raw_c_ff, c_ff, metal_c_ff
