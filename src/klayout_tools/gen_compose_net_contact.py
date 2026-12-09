"""Net-contact backstop for ``klt gen-compose`` (issue #9605).

``compose()``'s route-vs-route check (#1057) is a per-leg, at-accept-time
comparison: it sees only the footprints each routing path *registers* in its
private ``accepted_route_regions`` list. A path that draws metal without
registering it -- or registers a smaller footprint than it draws -- is
invisible to every later net, and each hole found so far (#1197, #7024,
#7325) was closed one path at a time. Two declared-distinct nets could still
compose with ``routed: true`` and an empty ``warnings[]`` while ``klt extract``
read both labels on one node.

:func:`net_contact_warnings` is the path-independent complement. It runs once,
after every leg is drawn, over the final ``routed_geometry`` rather than over
what any path chose to register: it rebuilds each entry's drawn footprint with
``compose()``'s own ``_leg_regions`` (so the metal compared is the metal the
collision check measures), unions it per declared net and per layer, and
reports every pair of distinct nets whose metal touches or overlaps.

* *touches or overlaps* is ``kdb.Region.interacting`` -- "shares at least one
  point", the rule ``kdb.LayoutToNetlist`` connects on -- the same primitive
  the per-leg contact test (``_conductive_contact_message``) uses. A positive
  gap is the spacing rule's business (``klt drc``), not a short;
* two nets that share a literal pin are exempt, exactly as in the per-leg
  check -- a shared pin makes them one electrical node by construction;
* the answer is a ``warnings[]`` entry, never a refusal: the route-vs-route
  check stays the gate, this only reports what got past it.

A second pass (#9621) compares the same drawn route metal with the metal *inside*
each placed block: a leg that runs over a block's own strap of another net is no
other net's route, so the route-vs-route pass cannot see it. A block's nets are
extracted once (:class:`BlockInteriors`, the ``LayoutToNetlist`` machinery
``ports_from_labels`` already uses) and named through the block's declared
``ports[]``: a port's net is the extracted net under it. Interior metal is
flagged only when it belongs to such a *declared* net that the route's net does
not name as a pin; metal no port reaches is not a declared net and stays quiet.

Scope: drawn route geometry against block ports' nets. Interior-vs-interior
shorts and a label-only merge are ``klt extract``'s job.

Lives in its own module because ``gen_compose.py`` sits at its per-file
size-ratchet ceiling and only calls in. It also hosts :func:`leg_regions`, the
footprint builder ``compose()`` used to define inline: hoisting it is what lets
the per-leg check, the registration and this backstop share one function.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from typing import Any

from ._jsonnum import is_finite_number
from .gen_compose_base import _ORIENTATION_KDB_ARGS, GenComposeError
from .gen_compose_landing_pads import _drawn_leg_intermediate_pad_regions
from .gen_compose_port_access import MacroNets
from .gen_compose_routing import drawn_leg_footprint_region
from .gen_compose_same_net import leg_part_regions

_Layer = tuple[int, int]
_PinSet = frozenset[tuple[str, str]]

#: KLayout coordinates are 32-bit: a finite but absurd port position is no
#: geometry either.
_MAX_COORD = 2**31 - 1


def leg_regions(
    points: list[tuple[float, float]],
    width: float,
    drops: list[dict[str, Any]],
    stub_widen: list[dict[str, Any]],
    layer: _Layer | None,
    *,
    dbu: float,
    side_for_pair: Any,
) -> dict[_Layer | None, Any]:
    """Use the same drawn footprint to check a candidate and to register it.

    Moved verbatim from ``compose()``'s ``_leg_regions`` closure (#9605) so the
    per-leg route-vs-route check, the registration into
    ``accepted_route_regions`` and :func:`net_contact_warnings` below all call
    the one builder -- the metal they compare cannot differ. ``compose()``
    binds ``dbu`` and ``side_for_pair`` once with ``functools.partial``.
    """
    side, cut = side_for_pair.drawn_side, side_for_pair.via_side_um
    regions = {
        layer: drawn_leg_footprint_region(
            points, width, drops, stub_widen, dbu, layer, side, cut
        )
    }
    regions.update(
        _drawn_leg_intermediate_pad_regions(drops, dbu, layer, side, cut).items()
    )
    return regions


def net_pin_sets(connectivity: Iterable[Mapping[str, Any]]) -> dict[str, _PinSet]:
    """Every ``(block, port)`` pin each declared net names, by net label.

    ``connectivity[]`` entries sharing one ``net`` label are one net, so their
    pins are unioned: a pin shared with *any* of a net's entries ties the two
    nets together.
    """
    pins: dict[str, _PinSet] = {}
    for entry in connectivity:
        net = entry["net"]
        pins[net] = pins.get(net, frozenset()) | frozenset(
            (pin["block"], pin["port"]) for pin in entry["pins"]
        )
    return pins


def _net_layer_regions(
    routed_geometry: list[dict[str, Any]],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    fallback_layer: _Layer | None,
    fallback_width_um: float,
) -> dict[_Layer, dict[str, Any]]:
    """The merged drawn metal of each net on each layer, ``{layer: {net: Region}}``.

    An entry under two points is skipped: ``draw_routed_entry`` draws nothing
    for it, vias and pads included. A footprint keyed ``None`` (a leg whose
    layer was never resolved) is skipped too -- it is never drawn, so it
    cannot touch anything.
    """
    import klayout.db as kdb

    by_layer: dict[_Layer, dict[str, Any]] = {}
    for route in routed_geometry:
        points = route["points_um"]
        if not points or len(points) < 2:
            continue
        regions = leg_part_regions(
            route, regions_for, fallback_layer, fallback_width_um
        )
        for layer, region in regions.items():
            if layer is not None:
                nets = by_layer.setdefault(layer, {})
                nets.setdefault(route["net"], kdb.Region()).insert(region)
    for nets in by_layer.values():
        for region in nets.values():
            region.merge()
    return by_layer


def _contact_site_um(a: Any, b: Any, dbu: float) -> tuple[float, float] | None:
    """Where two merged regions touch or overlap (um), or ``None`` when they do not.

    The site is the centre of the lowest-leftmost polygon of ``a`` grown by one
    dbu intersected with ``b`` -- a touching edge or corner has no area of its
    own, so the grown copy is what gives it one to report.
    """
    touching = a.interacting(b)
    if touching.is_empty():
        return None
    site = touching.sized(1) & b
    if site.is_empty():
        site = touching
    box = min((poly.bbox() for poly in site.each()), key=lambda c: (c.bottom, c.left))
    return ((box.left + box.right) / 2 * dbu, (box.bottom + box.top) / 2 * dbu)


def _layer_contacts(
    nets: dict[str, Any], net_pins: Mapping[str, _PinSet], dbu: float
) -> Iterator[tuple[str, str, tuple[float, float]]]:
    """Every pair of pin-disjoint nets in ``nets`` whose metal touches, with its site.

    A sweep over the nets sorted by their bounding box's left edge: nets whose
    boxes cannot meet are never compared, so a composition with many nets does
    not pay for every pair.
    """
    items = sorted(
        ((region.bbox(), net, region) for net, region in nets.items()),
        key=lambda item: item[0].left,
    )
    for i, (box_a, net_a, region_a) in enumerate(items):
        for box_b, net_b, region_b in items[i + 1 :]:
            if box_b.left > box_a.right:
                break
            if not box_a.touches(box_b):
                continue
            if net_pins.get(net_a, frozenset()) & net_pins.get(net_b, frozenset()):
                continue  # shared pin -- one node by construction, not a short
            site = _contact_site_um(region_a, region_b, dbu)
            if site is not None:
                yield net_a, net_b, site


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
        self, layer: _Layer, own_ports: Collection[str]
    ) -> Iterator[tuple[str, Any]]:
        """``(net label, merged region)`` of each declared net on ``layer`` that
        holds none of ``own_ports``, in the composed frame."""
        if self._clusters is None:
            self._extract()
        nets = self._nets
        if nets is None:
            return
        for net, label, ports in self._clusters or ():
            if ports.isdisjoint(own_ports):
                key = (net.cluster_id, layer)
                if key not in self._shapes:
                    shapes = nets.net_shapes(net, layer)
                    self._shapes[key] = shapes.transformed(self._place)
                if not self._shapes[key].is_empty():
                    yield label, self._shapes[key]


class BlockInteriors:
    """The declared nets inside each placed block, for :func:`net_contact_warnings`.

    ``blocks`` / ``offsets_um`` are ``compose()``'s own, ``dbu`` its output grid
    and ``variant`` the PDK (the extraction deck). Nothing is read until a
    route's drawn metal comes within a block's bounding box.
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
        self, block_id: str, layer: _Layer, own_ports: Collection[str], near: Any
    ) -> Iterator[tuple[str, Any]]:
        """Metal of ``block_id`` on ``layer`` belonging to a declared net other
        than the ones ``own_ports`` sit on, as ``(net label, region)``. ``near``
        (a ``kdb.Box``) is where the caller's metal is: a block whose bounding
        box misses it yields nothing."""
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
            yield from placed.foreign(layer, own_ports)


def _own_pins(net: str, net_pins: Mapping[str, _PinSet]) -> _PinSet:
    """``net``'s pins plus those of every net that shares a literal pin with it:
    one node by construction, so a block net they reach is not foreign."""
    mine = net_pins.get(net, frozenset())
    own = set(mine)
    for other, pins in net_pins.items():
        if other != net and not pins.isdisjoint(mine):
            own |= pins
    return frozenset(own)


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
            own = _own_pins(net, net_pins)
            box = region.bbox()
            for order, block_id in enumerate(interiors.block_ids):
                own_ports = frozenset(p for b, p in own if b == block_id)
                for label, inside in interiors.foreign_metal(
                    block_id, layer, own_ports, box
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


def net_contact_warnings(
    routed_geometry: list[dict[str, Any]],
    net_pins: Mapping[str, _PinSet],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    dbu: float,
    fallback_layer: _Layer | None = None,
    fallback_width_um: float = 0.0,
    interiors: BlockInteriors | None = None,
) -> list[str]:
    """One ``warnings[]`` entry per (net pair, layer) whose drawn route metal meets.

    ``routed_geometry`` is ``compose()``'s final list of drawn entries and
    ``net_pins`` the :func:`net_pin_sets` of its ``connectivity[]``.
    ``regions_for`` is ``compose()``'s own ``_leg_regions`` (see
    :func:`leg_part_regions`), ``fallback_layer`` / ``fallback_width_um`` its
    request-level plane and width for an entry that names neither. Entries are
    ordered by layer, then by each net's first appearance in
    ``routed_geometry``, with the earlier net named first.

    With ``interiors`` (#9621), each net's drawn metal is also compared with the
    declared nets inside the placed blocks, and those entries follow, ordered by
    layer, then net, then block. Without it only route metal is compared.
    """
    first_seen: dict[str, int] = {}
    for route in routed_geometry:
        first_seen.setdefault(route["net"], len(first_seen))

    found: list[tuple[_Layer, int, int, str]] = []
    by_layer = _net_layer_regions(
        routed_geometry, regions_for, fallback_layer, fallback_width_um
    )
    for layer, nets in by_layer.items():
        for net_a, net_b, (x_um, y_um) in _layer_contacts(nets, net_pins, dbu):
            first, second = sorted((net_a, net_b), key=first_seen.__getitem__)
            found.append(
                (
                    layer,
                    first_seen[first],
                    first_seen[second],
                    f"nets '{first}' and '{second}' have drawn route metal that "
                    f"touches or overlaps on layer {layer[0]}/{layer[1]} near "
                    f"({x_um:.3f}, {y_um:.3f}) um but share no pin -- `klt "
                    "extract` will read both net labels on one node (a short), "
                    "although each net reported `routed: true` and the per-leg "
                    "route-vs-route check raised nothing",
                )
            )
    warnings = [text for *_, text in sorted(found)]
    if interiors is not None:
        warnings += _interior_contacts(by_layer, first_seen, net_pins, interiors, dbu)
    return warnings
