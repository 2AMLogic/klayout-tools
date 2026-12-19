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

:func:`net_contact_warnings` covers drawn route geometry only (backbones,
via-ladder landing pads, stub-widen boxes); a label-only merge is ``klt
extract``'s job. Metal *inside* a block is its complement's (issue #9620):

:func:`block_metal_contact_warnings`. A leg landing on a nested composition's
interior pin crosses whatever the block drew between its edge and the pin, and
no check asks *whose* metal that is: #1527 is scoped to ``blocks[].cell``
blocks and #1904's spacing check skips every shape a route overlaps inside a
``generator_report`` block (unreported dummy metal is not a short). The net is
knowable from what the block *reports* -- each port names its layer, position
and net -- so a touched block polygon takes the net of the port lying on it, or,
failing that, of a text label lying on it in the block's own stream (#9628: a
nested composition's internal nets are named only there); metal neither lies on
stays anonymous and raises nothing. That attribution is
``gen_compose_block_attribution``.

Lives in its own module because ``gen_compose.py`` sits at its per-file
size-ratchet ceiling and only calls in (:func:`contact_warnings` is its one
entry point). It also hosts :func:`leg_regions`, the footprint builder
``compose()`` used to define inline: hoisting it is what lets the per-leg
check, the registration and this backstop share one function.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from .gen_compose_block_attribution import (
    block_probes_for,
    foreign_polygons,
    port_label,
)
from .gen_compose_landing_pads import _drawn_leg_intermediate_pad_regions
from .gen_compose_routing import drawn_leg_footprint_region
from .gen_compose_same_net import leg_part_regions

_Layer = tuple[int, int]
_PinSet = frozenset[tuple[str, str]]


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


def net_contact_warnings(
    routed_geometry: list[dict[str, Any]],
    net_pins: Mapping[str, _PinSet],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    dbu: float,
    fallback_layer: _Layer | None = None,
    fallback_width_um: float = 0.0,
) -> list[str]:
    """One ``warnings[]`` entry per (net pair, layer) whose drawn route metal meets.

    ``routed_geometry`` is ``compose()``'s final list of drawn entries and
    ``net_pins`` the :func:`net_pin_sets` of its ``connectivity[]``.
    ``regions_for`` is ``compose()``'s own ``_leg_regions`` (see
    :func:`leg_part_regions`), ``fallback_layer`` / ``fallback_width_um`` its
    request-level plane and width for an entry that names neither. Entries are
    ordered by layer, then by each net's first appearance in
    ``routed_geometry``, with the earlier net named first.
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
    return [text for *_, text in sorted(found)]


def _net_block_contacts(
    net: str,
    layer: _Layer,
    route_region: Any,
    blocks: Mapping[str, Mapping[str, Any]],
    probes_for: Callable[[str, _Layer], Any],
    block_geometry: Callable[[str, _Layer, float], dict[str, Any] | None],
    net_pins: Mapping[str, _PinSet],
    pin_nets: Mapping[tuple[str, str], list[str]],
    dbu: float,
) -> Iterator[tuple[str, str, str | None, tuple[float, float]]]:
    """``(block, other net, port, site um)`` for one net's metal on one layer.

    Only ``generator_report`` blocks the net has a pin on are read: a
    ``blocks[].cell`` endpoint is #1527's. ``port`` is ``None`` for a net the
    block names by a text label alone (#9628).
    """
    pins = net_pins.get(net, frozenset())
    for block_id in sorted({block for block, _ in pins}):
        block = blocks.get(block_id)
        if block is None or block.get("source") != "generator_report":
            continue
        geometry = block_geometry(block_id, layer, dbu)
        if geometry is None:
            continue
        own_ports = frozenset(port for blk, port in pins if blk == block_id)
        own_labels = frozenset(
            label
            for name in own_ports
            if (label := port_label(block["ports"].get(name, {})))
        )
        for other, port, polygon in foreign_polygons(
            route_region,
            geometry["region"],
            probes_for(block_id, layer),
            (block_id, own_ports, own_labels, net),
            net_pins,
            pin_nets,
        ):
            site = _contact_site_um(route_region, polygon, dbu)
            if site is not None:
                yield block_id, other, port, site


def _block_metal_message(
    net: str,
    own_ports: list[str],
    block_id: str,
    layer: _Layer,
    other: str,
    port: str | None,
    site: tuple[float, float],
) -> str:
    served = ", ".join(f"'{name}'" for name in own_ports)
    named_by = (
        f"the block's port '{port}'"
        if port is not None
        else "a text label inside the block, not a reported port"
    )
    return (
        f"net '{net}' has drawn route metal that touches or overlaps metal "
        f"inside block '{block_id}' on layer {layer[0]}/{layer[1]} near "
        f"({site[0]:.3f}, {site[1]:.3f}) um that carries net '{other}' "
        f"({named_by}), not the pin {served} this net serves on "
        "that block -- `klt extract` will read both net labels on one node "
        "(a short), although the net reported `routed: true` and neither "
        "the route-vs-route checks nor the net-contact backstop look at "
        "metal inside a block"
    )


def block_metal_contact_warnings(
    routed_geometry: list[dict[str, Any]],
    net_pins: Mapping[str, _PinSet],
    blocks: Mapping[str, Mapping[str, Any]],
    offsets_um: Mapping[str, Mapping[str, float]],
    regions_for: Callable[..., dict[_Layer | None, Any]],
    block_geometry: Callable[[str, _Layer, float], dict[str, Any] | None],
    dbu: float,
    fallback_layer: _Layer | None = None,
    fallback_width_um: float = 0.0,
) -> list[str]:
    """One ``warnings[]`` entry per (net, block, layer, other net) whose drawn route
    metal meets block-owned metal of a different net (issues #9620, #9628).

    For every net, each ``generator_report`` block it has a pin on (a
    ``blocks[].cell`` endpoint is #1527's) is read on every layer the net's
    drawn metal sits on (``block_geometry(block_id, layer, dbu)`` is
    ``compose()``'s ``_own_block_layer_geometry``). A block polygon the net's
    metal touches or overlaps is attributed through the block's reported
    ``ports[]`` and, on a layer the composition routes on, the text labels in
    its stream (see ``gen_compose_block_attribution`` for when that is another
    net's metal and when it is not worth a warning). ``net_pins`` is
    :func:`net_pin_sets`, ``regions_for`` / ``fallback_*`` as for
    :func:`net_contact_warnings`. A warning, never a refusal: one entry per
    (net, block, layer, other net) however many polygons or ports it spans,
    placed at its lowest site, ordered by layer, the net's first appearance in
    ``routed_geometry``, then block and other net.
    """
    first_seen: dict[str, int] = {}
    for route in routed_geometry:
        first_seen.setdefault(route["net"], len(first_seen))
    pin_nets: dict[tuple[str, str], list[str]] = {}
    for net_name, pins in net_pins.items():
        for pin in pins:
            pin_nets.setdefault(pin, []).append(net_name)

    probes_for = block_probes_for(
        blocks, offsets_um, routed_geometry, fallback_layer, dbu
    )
    # (layer, net's first appearance, block, other net) -> (net, port, site um)
    found: dict[
        tuple[_Layer, int, str, str], tuple[str, str | None, tuple[float, float]]
    ] = {}
    by_layer = _net_layer_regions(
        routed_geometry, regions_for, fallback_layer, fallback_width_um
    )
    for layer, nets in by_layer.items():
        for net, route_region in nets.items():
            for block_id, other, port, site in _net_block_contacts(
                net,
                layer,
                route_region,
                blocks,
                probes_for,
                block_geometry,
                net_pins,
                pin_nets,
                dbu,
            ):
                key = (layer, first_seen[net], block_id, other)
                known = found.get(key)
                if known is None or (site[1], site[0]) < (known[2][1], known[2][0]):
                    found[key] = (net, port, site)

    return [
        _block_metal_message(
            net,
            sorted(p for b, p in net_pins.get(net, frozenset()) if b == block_id),
            block_id,
            layer,
            other,
            port,
            site,
        )
        for (layer, _seen, block_id, other), (net, port, site) in sorted(found.items())
    ]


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
) -> list[str]:
    """Both backstops in ``compose()``'s reporting order: route metal against
    route metal (:func:`net_contact_warnings`, #9605), then against the metal
    inside each net's endpoint blocks (:func:`block_metal_contact_warnings`, #9620).
    """
    return [
        *net_contact_warnings(
            routed_geometry,
            net_pins,
            regions_for,
            dbu,
            fallback_layer,
            fallback_width_um,
        ),
        *block_metal_contact_warnings(
            routed_geometry,
            net_pins,
            blocks,
            offsets_um,
            regions_for,
            block_geometry,
            dbu,
            fallback_layer,
            fallback_width_um,
        ),
    ]
