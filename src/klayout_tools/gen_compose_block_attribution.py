"""Whose metal is a block polygon a route meets? (issues #9620, #9628).

:func:`~.gen_compose_net_contact.block_metal_contact_warnings` asks, for each
polygon of a ``generator_report`` block's merged metal that a leg touches or
overlaps, which net owns it. A block names its nets in two places and this
module reads both, each as a *probe* -- a box a dbu either side of a point in
the composed frame, tagged with the net it names:

* its reported ``ports[]``: each names a layer, a position and, optionally, a
  ``net`` (#9620);
* the text labels in its own stream on the label layer paired with the route's
  metal layer (#9628) -- the labels ``klt extract`` reads a net from. A nested
  composition's *internal* nets (routes it drew that were never promoted to a
  ``pins[]`` entry) are named only there, and no port reports them.

A polygon a probe lies on takes that probe's net. A polygon none lies on is
anonymous -- unreported dummy metal -- and raises nothing. A label carries no
port name, so its probe is tagged ``None`` where a port's is tagged by name.

Split out of ``gen_compose_net_contact.py``, which sits at the per-file
size-ratchet limit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from functools import cache
from typing import Any

from .gen_compose_base import _port_has_geometry

_Layer = tuple[int, int]
_PinSet = frozenset[tuple[str, str]]
#: ``(port name -- ``None`` for a text label, the port or ``{"net": text}``, probe)``.
_Probe = tuple[str | None, dict[str, Any], Any]


def _probe_at(x: int, y: int) -> Any:
    import klayout.db as kdb

    return kdb.Region(kdb.Box(x - 1, y - 1, x + 1, y + 1))


def _port_probes(
    block: Mapping[str, Any], offset_um: Mapping[str, float], layer: _Layer, dbu: float
) -> list[_Probe]:
    """A probe for each port of ``block`` drawn on ``layer``.

    In port-name order, at the position in the composed frame (the oriented
    ``ports[]`` plus the placement offset, rounded the way
    ``read_block_layer_geometry`` places the shapes). The probe is a box one dbu
    either side of it, so a port on its metal's edge -- or a rounding step off
    it -- still meets it.
    """
    ox, oy = round(offset_um["x"] / dbu), round(offset_um["y"] / dbu)
    probes: list[_Probe] = []
    for name, port in sorted(block["ports"].items()):
        if not _port_has_geometry(port):
            continue
        if (port["layer"]["layer"], port["layer"]["datatype"]) != layer:
            continue
        x, y = round(port["x_um"] / dbu) + ox, round(port["y_um"] / dbu) + oy
        probes.append((name, port, _probe_at(x, y)))
    return probes


def _label_probes(
    block_id: str,
    block: Mapping[str, Any],
    offset_um: Mapping[str, float],
    label_layer: _Layer,
    dbu: float,
) -> list[_Probe]:
    """A probe for each text label in ``block``'s stream on ``label_layer``.

    Read the way ``read_block_layer_geometry`` reads the metal -- the block's own
    stream (every level of its hierarchy) rescaled to ``dbu``, oriented, then
    placed at ``offset_um`` -- so a label lands on the polygon it sits on there.
    In (text, x, y) order, so the first label of a polygon is the same every run.
    """
    import klayout.db as kdb

    from .gen_compose import _load_block_cell, _rescale_block_layout
    from .gen_compose_routing import _ORIENTATION_KDB_ARGS

    layout, cell = _load_block_cell(block_id, dict(block))
    index = layout.find_layer(*label_layer)
    if index is None:
        return []
    _rescale_block_layout(layout, cell, dbu, block_id, block["gds_path"])
    rot, mirrx = _ORIENTATION_KDB_ARGS[block.get("orientation", "none")]
    place = kdb.Trans(
        rot, mirrx, round(offset_um["x"] / dbu), round(offset_um["y"] / dbu)
    )
    labels = []
    for text in kdb.Texts(cell.begin_shapes_rec(index)).each():
        at = place.trans(kdb.Point(text.x, text.y))
        labels.append((text.string, at.x, at.y))
    return [(None, {"net": text}, _probe_at(x, y)) for text, x, y in sorted(labels)]


def _label_layer_pairs(
    routed_geometry: list[dict[str, Any]], fallback_layer: _Layer | None
) -> dict[_Layer, _Layer]:
    """``{route layer: the label layer its net labels are drawn on}``.

    Taken from the drawn entries themselves (each carries the PDK pairing
    ``compose()`` resolved for the layer it routes on), so no second table of
    label layers exists here. A layer no entry routes on -- a via ladder's
    landing pad, say -- has no pairing, and a block's labels are not read for it.
    """
    return {
        layer: route["label_layer"]
        for route in routed_geometry
        if route.get("label_layer")
        and (layer := route.get("route_layer") or fallback_layer)
    }


def block_probes_for(
    blocks: Mapping[str, Mapping[str, Any]],
    offsets_um: Mapping[str, Mapping[str, float]],
    routed_geometry: list[dict[str, Any]],
    fallback_layer: _Layer | None,
    dbu: float,
) -> Callable[[str, _Layer], list[_Probe]]:
    """``probes(block_id, layer)``: the probes of one block on one route layer.

    Ports first, then -- when the layer has a label pairing -- the block's text
    labels, so a polygon a port names keeps the port's net. Each answer is read
    once per composition; callers must not change the list.
    """
    label_layers = _label_layer_pairs(routed_geometry, fallback_layer)

    @cache
    def probes(block_id: str, layer: _Layer) -> list[_Probe]:
        block, offset = blocks[block_id], offsets_um[block_id]
        found = _port_probes(block, offset, layer, dbu)
        if (label_layer := label_layers.get(layer)) is not None:
            found += _label_probes(block_id, block, offset, label_layer, dbu)
        return found

    return probes


def port_label(port: Mapping[str, Any]) -> str | None:
    """The net a block's port reports it sits on, when it names one (a string)."""
    label = port.get("net")
    return label if isinstance(label, str) and label else None


def _foreign_port(
    polygon_ports: list[tuple[str | None, dict[str, Any]]],
    own_ports: frozenset[str],
    own_labels: frozenset[str],
    block_id: str,
    net: str,
    net_pins: Mapping[str, _PinSet],
    pin_nets: Mapping[tuple[str, str], list[str]],
) -> tuple[str | None, str] | None:
    """``(port, net)`` of the first probe whose metal is another net's, else ``None``.

    ``polygon_ports`` are the probes lying on one block polygon the leg touches
    (``(port name, port)``; a text label has no name, so ``None``). ``None`` --
    raise nothing -- when the polygon is the leg's own (it carries one of the
    net's own pins on the block, or a port or label naming the same net inside
    the block as one of them: one node by construction), when the connectivity
    ties it to the net (it carries a pin of a net sharing a pin with this one --
    the exemption the route-vs-route backstop gives), or when nothing on it
    names a net (anonymous metal: unreported dummy geometry).
    """
    found: tuple[str | None, str] | None = None
    for name, port in polygon_ports:
        label = port_label(port)
        if name in own_ports or (label and label in own_labels):
            return None
        declared = (
            []
            if name is None
            else [n for n in pin_nets.get((block_id, name), ()) if n != net]
        )
        if any(net_pins[n] & net_pins.get(net, frozenset()) for n in declared):
            return None
        other = declared[0] if declared else label
        if found is None and other:
            found = (name, other)
    return found


def foreign_polygons(
    route_region: Any,
    block_region: Any,
    probes: list[_Probe],
    own: tuple[str, frozenset[str], frozenset[str], str],
    net_pins: Mapping[str, _PinSet],
    pin_nets: Mapping[tuple[str, str], list[str]],
) -> Iterator[tuple[str, str | None, Any]]:
    """``(other net, port, polygon)`` per block polygon the route meets that is foreign.

    Each polygon of ``block_region`` (the block's merged metal on the route's
    layer) the route touches is attributed through the probes lying on it
    (:func:`_foreign_port`); ``port`` is ``None`` for a net named by a text
    label alone. ``own`` is ``(block id, the net's own ports on it, their
    internal net labels, the net)``.
    """
    import klayout.db as kdb

    block_id, own_ports, own_labels, net = own
    for polygon in block_region.interacting(route_region).each():
        region = kdb.Region(polygon)
        on_polygon = [
            (name, port)
            for name, port, probe in probes
            if not region.interacting(probe).is_empty()
        ]
        foreign = _foreign_port(
            on_polygon, own_ports, own_labels, block_id, net, net_pins, pin_nets
        )
        if foreign is not None:
            yield foreign[1], foreign[0], region
