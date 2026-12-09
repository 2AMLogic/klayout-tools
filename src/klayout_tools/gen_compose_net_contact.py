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

Scope: drawn route geometry only (backbones, via-ladder landing pads,
stub-widen boxes). Metal inside a block and a label-only merge are ``klt
extract``'s job.

Lives in its own module because ``gen_compose.py`` sits at its per-file
size-ratchet ceiling and only calls in. It also hosts :func:`leg_regions`, the
footprint builder ``compose()`` used to define inline: hoisting it is what lets
the per-leg check, the registration and this backstop share one function.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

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
