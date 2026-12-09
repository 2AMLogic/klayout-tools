"""Route-vs-block-interior backstop for ``klt gen-compose`` (issue #9621).

:mod:`gen_compose_net_contact` compares a net's drawn route metal with other
nets' route metal (#9605) and, through the ports a ``generator_report`` block
*reports*, with the metal a leg touches inside that block (#9620). A leg that
runs over a block's own strap of another net where no reported port lies on
the strap is neither: it composed ``routed: true`` with an empty ``warnings[]``
while ``klt extract`` read both net labels on one node.

This pass compares the same drawn route metal with the metal *inside* each
placed block. A block's nets are extracted once (:class:`BlockInteriors`, the
``LayoutToNetlist`` machinery ``ports_from_labels`` already uses) and named
through the block's declared ``ports[]``: a port's net is the extracted net
under it. Interior metal is flagged only when it belongs to such a *declared*
net that the route's net does not name as a pin and that is not labelled like
the route's own node (the net itself, a net sharing a literal pin with it, or a
pin it serves): equal labels on one node are no merge. Metal no port reaches is
not a declared net and stays quiet.

Scope: drawn route geometry against block ports' nets. Interior-vs-interior
shorts and a label-only merge are ``klt extract``'s job.

:func:`contact_warnings` is ``compose()``'s one entry point for every contact
backstop. Where #9620's port-position attribution already reported a (net,
block, layer), this pass does not repeat it: both would describe one short.

That key is the entry's text up to `` near (``: the route net, the block and the
layer, **not** the block net. If #9620 reported one other net on a (net, block,
layer) and this pass independently finds a different declared net on the same
one, the second entry is dropped. A known limit, kept: it costs message
completeness only (``warnings[]`` is non-empty either way, so a gate on it
still fires, and once the reported net is cleared a re-run names the other),
and widening the key would add code and test surface for that gap alone.

Lives in its own module because :mod:`gen_compose_net_contact` sits at its
per-file size-ratchet ceiling and ``gen_compose.py`` at its own.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterator, Mapping
from typing import Any

from ._jsonnum import is_finite_number
from .gen_compose_base import _ORIENTATION_KDB_ARGS, GenComposeError
from .gen_compose_net_contact import (
    _contact_site_um,
    _Layer,
    _net_layer_regions,
    _PinSet,
)
from .gen_compose_net_contact import contact_warnings as _route_and_block_warnings
from .gen_compose_port_access import MacroNets

#: KLayout coordinates are 32-bit: a finite but absurd port position is no
#: geometry either.
_MAX_COORD = 2**31 - 1


def _port_dbu_xy(port: Mapping[str, Any], dbu: float) -> tuple[int, int] | None:
    """A declared port's position on the dbu grid, or ``None`` when it has no
    usable one: missing, NaN/infinite, a 400-digit integer, or beyond KLayout's
    32-bit range. The same "no geometry" answer ``_port_has_geometry`` gives
    (#6539), so a poisoned bystander port can never fail a warning-only pass."""
    x, y = port.get("x_um"), port.get("y_um")
    if not (is_finite_number(x) and is_finite_number(y)):
        return None
    px, py = x / dbu, y / dbu
    if not all(math.isfinite(v) and abs(v) <= _MAX_COORD for v in (px, py)):
        return None
    return round(px), round(py)


class _PlacedBlock:
    """One placed block's nets, extracted lazily and held in the composed frame.

    The cell is read and put on the composed dbu the way
    ``read_block_layer_geometry`` does, so the metal compared here is the metal
    the writer places. Each declared port (``blocks[].ports``, already oriented
    but not yet offset) is probed in the block's own frame; ports that land on
    one extracted net share a cluster. Only the first call that needs a net
    pays for the extraction.

    ``compose()`` reads a tiled (``array``) block at its first tile only, as
    every other block-geometry reader here does.
    """

    def __init__(
        self,
        block_id: str,
        block: Mapping[str, Any],
        offset_um: Mapping[str, float],
        dbu: float,
        variant: str,
    ) -> None:
        import klayout.db as kdb

        from .gen_compose import _load_block_cell, _rescale_block_layout

        layout, cell = _load_block_cell(block_id, dict(block))
        _rescale_block_layout(layout, cell, dbu, block_id, block["gds_path"])
        rot, mirrx = _ORIENTATION_KDB_ARGS[block.get("orientation", "none")]
        self._layout, self._cell = layout, cell
        self._ports: Mapping[str, Mapping[str, Any]] = block["ports"]
        self._variant, self._dbu = variant, dbu
        self._orient = kdb.Trans(rot, mirrx, 0, 0)
        self._place = kdb.Trans(
            rot, mirrx, round(offset_um["x"] / dbu), round(offset_um["y"] / dbu)
        )
        self.bbox = cell.bbox().transformed(self._place)
        self._clusters: list[tuple[Any, str, frozenset[str]]] | None = None
        self._nets: MacroNets | None = None
        self._shapes: dict[tuple[int, _Layer], Any] = {}

    def _extract(self) -> None:
        """Probe every declared port; group the ports by the net under them."""
        import klayout.db as kdb

        self._clusters = []
        try:
            nets = MacroNets(self._layout, self._cell, self._variant)
        except GenComposeError:
            return  # no extraction deck for this PDK: nothing to attribute
        self._nets = nets
        back = self._orient.inverted()
        by_net: dict[int, tuple[Any, list[tuple[str, str]]]] = {}
        for name in sorted(self._ports):
            port = self._ports[name]
            xy = _port_dbu_xy(port, nets.dbu)
            if xy is None:
                continue  # a port with no usable position names no net
            at = back.trans(kdb.Point(*xy))
            layer = port.get("layer")
            metals = (
                nets.metal_for_label((layer["layer"], layer["datatype"]))
                if layer
                else list(nets.deck.metals)
            )
            net = next(
                (n for m in metals if (n := nets.probe(m, at.x, at.y)) is not None),
                None,
            )
            if net is not None:
                _, ports = by_net.setdefault(net.cluster_id, (net, []))
                ports.append((port.get("net") or name, name))
        for net, ports in by_net.values():
            label = min(ports)[0]
            self._clusters.append((net, label, frozenset(name for _, name in ports)))

    def foreign(
        self,
        layer: _Layer,
        own_ports: Collection[str],
        own_nets: Collection[str],
    ) -> Iterator[tuple[str, Any]]:
        """``(net label, merged region)`` of each declared net on ``layer`` that
        holds none of ``own_ports`` and is not labelled as one of them or as one
        of ``own_nets``, in the composed frame. A net the block labels like a pin
        the leg serves, or like a net of the leg's own node, is one node to
        ``klt extract`` by construction, however it was drawn: it adds no label
        the node did not already carry."""
        if self._clusters is None:
            self._extract()
        nets = self._nets
        if nets is None:
            return
        own_labels = set(own_nets)
        own_labels.update(
            label
            for name in own_ports
            if isinstance(label := self._ports.get(name, {}).get("net"), str)
        )
        for net, label, ports in self._clusters or ():
            if ports.isdisjoint(own_ports) and label not in own_labels:
                key = (net.cluster_id, layer)
                if key not in self._shapes:
                    shapes = nets.net_shapes(net, layer)
                    self._shapes[key] = shapes.transformed(self._place)
                if not self._shapes[key].is_empty():
                    yield label, self._shapes[key]


class BlockInteriors:
    """The declared nets inside each placed block, for the interior pass.

    ``blocks`` / ``offsets_um`` are ``compose()``'s own, ``dbu`` its output grid
    and ``variant`` the PDK (the extraction deck). A block's stream is read, for
    its real bounding box, the first time any drawn route is compared with it,
    wherever that route runs; only the net extraction is lazy, and runs once a
    route's drawn metal comes within that bounding box. A composition whose
    routes stay clear of every block pays no extraction.
    """

    def __init__(
        self,
        blocks: Mapping[str, Mapping[str, Any]],
        offsets_um: Mapping[str, Mapping[str, float]],
        dbu: float,
        variant: str,
    ) -> None:
        self._blocks, self._offsets = blocks, offsets_um
        self._dbu, self._variant = dbu, variant
        self.block_ids = list(offsets_um)
        self._placed: dict[str, _PlacedBlock] = {}

    def foreign_metal(
        self,
        block_id: str,
        layer: _Layer,
        own_ports: Collection[str],
        own_nets: Collection[str],
        near: Any,
    ) -> Iterator[tuple[str, Any]]:
        """Metal of ``block_id`` on ``layer`` belonging to a declared net other
        than the ones ``own_ports`` sit on and none labelled as ``own_nets``
        (the names of the nets the caller's metal is one node with), as
        ``(net label, region)``. ``near`` (a ``kdb.Box``) is where the caller's
        metal is: a block whose bounding box misses it yields nothing."""
        if block_id not in self._placed:
            self._placed[block_id] = _PlacedBlock(
                block_id,
                self._blocks[block_id],
                self._offsets[block_id],
                self._dbu,
                self._variant,
            )
        placed = self._placed[block_id]
        if placed.bbox.touches(near):
            yield from placed.foreign(layer, own_ports, own_nets)


def _one_node(
    net: str, net_pins: Mapping[str, _PinSet]
) -> tuple[frozenset[str], _PinSet]:
    """``net`` plus every net that shares a literal pin with it -- one node by
    construction -- as ``(their names, their pins)``. A block net those pins
    reach, or that is labelled with one of those names, is not foreign."""
    mine = net_pins.get(net, frozenset())
    names, pins = {net}, set(mine)
    for other, theirs in net_pins.items():
        if other != net and not theirs.isdisjoint(mine):
            names.add(other)
            pins |= theirs
    return frozenset(names), frozenset(pins)


def _interior_contacts(
    by_layer: Mapping[_Layer, Mapping[str, Any]],
    first_seen: Mapping[str, int],
    net_pins: Mapping[str, _PinSet],
    interiors: BlockInteriors,
    dbu: float,
) -> list[str]:
    """One entry per (net, block, block net, layer) where drawn route metal meets
    metal inside a block that belongs to another declared net."""
    found: list[tuple[tuple[Any, ...], str]] = []
    for layer, nets in by_layer.items():
        for net, region in nets.items():
            own_nets, own = _one_node(net, net_pins)
            box = region.bbox()
            for order, block_id in enumerate(interiors.block_ids):
                own_ports = frozenset(p for b, p in own if b == block_id)
                for label, inside in interiors.foreign_metal(
                    block_id, layer, own_ports, own_nets, box
                ):
                    site = _contact_site_um(region, inside, dbu)
                    if site is None:
                        continue
                    found.append(
                        (
                            (layer, first_seen[net], order, label),
                            f"net '{net}' has drawn route metal that touches or "
                            f"overlaps metal inside block '{block_id}' on layer "
                            f"{layer[0]}/{layer[1]} near ({site[0]:.3f}, "
                            f"{site[1]:.3f}) um -- the block's own net '{label}', "
                            f"which '{net}' does not name as a pin -- `klt "
                            "extract` will read both net labels on one node (a "
                            "short), although the net reported `routed: true` "
                            "and the route-vs-route check raised nothing",
                        )
                    )
    return [text for _, text in sorted(found)]


def interior_contact_warnings(
    routed_geometry: list[dict[str, Any]],
    net_pins: Mapping[str, _PinSet],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    dbu: float,
    interiors: BlockInteriors,
    fallback_layer: _Layer | None = None,
    fallback_width_um: float = 0.0,
) -> list[str]:
    """One ``warnings[]`` entry per (net, block, block net, layer) whose drawn
    route metal meets another declared net's metal inside a placed block.

    ``routed_geometry`` / ``net_pins`` / ``regions_for`` / ``fallback_*`` are
    as for :func:`gen_compose_net_contact.net_contact_warnings`. Ordered by
    layer, then each net's first appearance in ``routed_geometry``, then block.
    """
    first_seen: dict[str, int] = {}
    for route in routed_geometry:
        first_seen.setdefault(route["net"], len(first_seen))
    by_layer = _net_layer_regions(
        routed_geometry, regions_for, fallback_layer, fallback_width_um
    )
    return _interior_contacts(by_layer, first_seen, net_pins, interiors, dbu)


def _names_net_block_layer(text: str) -> str:
    """What a block-metal entry says before its site: the net, block and layer.
    #9620's and #9621's entries share this opening, so it is their common key."""
    return text.split(" near (", 1)[0]


def contact_warnings(
    routed_geometry: list[dict[str, Any]],
    net_pins: Mapping[str, _PinSet],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    dbu: float,
    fallback_layer: _Layer | None,
    fallback_width_um: float,
    blocks: Mapping[str, Mapping[str, Any]],
    offsets_um: Mapping[str, Mapping[str, float]],
    block_geometry: Callable[[str, _Layer, float], dict[str, Any] | None],
    variant: str,
) -> list[str]:
    """Every contact backstop in ``compose()``'s reporting order.

    Compares the final drawn geometry per net -- whichever path drew it --
    with other nets' route metal (#9605) and with each endpoint block's own
    metal attributed through its reported ports (#9620), both from
    :func:`gen_compose_net_contact.contact_warnings`; then, with the declared
    nets extracted from inside every placed block (#9621), with the metal those
    ports do not reach. ``variant`` is the PDK whose extraction deck reads the
    blocks. A (net, block, layer) the port attribution already reported is not
    reported again by the extraction: one short, one entry.
    """
    warnings = _route_and_block_warnings(
        routed_geometry,
        net_pins,
        regions_for,
        dbu,
        fallback_layer,
        fallback_width_um,
        blocks,
        offsets_um,
        block_geometry,
    )
    reported = {_names_net_block_layer(text) for text in warnings}
    interior = interior_contact_warnings(
        routed_geometry,
        net_pins,
        regions_for,
        dbu,
        BlockInteriors(blocks, offsets_um, dbu, variant),
        fallback_layer,
        fallback_width_um,
    )
    return warnings + [
        text for text in interior if _names_net_block_layer(text) not in reported
    ]
