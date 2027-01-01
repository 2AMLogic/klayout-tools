"""Parent routing that lands on an abstracted cell's internal metal (#12497).

``--abstract-cells`` keeps a matched cell's contact, metal and via shapes so
a parent can reach a pin through the cell's own wiring. The same shapes carry
the cell's internal nodes, and nothing states that a parent may not touch
those. A parent wire joining two internal nodes, or an internal node to a pin
net, changes no pin connection, so a pin-level compare still matches, and a
standalone compare of the cell never sees the parent's shape.

:func:`parent_contact_warnings` is the opt-in check for that case. It runs
before the cell's device layers are erased, while the cell's own connectivity
can still say which of its metal reaches a pin:

1. Per matched cell type, a cell-local connectivity pass (diffusion, poly,
   taps and the wells they tie, contacts, metals, routing vias) finds the
   conductors that carry one of the cell's resolved pins. Other routing
   shapes are *internal*.
2. Per placement, each internal shape is tested against the shapes drawn
   outside every abstracted cell, on the same layer and on the layers the
   deck connects to it (a via to the metal above and below, the contact to
   the first metal). KLayout joins shapes that overlap or touch, so that is
   the test.

Both steps use the flat extractor's own device cuts (:func:`_conductors`): a
resistor body or an inductor winding does not conduct, and a MiM top-plate
via does not reach the bottom plate under it.

The result is a warning, never a verdict: the check cannot tell a short from
a deliberate connection to an undeclared node.
"""

from __future__ import annotations

from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from ._layout import ActiveIndex
from ._layout import region as _region
from .erc_islands import partition_region_by_islands, sorted_islands
from .extract_abstract import (
    _matches_abstract_pattern,
    _resolve_abstract_cell_pins,
    _sanitize_instance_name,
)
from .extract_cap_top_plate import register_capacitors
from .extract_core_connectivity import (
    black_box_mask,
    connect_metal_stack,
    connect_tap_ties,
    derived_taps,
)
from .extract_inductors import cut_inductor_windings, port_layers
from .extract_mos_capacitor import _resolve_mos_capacitors
from .extract_passive_regions import device_cut_conductors

if TYPE_CHECKING:
    from collections.abc import Callable

    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .extract_abstract import LefMacros

    Layer = tuple[int, int]
    #: One contact: (parent layer, internal layers, where in top-cell dbu).
    Contact = tuple[Layer, list[Layer], kdb.Point]

#: How many placements one warning lists, and how many contacts per placement.
MAX_LISTED_PLACEMENTS = 10
MAX_LISTED_CONTACTS = 4


def connected_layers(deck: ExtractionDeck) -> dict[Layer, list[Layer]]:
    """Each checked layer mapped to the layers whose shapes join it: itself,
    and its neighbours in the deck's contact, metal and via stack."""
    joined: dict[Layer, list[Layer]] = {
        layer: [layer] for layer in (deck.contact, *deck.metals, *deck.vias)
    }
    stack = [deck.contact, *deck.metals[:1]]
    for via, upper in zip(deck.vias, deck.metals[1:], strict=False):
        stack += [via, upper]
    for lower, upper in pairwise(stack):
        joined[lower].append(upper)
        joined[upper].append(lower)
    return joined


class _Conductors(NamedTuple):
    """A cell's drawn conductors with its recognised devices cut out."""

    poly: kdb.Region
    active: kdb.Region
    metals: list[kdb.Region]
    vias: list[kdb.Region]
    #: One inductor port pin each, with the metal levels it joins.
    ports: list[tuple[kdb.Region, list[int]]]


def _unmasked(region: kdb.Region, mask: kdb.Region) -> kdb.Region:
    """Keep the original object for the indexed lookup in ``_parent_shapes``."""
    return region if mask.is_empty() else region - mask


def _conductors(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    metals: list[kdb.Region],
    vias: list[kdb.Region],
    mask: kdb.Region,
) -> _Conductors:
    """``metals`` and ``vias`` of ``cell``, and its poly and diffusion, after
    the cuts the flat extractor makes before it builds its nets: resistor
    bodies, MiM top-plate vias over the bottom plate (#364) and inductor
    windings. An inductor's port pin stays a conductor on each metal it
    joins. A level no device cuts is returned as the region passed in."""
    poly, active, metals, vias = device_cut_conductors(
        layout,
        cell,
        deck,
        _unmasked(_region(layout, cell, deck.poly), mask),
        _unmasked(_region(layout, cell, deck.active), mask),
        [_unmasked(metal, mask) for metal in metals],
        [_unmasked(via, mask) for via in vias],
    )
    metals, vias, inductors = cut_inductor_windings(layout, cell, deck, metals, vias)
    metals = list(metals)
    ports: list[tuple[kdb.Region, list[int]]] = []
    for found in inductors:
        if found.markers.is_empty():
            continue
        entry = found.entry
        shared = entry.windings if entry.pins_join_every_winding else ()
        for _layer, port, metal in zip(
            port_layers(entry), found.ports, entry.port_metals, strict=True
        ):
            joined = {entry.port_metal, metal, *shared} - {None}
            levels = [i for i, drawn in enumerate(deck.metals) if drawn in joined]
            ports.append((port, levels))
            for level in levels:
                metals[level] = metals[level] + port
    return _Conductors(poly, active, metals, vias, ports)


def _connect_taps(
    l2n: kdb.LayoutToNetlist,
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    nwell: kdb.Region,
    tap: kdb.Region,
    contact: kdb.Region,
) -> None:
    """Join each tap to its contacts, and through its well or the substrate
    to the other taps there. An isolated p-well is a substrate of its own."""
    islands = sorted_islands(
        _region(layout, cell, deck.substrate_isolation),
        nwell if deck.substrate_isolation_needs_nwell_ring else None,
    )
    shared, isolated = partition_region_by_islands(tap - nwell, islands)
    l2n.connect(nwell)
    connect_tap_ties(l2n, nwell, tap, contact, (shared, *isolated))
    for index, ties in enumerate((shared, *isolated)):
        l2n.connect_global(ties, f"{deck.substrate_net}_{index}")


def internal_conductors(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    lef_macros: LefMacros,
    mask: kdb.Region,
    lef_layer_roles: dict[str, str] | None = None,
) -> dict[Layer, kdb.Region]:
    """The contact, metal and via shapes of ``cell`` that its own wiring
    connects to none of its pins, per layer, in cell-local coordinates.

    Must run before the cell's device layers are erased. Trace diffusion
    split at the gate, poly, drawn or derived taps, contacts, metals and
    routing vias, with the recognised devices cut out (:func:`_conductors`).
    A pin's access point marks the conductor on its own layer. A LEF port
    with no layer role marks every metal and the poly
    under it. A pin bound to a well or the substrate marks no metal.
    """
    import klayout.db as kdb

    poly, active, metals, vias, ports = _conductors(
        layout,
        cell,
        deck,
        [_region(layout, cell, layer) for layer in deck.metals],
        [_region(layout, cell, layer) for layer in deck.vias],
        mask,
    )
    contact = _unmasked(_region(layout, cell, deck.contact), mask)
    nwell = _unmasked(_region(layout, cell, deck.nwell), mask)
    dummy = _region(layout, cell, deck.dummy)
    gate = active & poly
    source_drain = active - poly
    if deck.tap is not None:
        tap = _unmasked(_region(layout, cell, deck.tap), mask)
    else:
        # As in flat extraction, a MOS capacitor's diffusion is never a tie.
        uncapped = _resolve_mos_capacitors(
            layout, cell, deck, active, poly, nwell, dummy
        )[1]
        tap = derived_taps(layout, cell, deck, uncapped, poly, nwell) or kdb.Region()
        source_drain -= tap

    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, cell, []))
    for conductor in (source_drain, gate, poly, contact):
        l2n.connect(conductor)
    l2n.connect(gate, poly)
    l2n.connect(source_drain, contact)
    l2n.connect(poly, contact)
    _connect_taps(l2n, layout, cell, deck, nwell, tap, contact)
    connect_metal_stack(l2n, contact, metals, vias, [])
    register_capacitors(l2n, layout, cell, deck, metals, dummy, extract_devices=False)
    for port, levels in ports:
        l2n.connect(port)
        for level in levels:
            l2n.connect(port, metals[level])
    l2n.extract_netlist()

    layers = (deck.contact, *deck.metals, *deck.vias)
    routed = dict(zip(layers, (contact, *metals, *vias), strict=True))
    probed_by_role = {f"metal{index}": [m] for index, m in enumerate(metals)}
    probed_by_role["poly"] = [poly]
    pin_metal = {layer: kdb.Shapes() for layer in routed}
    pin_nets: set[int] = set()
    pins = _resolve_abstract_cell_pins(
        layout, cell, deck, lef_macros, lef_layer_roles=lef_layer_roles
    )[0]
    for _name, points in pins:
        for point, role in points:
            probed = [*metals, poly] if role is None else probed_by_role.get(role, [])
            for conductor in probed:
                net = l2n.probe_net(conductor, point)
                if net is None or net.cluster_id in pin_nets:
                    continue
                pin_nets.add(net.cluster_id)
                for layer, drawn in routed.items():
                    l2n.shapes_of_net(net, drawn, True, pin_metal[layer])

    internal = {
        layer: drawn - kdb.Region(pin_metal[layer]) for layer, drawn in routed.items()
    }
    return {
        layer: shapes for layer, shapes in internal.items() if not shapes.is_empty()
    }


def _placement_trace(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    lef_macros: LefMacros,
    lef_layer_roles: dict[str, str] | None,
    masks: ActiveIndex | None,
) -> Callable[[kdb.ICplxTrans], dict[Layer, kdb.Region]]:
    """Reuse a cell trace for all placements with the same reserved regions.

    An ancestor can cut just one copy. Clip the layout mask to that copy
    and transform it back to the cell before tracing its pin nets.
    """
    import klayout.db as kdb

    @lru_cache(maxsize=16)
    def trace(polygons: tuple[kdb.Polygon, ...]) -> dict[Layer, kdb.Region]:
        return internal_conductors(
            layout, cell, deck, lef_macros, kdb.Region(list(polygons)), lef_layer_roles
        )

    def lookup(trans: kdb.ICplxTrans) -> dict[Layer, kdb.Region]:
        if masks is None:
            return trace(())
        local = masks.intersect(kdb.Region(trans * cell.bbox()))
        return trace(tuple(local.transformed(trans.inverted()).each()))

    return lookup


def _placement_contacts(
    parent_shapes: dict[Layer, Callable[[kdb.Box], kdb.Region]],
    joined: dict[Layer, list[Layer]],
    internal: dict[Layer, kdb.Region],
    trans: kdb.ICplxTrans,
) -> list[Contact]:
    """Where shapes outside every abstracted cell touch one placement's
    internal shapes, including shared edges and single points."""
    import klayout.db as kdb

    met: dict[Layer, dict[Layer, tuple[kdb.Region, kdb.Edges]]] = {}
    for layer, local in internal.items():
        mine = local.transformed(trans)
        for other in joined[layer]:
            if other not in parent_shapes:
                continue
            nearby = parent_shapes[other](mine.bbox())
            if nearby.is_empty():
                continue
            parent = nearby.interacting(mine)
            if parent.is_empty():
                continue
            # Edge intersections include corner touches as zero-length edges.
            # Sizing either side here would turn small gaps into contacts.
            boundary = parent.edges().intersections(mine.edges())
            met.setdefault(other, {})[layer] = (parent & mine, boundary)

    # One parent shape over a pad and the via on it is one contact, not two.
    contacts: list[Contact] = []
    for other, by_layer in met.items():
        spots = kdb.Region()
        boundaries = kdb.Edges()
        for overlap, boundary in by_layer.values():
            spots += overlap
            boundaries += boundary
        for spot in spots.merged().each():
            here = kdb.Region(spot)
            layers = [
                layer
                for layer, (overlap, boundary) in by_layer.items()
                if not overlap.interacting(here).is_empty()
                or not boundary.interacting(here).is_empty()
            ]
            contacts.append((other, sorted(layers), spot.bbox().center()))
        # Crossings and coincident edges of an overlap already belong to
        # that spot. Keep independent abutments even on the same layer pair.
        for edge in boundaries.not_interacting(spots).merged().each():
            layers = [
                layer
                for layer, (_, boundary) in by_layer.items()
                if not boundary.interacting(kdb.Edges(edge)).is_empty()
            ]
            contacts.append((other, sorted(layers), edge.bbox().center()))
    return sorted(contacts, key=lambda c: (c[0], c[2].x, c[2].y))


def _parent_shapes(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    abstracted: list[int],
    mask: kdb.Region,
) -> dict[Layer, Callable[[kdb.Box], kdb.Region]]:
    """For each checked layer with a shape outside every abstracted cell, a
    lookup of those shapes near a box. Where a recognised device anywhere in
    the layout cuts the layer, the shapes carry the same cut."""
    import klayout.db as kdb

    def outside(index: int, box: kdb.Box | None = None) -> kdb.RecursiveShapeIterator:
        shapes = (
            top_cell.begin_shapes_rec(index)
            if box is None
            else top_cell.begin_shapes_rec_touching(index, box)
        )
        shapes.unselect_cells(abstracted)
        return shapes

    def drawn(index: int) -> Callable[[kdb.Box], kdb.Region]:
        return lambda box: kdb.Region(outside(index, box))

    def indexed(shapes: kdb.Shapes) -> Callable[[kdb.Box], kdb.Region]:
        return lambda box: kdb.Region(
            [shape.polygon for shape in shapes.each_touching(box)]
        )

    layers = (*deck.metals, *deck.vias)
    raw = [_region(layout, top_cell, layer) for layer in layers]
    levels = len(deck.metals)
    cut = _conductors(layout, top_cell, deck, raw[:levels], raw[levels:], mask)
    after_cuts = dict(zip(layers, (*cut.metals, *cut.vias), strict=True))
    before_cuts = dict(zip(layers, raw, strict=True))
    contact = _region(layout, top_cell, deck.contact)
    before_cuts[deck.contact] = contact
    after_cuts[deck.contact] = _unmasked(contact, mask)
    found: dict[Layer, Callable[[kdb.Box], kdb.Region]] = {}
    for layer in (deck.contact, *layers):
        index = layout.find_layer(*layer)
        if index is None or outside(index).at_end():
            continue
        after = after_cuts[layer]
        if after is before_cuts[layer]:
            found[layer] = drawn(index)
            continue
        remaining = kdb.Shapes()
        remaining.insert(kdb.Region(outside(index)) & after)
        if not remaining.is_empty():
            found[layer] = indexed(remaining)
    return found


def _listed(items: list[str], limit: int, unit: str) -> str:
    """``items`` joined with ``; ``, cut at ``limit`` with a count of the rest."""
    more = len(items) - limit
    return "; ".join(items[:limit]) + (f"; +{more} more {unit}" if more > 0 else "")


def _placement_text(
    name: str, trans: kdb.ICplxTrans, contacts: list[Contact], dbu: float
) -> str:
    """One affected placement: its instance name, orientation and origin,
    then each contact as parent layer, internal layer and location."""

    def um(point: kdb.Point | kdb.Vector) -> str:
        return f"({point.x * dbu:.3f}, {point.y * dbu:.3f}) um"

    touched = [
        f"parent {parent[0]}/{parent[1]} on internal "
        + ", ".join(f"{layer}/{datatype}" for layer, datatype in own)
        + f" at {um(where)}"
        for parent, own, where in contacts
    ]
    return f"{name} ({str(trans).split()[0]} at {um(trans.disp)}): " + _listed(
        touched, MAX_LISTED_CONTACTS, "contact(s)"
    )


def parent_contact_warnings(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    instances: list[tuple[int, kdb.ICplxTrans]],
    patterns: tuple[str, ...],
    lef_macros: LefMacros | None = None,
    lef_layer_roles: dict[str, str] | None = None,
) -> list[str]:
    """One warning per abstracted cell type with a placement whose internal
    metal is touched by a shape outside every abstracted cell (#12497).

    ``instances`` is :func:`~klayout_tools.extract_abstract.
    collect_abstract_instances`'s result, so a placement is named as the
    extracted netlist names it (``<cell>_<index>``). Call before
    :func:`~klayout_tools.extract_abstract._erase_abstracted_cell_geometry`.
    """
    abstracted = [
        index
        for index in top_cell.called_cells()
        if _matches_abstract_pattern(layout.cell(index).name, patterns)
    ]
    mask = black_box_mask(layout, top_cell)
    parent_shapes = _parent_shapes(layout, top_cell, deck, abstracted, mask)
    if not parent_shapes:
        return []
    joined = connected_layers(deck)
    masks = None if mask.is_empty() else ActiveIndex(mask)

    grouped: dict[int, list[kdb.ICplxTrans]] = {}
    for cell_index, trans in instances:
        grouped.setdefault(cell_index, []).append(trans)

    warnings: list[str] = []
    for cell_index, transforms in grouped.items():
        cell = layout.cell(cell_index)
        trace = _placement_trace(
            layout, cell, deck, lef_macros or {}, lef_layer_roles, masks
        )
        affected: list[str] = []
        for index, trans in enumerate(transforms):
            contacts = _placement_contacts(parent_shapes, joined, trace(trans), trans)
            if contacts:
                name = _sanitize_instance_name(f"{cell.name}_{index}")
                affected.append(_placement_text(name, trans, contacts, layout.dbu))
        if affected:
            warnings.append(
                f"abstract_cells: parent routing touches internal metal of "
                f"{len(affected)} of {len(transforms)} placement(s) of cell "
                f"'{cell.name}' -- contact, metal or via shapes the cell itself "
                "connects to none of its pins. "
                + _listed(affected, MAX_LISTED_PLACEMENTS, "placement(s)")
                + ". The pin comparison cannot verify these connections: a "
                "short between two internal nodes, or from an internal node to "
                "a pin net, changes no pin connection, so the verdict can still "
                f"be match, and a standalone compare of '{cell.name}' passes "
                "because the shape belongs to the parent. Inspect each "
                "location, or compare these placements without abstraction."
            )
    return warnings
