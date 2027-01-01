"""Find the conductor clusters of an abstracted cell that a caller can reach,
without tracing the others among themselves (issue #12398).

The walk starts from seed geometry and follows layer-to-layer links, one
``Region`` interaction per step, so a polygon no seed leads to is only ever
tested for contact. :mod:`klayout_tools.extract_abstract_prune` uses it ahead
of extraction; :func:`labelled_conductors` ahead of the label-candidate pass,
which reads a cell's geometry before erasure. The checks for when a trace
cannot stand in for the full routing live here too.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ._annotation import is_reserved_annotation_layer

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck

    #: ``(layer, datatype)``.
    Pair = tuple[int, int]

#: A cell type with fewer drawn routing shapes than this (flattened) is traced
#: whole: choosing what to keep would cost more than it saves. Standard cells
#: sit well below it.
MIN_INTERIOR_SHAPES = 1000

#: Choosing what to keep costs about as much as tracing one placement, and holds
#: more memory, so a cell type placed fewer times than this is traced whole.
MIN_PLACEMENTS = 2

#: Give up (and keep everything) when a walk is still growing after this many
#: layer-to-layer steps.
_MAX_TRACE_ROUNDS = 128


def at_points(points: Iterable[kdb.Point]) -> kdb.Region:
    """A tiny box around each point."""
    import klayout.db as kdb

    region = kdb.Region()
    for point in points:
        region.insert(kdb.Box(point.x - 1, point.y - 1, point.x + 1, point.y + 1))
    return region


def at_texts(texts: kdb.Texts) -> kdb.Region:
    """A tiny box around each text's anchor."""
    import klayout.db as kdb

    return at_points(kdb.Point(text.x, text.y) for text in texts.each())


def trace(
    merged: dict[Any, kdb.Region],
    seeds: dict[Any, kdb.Region],
    links: Sequence[tuple[Any, Any]],
) -> dict[Any, kdb.Region] | None:
    """The polygons of ``merged`` (one merged region per layer key) connected
    to any seed through ``links``, or ``None`` if the walk does not settle."""
    import klayout.db as kdb

    remaining = dict(merged)
    kept = {key: kdb.Region() for key in merged}
    frontier: dict[Any, kdb.Region] = {}
    for key, seed in seeds.items():
        if key in remaining:
            frontier[key], remaining[key] = remaining[key].split_interacting(seed)
            kept[key] += frontier[key]
    both = [(a, b) for a, b in links if a in merged and b in merged]
    both += [(b, a) for a, b in both]
    for _round in range(_MAX_TRACE_ROUNDS):
        if all(region.is_empty() for region in frontier.values()):
            return kept
        reached: dict[Any, kdb.Region] = defaultdict(kdb.Region)
        for source, target in both:
            front = frontier.get(source)
            if front is None or front.is_empty() or remaining[target].is_empty():
                continue
            hit, remaining[target] = remaining[target].split_interacting(front)
            kept[target] += hit
            reached[target] += hit
        frontier = reached
    return None


def labelled_conductors(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    source_drain: kdb.Region,
    gate: kdb.Region,
    poly: kdb.Region,
    contact: kdb.Region,
    metals: list[kdb.Region],
    vias: list[kdb.Region],
) -> tuple[Any, ...]:
    """The regions :func:`~klayout_tools.extract_abstract.
    indexed_pin_candidate_points` traces, cut down to the clusters that carry
    a label. It only reads points off a metal-labelled cluster, so its result
    is unchanged: a cell with no metal label needs nothing, and a large one
    only the clusters its labels sit on."""
    import klayout.db as kdb

    texts: dict[Any, kdb.Region] = {}
    for key, layer in [("poly", deck.poly_label), *enumerate(deck.metal_labels)]:
        index = None if layer is None else layout.find_layer(*layer)
        if index is None:
            continue
        found = at_texts(kdb.Texts(cell.shapes(index)))
        if not found.is_empty():
            texts[key] = found
    if not any(key != "poly" for key in texts):
        empty = [kdb.Region() for _ in range(4)]
        return (*empty, [kdb.Region() for _ in metals], [kdb.Region() for _ in vias])

    named: dict[Any, kdb.Region] = {
        "sd": source_drain,
        "gate": gate,
        "poly": poly,
        "contact": contact,
        **{("metal", i): region for i, region in enumerate(metals)},
        **{("via", i): region for i, region in enumerate(vias)},
    }
    everything = (source_drain, gate, poly, contact, metals, vias)
    if sum(region.count() for region in named.values()) < MIN_INTERIOR_SHAPES:
        return everything
    links: list[tuple[Any, Any]] = [
        ("sd", "contact"),
        ("gate", "poly"),
        ("poly", "contact"),
        ("contact", ("metal", 0)),
    ]
    for i in range(len(vias)):
        links += [(("metal", i), ("via", i)), (("via", i), ("metal", i + 1))]
    seeds = {
        (key if key == "poly" else ("metal", key)): region
        for key, region in texts.items()
    }
    # The seed boxes cover the probe's neighbourhood, not just its anchor.
    # Merely touching a conductor is insufficient: a nearby, disconnected pad
    # can touch the box while the probe actually resolves through a cut. Only
    # prune when the entire neighbourhood of every label is on its own layer;
    # at an edge or off-layer point, cluster order can affect probe_net.
    if any(not seed.not_inside(named[key]).is_empty() for key, seed in seeds.items()):
        return everything
    kept = trace({key: r.merged() for key, r in named.items()}, seeds, links)
    if kept is None:
        return everything
    cut = {key: region.interacting(kept[key]) for key, region in named.items()}
    return (
        cut["sd"],
        cut["gate"],
        cut["poly"],
        cut["contact"],
        [cut[("metal", i)] for i in range(len(metals))],
        [cut[("via", i)] for i in range(len(vias))],
    )


def sub_pairs(deck: ExtractionDeck) -> list[Pair]:
    return [pair for level in deck.sub_metals for pair in level.layers]


def poly_cut_pairs(deck: ExtractionDeck) -> list[Pair]:
    """The sub-metal cut layers the extractor joins to the ``poly`` role, and
    so to an abstracted cell's restored terminal poly (issue #12398)."""
    from .decks.extraction_sub_metal import JOINS_POLY

    return [
        cut.layer
        for level in deck.sub_metals
        for cut in level.cuts
        if cut.joins == JOINS_POLY
    ]


def preserves_grid(cell: kdb.Cell, transforms: Sequence[kdb.ICplxTrans]) -> bool:
    """Can we freely map geometry between the macro and top-cell grids?

    Compare with an integer orthogonal transform. Even with unit scale a
    composed placement can have fractional displacement (which ICplxTrans.disp
    rounds). Inverting it can then move an abutting edge by a database unit.
    Descendants also need this check because we flatten them in the macro.
    """
    import klayout.db as kdb

    def exact(t: kdb.ICplxTrans) -> bool:
        return t == kdb.ICplxTrans(t.s_trans())

    return all(map(exact, transforms)) and all(
        exact(inst.cell_inst.cplx_trans)
        for index in (cell.cell_index(), *cell.called_cells())
        for inst in cell.layout().cell(index).each_inst()
    )


def flat(region: kdb.Region) -> kdb.Region:
    """``region`` detached from the layout, with its shapes kept as drawn.

    A region built from a shape iterator reads the layout when it is used, so
    it has to be materialized before the layout changes underneath it.
    """
    region.merged_semantics = False
    region.flatten()
    return region


def cover_bridges(
    deck: ExtractionDeck, terminal_poly: Any, well_tie: Any
) -> tuple[tuple[Any, tuple[Pair, ...]], ...]:
    """The restored covers, each with every routing layer the extractor joins
    it to. A restored terminal polygon joins the ordinary contact and every
    sub-metal cut declared ``joins: "poly"`` (``connect_terminal_poly``), so a
    cut reaching it makes that cut observable too (#12398)."""
    return (
        (terminal_poly, (deck.contact, *poly_cut_pairs(deck))),
        (well_tie, (deck.contact,)),
    )


def _drawn(layout: kdb.Layout, top_cell: kdb.Cell, layer: Pair) -> bool:
    """Whether geometry on this layer could participate in extraction."""
    index = layout.find_layer(*layer)
    return index is not None and not top_cell.bbox(index).empty()


def bottom_plate_seeds(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> Iterable[tuple[Pair, kdb.Region]]:
    """Keep the extractor's nonempty-plate test invariant.

    Even a remote bottom polygon enables the top plate and its vias. One
    existing polygon suffices for that decision. The top-plate marker already
    seeds every bottom polygon that can participate in the device itself.
    """
    import klayout.db as kdb

    from .extract_cap_top_plate import capacitor_plate_regions

    # Unselected variants also use this test for the wrong-option warning.
    for cap in (*deck.capacitors, *(c for _, c in deck.unselected_capacitors)):
        if not _drawn(layout, top_cell, cap.top_plate):
            continue
        if cap.bottom_plate not in deck.merge_layers:
            continue
        top, bottom = capacitor_plate_regions(layout, top_cell, cap)
        if not top.is_empty() and not bottom.is_empty():
            yield cap.bottom_plate, kdb.Region(next(bottom.each()))


def partners(
    deck: ExtractionDeck, joined: Sequence[tuple[Pair, Pair]]
) -> dict[Pair, set[Pair]]:
    """Layers whose outside geometry can make a routing cluster observable."""
    routing = {deck.contact, *deck.merge_layers}
    found = {pair: {pair} for pair in routing}
    for a, b in joined:
        if a in routing:
            found[a].add(b)
        if b in routing:
            found[b].add(a)

    # A device contact can land on a declared terminal (including bipolar
    # emitters, collectors and substrate taps) distinct from active. Use the
    # deck's full recognition inventory as a conservative cover of these.
    found[deck.contact].update(deck.device_recognition_layers - routing)
    found[deck.contact].update((deck.active, deck.poly))
    if deck.tap is not None:
        found[deck.contact].add(deck.tap)
    for pair in sub_pairs(deck):
        found[pair].update((deck.active, deck.poly))

    # Recognition can also cut conductors or read device geometry from them.
    overlays = {m.marker for m in deck.mom_capacitors}
    overlays.update(c.top_plate for c in deck.capacitors)
    overlays.update(r.marker for r in deck.resistors if r.body in routing)
    for inductor in deck.inductors:
        overlays.update(inductor.recognition_layers)
    overlays -= routing
    for pair in (*deck.metals, *deck.vias):
        found[pair].update(overlays)
    return found


def _metal_ports(deck: ExtractionDeck) -> Iterable[tuple[Pair, Pair, Pair]]:
    """(Recognition marker, metal, port) for each potential device link."""
    for mom in deck.mom_capacitors:
        for metal, pin in zip(deck.metals, mom.metal_pins, strict=False):
            if pin is not None:
                yield mom.marker, metal, pin
    for cap in deck.capacitors:
        if cap.top_plate_via_metal is not None and cap.top_plate_via is not None:
            yield cap.top_plate, cap.top_plate_via_metal, cap.top_plate_via
    for coil in deck.inductors:
        for metal in coil.windings:
            yield coil.marker, metal, coil.pin


def links(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> list[tuple[Pair, Pair]]:
    """Possible connections for the trace, outside seeds and probe guard.
    Only pairs present in the erased cell participate in the trace."""
    metals, vias = deck.metals, deck.vias
    joined = [(deck.contact, metals[0])] if metals else []
    for i, via in enumerate(vias):
        joined += [(metals[i], via), (via, metals[i + 1])]
    conductors = {level.name: level.layer for level in deck.sub_metals}
    for level in deck.sub_metals:
        for cut in level.cuts:
            joined.append((level.layer, cut.layer))
            if isinstance(cut.joins, int):
                if cut.joins < len(metals):
                    joined.append((cut.layer, metals[cut.joins]))
            elif cut.joins in conductors:
                joined.append((cut.layer, conductors[cut.joins]))
    joined.extend(
        (metal, port)
        for marker, metal, port in _metal_ports(deck)
        if _drawn(layout, top_cell, marker)
    )
    return joined


def traceable_deck(deck: ExtractionDeck) -> bool:
    """Whether erasing the non-routing layers rules out any device inside a
    black box, so its routing only ever carries connectivity."""
    from .decks.extraction_resistor_well import resistor_well_layers
    from .extract_finfet import is_finfet_deck

    if is_finfet_deck(deck):
        return False
    # Only the metal resistor body and the MiM bottom plate and top via
    # have modelled dual roles. In particular a device terminal aliased to
    # routing survives erasure and cannot be treated as an outside seed.
    routing = {deck.contact, *deck.merge_layers}
    other = replace(deck, capacitors=(), resistors=())
    masks = {
        *other.device_recognition_layers,
        deck.active,
        deck.poly,
        deck.nwell,
        deck.tap,
        deck.tap_nplus,
        deck.tap_pplus,
        deck.tap_nplus_complement,
        deck.dummy,
        deck.substrate_isolation,
    }
    for cap in (*deck.capacitors, *(c for _, c in deck.unselected_capacitors)):
        masks.update(
            (
                cap.top_plate,
                *cap.top_plate_requires,
                *cap.top_plate_excludes,
                *cap.bottom_plate_requires,
                *cap.bottom_plate_excludes,
            )
        )
        if cap.bottom_plate not in deck.metals:
            masks.add(cap.bottom_plate)
    for r in deck.resistors:
        masks.update(
            (
                r.marker,
                *r.requires,
                *r.excludes,
                r.terminal,
                r.anode_marker,
                *resistor_well_layers(r),
            )
        )
        if r.body not in deck.metals or r.terminal_enclosure_um or r.anode_marker:
            masks.add(r.body)
    return routing.isdisjoint(masks)


def has_surviving_nonrouting_geometry(
    layout: kdb.Layout,
    deck: ExtractionDeck,
    cell_indices: Collection[int],
    erased: set[Pair],
) -> bool:
    """Whether abstraction preserved polygons on physical layers outside the walk.

    Label purposes are exempt from erasure, even when they alias a layer read as
    geometry (e.g. ``--label-layer poly=66/20``). Ask the deck for its physical
    layers with the text roles removed, then subtract the actual erasure mask
    and the routing model. Text alone on the remaining layers is harmless.
    """
    import klayout.db as kdb

    physical = replace(deck, well_label=None, poly_label=None, metal_labels=())
    survivors = (
        physical.connectivity_layers - erased - {deck.contact, *deck.merge_layers}
    )
    for pair in survivors:
        index = layout.find_layer(*pair)
        if index is None:
            continue
        for cell_index in cell_indices:
            shapes = layout.cell(cell_index).begin_shapes_rec(index)
            shapes.shape_flags = kdb.Shapes.SRegions
            if not shapes.at_end():
                return True
    return False


def has_annotation_geometry(layout: kdb.Layout, top_cell: kdb.Cell) -> bool:
    """Reserved-layer regions count the shapes they exclude, so see them all."""
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        if is_reserved_annotation_layer(info.layer, info.datatype):
            if not top_cell.begin_shapes_rec(index).at_end():
                return True
    return False


def ambiguous_probe(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    layers: dict[Pair, int],
    probes: int,
    joined: Sequence[tuple[Pair, Pair]],
) -> bool:
    """Can two neighbours answer a probe without metal joining them?

    In that case native probe_net can pick a different net when pruning
    changes cluster order, even if both candidates survive.
    """
    import klayout.db as kdb

    # Count registered connections, even on the same drawn layer. A MiM
    # top via and an ordinary via can be independent nodes on one GDS pair.
    neighbors = {
        metal: [b if a == metal else a for a, b in joined if metal in (a, b)]
        for metal in deck.metals
    }
    neighbors[deck.poly] = [deck.contact, *poly_cut_pairs(deck)]
    # A resistor or inductor can remove drawn metal before the probe runs.
    markers = {r.marker for r in deck.resistors if r.body in deck.metals}
    markers.update(coil.marker for coil in deck.inductors)
    # Device ports can be on dedicated layers outside the routing stack.
    pair_of = {
        index: pair
        for pair in markers.union(*neighbors.values())
        if (index := layout.find_layer(*pair)) is not None
        and not top_cell.bbox(index).empty()
    }
    for shape in top_cell.shapes(probes).each():
        box = shape.bbox()
        near = kdb.RecursiveShapeIterator(layout, top_cell, list(pair_of), box)
        near.shape_flags = kdb.Shapes.SRegions
        found = {pair_of[it.layer()] for it in near.each()}
        if found & markers:
            return True
        for metal, linked in neighbors.items():
            if sum(pair in found for pair in linked) < 2:
                continue
            at = kdb.Box(box.center(), box.center())
            if metal not in layers or not _reaches(
                kdb.RecursiveShapeIterator(layout, top_cell, layers[metal], box), at
            ):
                return True
    return False


def _reaches(shapes: kdb.RecursiveShapeIterator, box: kdb.Box) -> bool:
    """Whether some shape's geometry, not just its bounding box, meets ``box``.

    ``box`` is the probe point itself, not the search box: metal *beside* an
    ambiguous point does not tell ``probe_net`` which cut's net to return.
    """
    import klayout.db as kdb

    shapes.shape_flags = kdb.Shapes.SRegions
    while not shapes.at_end():
        if shapes.shape().polygon.transformed(shapes.trans()).touches(box):
            return True
        shapes.next()
    return False
