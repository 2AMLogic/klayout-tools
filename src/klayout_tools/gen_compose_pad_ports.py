"""Locate electrically identified foreign port metal inside an endpoint block."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import klayout.db as kdb

from ._unionfind import UnionFind
from .gen_compose_base import _ORIENTATION_KDB_ARGS, _port_has_geometry
from .gen_compose_dbu import _integer_ratio, dbu_matches

if TYPE_CHECKING:
    from .gen_compose_port_access import LabelNets

PortLocations = dict[tuple[int, int], list[tuple[str, float, float]]]

#: ``(pad_layer, dbu, pad_region) -> reason | None`` against one endpoint
#: block's foreign metal, for a net whose pads are checked there (#8716).
LabelMetal = Callable[[tuple[int, int], float, Any], "str | None"]


class EndpointBlocks:
    """What a pad of one net must clear on each block hosting its pins.

    ``ports`` (issue #7666): the other nets' declared ports, by block and
    layer. ``label_metal`` (issue #8716): per block whose own ports of this
    net are all ``ports_from_labels``-derived, the :data:`LabelMetal` lookup
    against the metal the block's extracted connectivity keeps outside this
    net. A hand-declared port has no extracted net to exclude, so there the
    lookup is absent and unlabelled components still establish no ownership.
    """

    def __init__(
        self, ports: dict[str, PortLocations], label_metal: dict[str, LabelMetal]
    ):
        self.ports = ports
        self.label_metal = label_metal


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
            own: list[str] = []
            foreign: PortLocations = defaultdict(list)
            for name in sorted(pins_by_block[block]):
                if nets.find((block, name)) == own_net:
                    own.append(name)
                    continue
                port = blocks[block]["ports"].get(name)
                if not _port_has_geometry(port):
                    continue
                layer = port["layer"]
                foreign[layer["layer"], layer["datatype"]].append(
                    (
                        name,
                        port["x_um"] + offsets[block]["x"],
                        port["y_um"] + offsets[block]["y"],
                    )
                )
            endpoints[block] = foreign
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


def _composed_frame(
    region: Any, src_dbu: float, dbu: float, block: dict, offset: dict
) -> Any:
    """A region of a block's own cell, placed as the writer places the block.

    Rescaled from ``src_dbu`` onto ``dbu`` by the exact integer ratio
    :func:`reconcile_block_dbu` uses, then oriented and translated like
    :func:`read_block_layer_geometry`, so a pad compared against it meets the
    same geometry the composed GDS carries. ``None`` when the two dbus admit
    no such ratio (the writer rejects that block).
    """
    if region.is_empty():
        return region
    if not dbu_matches(src_dbu, dbu):
        coarse, fine = max(src_dbu, dbu), min(src_dbu, dbu)
        ratio = _integer_ratio(coarse, fine)
        if ratio is None:
            return None
        scale = float(ratio) if src_dbu > dbu else 1.0 / ratio
        region = region.transformed(kdb.ICplxTrans(scale))
    rot, mirrx = _ORIENTATION_KDB_ARGS[block.get("orientation", "none")]
    return region.transformed(
        kdb.Trans(rot, mirrx, round(offset["x"] / dbu), round(offset["y"] / dbu))
    )


def _label_metal_fetch(
    net_label: str,
    block_id: str,
    block: dict[str, Any],
    offset: dict,
    own: list[str],
) -> LabelMetal | None:
    """The :data:`LabelMetal` lookup for one endpoint block of ``net_label``,
    or ``None`` where it cannot apply: the block's ports did not come from
    ``ports_from_labels``, or one of this net's own ports on it is
    hand-declared.

    A default landing sits at the label and draws a pad on every plane of its
    ladder. Only the block's extracted connectivity says whether the metal a
    pad meets already belongs to the port's net, so the pad is rejected on
    contact (:func:`contacted_port`'s polygon test, after the
    ``kdb.Region.interacting`` share-a-point predicate) with anything the
    extraction keeps outside ``own`` -- the same subtraction the access
    search's obstacles make, with a labelled component named in the reason
    even when the request routes nothing to it. Foreign metal is computed
    once per ``(pad_layer, dbu)`` and placed in the composed frame on the
    writer's grid.
    """
    label_nets: LabelNets | None = block.get("label_nets")
    if label_nets is None or any(name not in label_nets.ports for name in own):
        return None
    ports = block["ports"]
    cache: dict[tuple[tuple[int, int], float], tuple[Any, PortLocations]] = {}

    def fetch(pad_layer, dbu, pad_region):
        if (pad_layer, dbu) not in cache:
            foreign = _composed_frame(
                label_nets.foreign_metal(own, pad_layer),
                label_nets.dbu,
                dbu,
                block,
                offset,
            )
            if foreign is None:
                return None
            cache[pad_layer, dbu] = (
                foreign,
                [
                    (name, port["x_um"] + offset["x"], port["y_um"] + offset["y"])
                    for name, port in sorted(ports.items())
                    if name not in own
                    and _port_has_geometry(port)
                    and (port["layer"]["layer"], port["layer"]["datatype"]) == pad_layer
                ],
            )
        foreign, named = cache[pad_layer, dbu]
        hit = foreign.interacting(pad_region)
        if hit.is_empty():
            return None
        port = contacted_port(hit, dbu, named)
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
