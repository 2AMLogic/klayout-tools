"""Locate electrically identified foreign port metal inside an endpoint block."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from functools import cache
from typing import TYPE_CHECKING, Any

import klayout.db as kdb

from ._unionfind import UnionFind
from .gen_compose_base import _ORIENTATION_KDB_ARGS, _port_has_geometry

if TYPE_CHECKING:
    from .gen_compose_port_access import LabelNets

PortLocations = dict[tuple[int, int], list[tuple[str, float, float]]]

#: Contact on one endpoint block; the drop identifies a ladder's landing site.
LabelMetal = Callable[[tuple[int, int], float, Any, dict | None], "str | None"]


class EndpointBlocks:
    """What a pad of one net must clear on each block hosting its pins.

    ``ports`` (issue #7666): the other nets' declared ports, by block and
    layer. ``label_metal`` checks the extracted connectivity at label-derived
    landing sites, including blocks that also have hand-declared pins (#8716).
    """

    def __init__(
        self, ports: dict[str, PortLocations], label_metal: dict[str, LabelMetal]
    ):
        self.ports = ports
        self.label_metal = label_metal


def _port_locations(block: dict, names: set[str], offset: dict) -> PortLocations:
    locations: PortLocations = defaultdict(list)
    for name in sorted(names):
        port = block["ports"].get(name)
        if _port_has_geometry(port):
            layer = port["layer"]
            locations[layer["layer"], layer["datatype"]].append(
                (name, port["x_um"] + offset["x"], port["y_um"] + offset["y"])
            )
    return locations


def endpoint_pad_ports(
    connectivity: list[dict[str, Any]], blocks: dict, offsets: dict
) -> list[EndpointBlocks]:
    """Index other nets' access points by endpoint block and GDS layer.

    A shared block/port joins connectivity entries into one electrical net.
    Use the complete request so another net's port is visible before routing it.
    Port coordinates in normalized blocks already include their orientation.
    """
    nets = UnionFind()
    pins_by_block: dict[str, set[str]] = defaultdict(set)
    for index, entry in enumerate(connectivity):
        for pin in entry["pins"]:
            block, name = pin["block"], pin["port"]
            nets.union(index, (block, name))
            pins_by_block[block].add(name)

    result = []
    for index, entry in enumerate(connectivity):
        own_net = nets.find(index)
        endpoints: dict[str, PortLocations] = {}
        label_metal: dict[str, LabelMetal] = {}
        for block in {pin["block"] for pin in entry["pins"]}:
            names = pins_by_block[block]
            own = {name for name in names if nets.find((block, name)) == own_net}
            endpoints[block] = _port_locations(
                blocks[block], names - own, offsets[block]
            )
            fetch = _label_metal_fetch(
                entry["net"], block, blocks[block], offsets[block], own
            )
            if fetch is not None:
                label_metal[block] = fetch
        result.append(EndpointBlocks(endpoints, label_metal))
    return result


def contacted_port(
    metal: kdb.Region, dbu: float, ports: list[tuple[str, float, float]]
) -> str | None:
    """Name the foreign port anchoring one of the merged polygons hit by the pad."""
    for name, x, y in ports:
        point = kdb.Point(round(x / dbu), round(y / dbu))
        if any(polygon.inside(point) for polygon in metal.each()):
            return name
    return None


def _label_metal_fetch(
    net_label: str,
    block_id: str,
    block: dict[str, Any],
    offset: dict,
    own: set[str],
) -> LabelMetal | None:
    """Check pad contact against the writer-grid extraction in the macro's frame."""
    label_nets: LabelNets | None = block.get("label_nets")
    if label_nets is None:
        return None
    derived = own.intersection(label_nets.ports)
    if not derived:
        return None
    ports = block["ports"]
    # A manual pin has no extracted component to exclude. On mixed blocks
    # apply the check to ladders at the derived sites, including a coincident
    # pin, without assigning metal to an independent manual landing.
    mixed = len(derived) != len(own)

    @cache
    def derived_sites(dbu):
        return {
            kdb.Point(
                round((ports[name]["x_um"] + offset["x"]) / dbu),
                round((ports[name]["y_um"] + offset["y"]) / dbu),
            )
            for name in derived
        }

    declared = _port_locations(
        block, ports.keys() - label_nets.ports.keys() - own, offset
    )

    @cache
    def on_layer(pad_layer, dbu):
        grid = label_nets.on_grid(dbu, block["gds_path"])
        rot, mirror = _ORIENTATION_KDB_ARGS[block.get("orientation", "none")]
        placement = kdb.Trans(
            rot, mirror, round(offset["x"] / dbu), round(offset["y"] / dbu)
        )
        return grid, grid.foreign_metal(derived, pad_layer), placement

    def fetch(pad_layer, dbu, pad_region, drop):
        if mixed and (
            drop is None
            or drop["block_id"] != block_id
            or pad_region.bbox().center() not in derived_sites(dbu)
        ):
            return None
        grid, foreign, placement = on_layer(pad_layer, dbu)
        hit = foreign.interacting(pad_region.transformed(placement.inverted()))
        if hit.is_empty():
            return None
        port = grid.contacted_label(hit, pad_layer)
        if port is None and pad_layer in declared:
            port = contacted_port(hit.transformed(placement), dbu, declared[pad_layer])
        where = (
            f"port '{block_id}.{port}' on its endpoint block"
            if port
            else f"metal on endpoint block '{block_id}'"
        )
        return (
            f"pad on layer {pad_layer} of net '{net_label}' touches foreign {where} "
            f"-- metal the extracted connectivity keeps outside '{net_label}', so "
            "`klt extract` reads one node where 'routed' says two (issue #8716). "
            "Give this port a ports_from_labels access search to relocate the "
            "landing, or route on another plane."
        )

    return fetch
