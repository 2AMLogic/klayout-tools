"""Per-net coupling report rows, including coupled substrate references."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .extract_base import spice_safe_net_name

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .extract_parasitics_emit import EmitContext


def coupled_by_net(
    coupled_pairs: list[dict[str, Any]],
) -> dict[int, list[dict[str, Any]]]:
    """The per-net ``coupled[]`` view of ``coupled_pairs`` (issue #760). Each
    pair is listed under both of its nets, keyed by ``net_id`` so that two
    nets sharing a label each list only their own pairs (issue #9516), and
    each net's counterparts are sorted by ``(name, net_id)`` before escaping
    their names (issue #1162). A pair the cross-layer pass fed (issue #11237)
    also carries its ``cross_layer_pairs``, and one the poly passes fed (issue
    #12312) its ``poly_pairs``; no other entry does."""
    pairs_by_net: dict[int, list[dict[str, Any]]] = {}
    for pair in coupled_pairs:
        for this_id, other_id, other_name in (
            (pair["net_a_id"], pair["net_b_id"], pair["net_b"]),
            (pair["net_b_id"], pair["net_a_id"], pair["net_a"]),
        ):
            pairs_by_net.setdefault(this_id, []).append(
                {
                    "net": other_name,
                    # Additive field (issue #9516): the counterpart's own
                    # `net_id`, which tells same-labelled islands apart.
                    "net_id": other_id,
                    "capacitance_ff": pair["capacitance_ff"],
                    "levels": pair["levels"],
                    # Additive field (issue #976): same-layer levels that
                    # contributed lateral coupling to this pair. Always `[]`
                    # unless `--critical-net` named one side of the pair.
                    "lateral_levels": pair["lateral_levels"],
                    # Additive fields (issues #11237, #12312): only where fed.
                    **{
                        key: pair[key]
                        for key in ("cross_layer_pairs", "poly_pairs")
                        if key in pair
                    },
                }
            )
    for entries in pairs_by_net.values():
        entries.sort(key=lambda entry: (entry["net"], entry["net_id"]))
        for entry in entries:
            entry["net"] = spice_safe_net_name(entry["net"])
    return pairs_by_net


def coupling_reference_rows(
    ctx: EmitContext,
    measured_hubs: Mapping[int, Any],
    nets_by_id: Mapping[int, Any],
    coupled_by_net: Mapping[int, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Give coupled substrate references a report hub at their original node."""
    rows = []
    for net_id in sorted(coupled_by_net.keys() - measured_hubs.keys()):
        net = nets_by_id.get(net_id)
        if net is None:
            continue
        name = spice_safe_net_name(ctx.identity_name(net))
        ctx.integ.add_net(net_id, name, "lumped", (), 0.0)
        rows.append(
            {
                "net": name,
                "net_id": net_id,
                "hub_net": name,
                "rc_model": "lumped",
                "resistance_ohm": 0.0,
                "capacitance_ff": 0.0,
                "inductance_nh": 0.0,
                "by_layer": [],
                "resistance_ohm_top_cell": None,
                "capacitance_ff_top_cell": None,
                "cut_landings": [],
                "unlisted_cut_count": 0,
                "terminals": [],
                "segments": [],
                "pin_order": None,
                "coupled": coupled_by_net[net_id],
            }
        )
    return rows
