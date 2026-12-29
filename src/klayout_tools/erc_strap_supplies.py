"""Which special net's strap is on the supply it names (issue #11569).

:mod:`~klayout_tools.place_and_route_def_continuity` follows one DEF net's own
routing, so it cannot see a connection through geometry the DEF does not draw:
a standard cell's rail can join a strap recorded as ``VPWR`` to ground. This
module asks the whole committed stream instead, with ``klt erc``'s own
labelled connectivity over the ``stackup``/``vias``/``devices`` of the ERC
spec, the one ``klt signoff`` requires the cited ``erc`` report to have run.
"""

from __future__ import annotations

from typing import Any

from ._devices import conductor_role_layers, device_body_cuts
from .erc_ties import match_net_clusters


def _alias_groups(nets: list[dict[str, Any]]) -> dict[str, frozenset[str]]:
    """Each declared name with every name it is one net with: the transitive
    closure of ``same_net_as``."""
    groups = {net["name"]: frozenset({net["name"]}) for net in nets}
    for net in nets:
        other = net["same_net_as"]
        if other in groups:
            merged = groups[net["name"]] | groups[other]
            groups.update(dict.fromkeys(merged, merged))
    return groups


def supply_bound_nets(
    spec_path: str, layout: Any, top_cell: Any, straps: dict[str, dict[str, Any]]
) -> list[str]:
    """The nets of ``straps`` with a strap on the conductor labelled with
    their own name or a ``same_net_as`` alias.

    ``straps`` maps a special net to its verified strap runs on the committed
    stream, by GDS ``"layer/datatype"`` in ``layout``'s dbu. A conductor that
    is also labelled with another, unaliased supply binds neither. Raises
    :class:`~klayout_tools.erc_errors.ErcError` for a bad spec.
    """
    # Deferred: importing this module must not load the ``erc`` orchestrator.
    from .erc import _extract_connectivity, _parse_erc_spec

    parsed = _parse_erc_spec(spec_path)
    stackup, vias, nets, devices = parsed[1], parsed[3], parsed[4], parsed[7]
    cuts, _ = device_body_cuts(
        layout,
        top_cell,
        devices,
        conductor_role_layers(stackup, vias),
        verb="klt place-and-route",
    )
    l2n, circuit, layer_index, _ = _extract_connectivity(
        layout, top_cell, stackup, vias, [], cuts, verb=None, allow_empty=True
    )

    groups = _alias_groups(nets)
    supplies = {net["name"] for net in nets if net["kind"] == "supply"}
    labelled = {
        name: {net.cluster_id: net for net in match_net_clusters(circuit, name)}
        for name in groups
    }

    def on_own_supply(name: str) -> bool:
        group = groups.get(name, frozenset())
        if not group & supplies:
            return False
        foreign = {cluster for other in supplies - group for cluster in labelled[other]}
        own = [
            net
            for alias in group
            for cluster, net in labelled[alias].items()
            if cluster not in foreign
        ]
        return any(
            f"{entry['layer'][0]}/{entry['layer'][1]}" == gds_layer
            and (l2n.polygons_of_net(net, layer_index[entry["name"]]) & run).area() > 0
            for gds_layer, run in straps[name].items()
            for entry in stackup
            for net in own
        )

    return [name for name in straps if on_own_supply(name)]
