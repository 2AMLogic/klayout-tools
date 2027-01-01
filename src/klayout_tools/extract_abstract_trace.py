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


def rigid_subtree(cell: kdb.Cell) -> bool:
    """Whether every placement inside ``cell``'s subtree is rigid and on-axis.

    Retained shapes are read in the cell's own frame and re-inserted flat, so
    a descendant's geometry passes through one extra rounding to the integer
    database grid. Under a scaled or off-axis descendant placement that can
    land an edge a DBU away from where the hierarchy puts it, which shorts or
    opens parent wiring that abuts the macro. Only the macro's own placements
    are checked by the caller; this covers the placements *inside* it.
    """
    layout = cell.layout()
    for index in (cell.cell_index(), *cell.called_cells()):
        for inst in layout.cell(index).each_inst():
            trans = inst.cell_inst.cplx_trans
            if abs(trans.mag - 1.0) >= 1e-9 or abs(trans.angle % 90.0) >= 1e-9:
                return False
    return True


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


def partners(deck: ExtractionDeck) -> dict[Pair, set[Pair]]:
    """For each routing layer, the layers whose outside geometry can join it,
    directly or as the other terminal of a device read off it."""
    metals, vias, subs = deck.metals, deck.vias, set(sub_pairs(deck))
    routing = {deck.contact, *deck.merge_layers}
    # Devices recognised on metal: plates, markers and their own vias.
    overlays: set[Any] = {m.marker for m in deck.mom_capacitors}
    for capacitor in deck.capacitors:
        overlays |= {capacitor.top_plate, capacitor.top_plate_via}
    overlays |= {r.marker for r in deck.resistors if r.body in routing}
    for inductor in deck.inductors:
        overlays |= set(inductor.recognition_layers)
    overlays -= routing | {None}

    found: dict[Pair, set[Any]] = defaultdict(set)
    found[deck.contact] |= {deck.contact, deck.poly, deck.active, deck.tap} | subs
    found[deck.contact] |= _contact_terminals(deck)
    for i, metal in enumerate(metals):
        found[metal] |= {metal, *vias[max(i - 1, 0) : i + 1]} | overlays | subs
        if i == 0:
            found[metal].add(deck.contact)
            found[deck.contact].add(metal)
    for i, via in enumerate(vias):
        found[via] |= {via, *metals[i : i + 2]} | overlays
    for pair in subs:
        found[pair] |= routing | {deck.poly, deck.active}
    # MoM port polygons connect to their corresponding metal even when they
    # extend beyond the recognition marker. Both can make routing observable.
    for mom_capacitor in deck.mom_capacitors:
        for metal, pin in zip(metals, mom_capacitor.metal_pins, strict=False):
            found[metal].add(pin)
    for layers in found.values():
        layers.discard(None)
    return found


def _contact_terminals(deck: ExtractionDeck) -> set[Any]:
    """Declared device-terminal layers the extractor joins to ``deck.contact``.

    A junction device may declare a terminal on a layer of its own rather than
    on ``deck.active``; ``extract_passive_regions`` connects such a terminal to
    the ordinary contact, so outside terminal geometry can reach a macro's
    contact-level routing. Terminals resolved against a well or the substrate
    instead are already covered by the substrate pairs.
    """
    wired: set[Any] = set()
    for diode in deck.diodes:
        for layer, well in (
            (diode.anode, None),
            (diode.cathode, diode.cathode_well),
        ):
            if well is None and layer is not None and layer != deck.nwell:
                wired.add(layer)
    return wired


def links(deck: ExtractionDeck) -> list[tuple[Pair, Pair]]:
    """The layer pairs that connect inside an erased cell."""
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
    return joined


def traceable_deck(deck: ExtractionDeck) -> bool:
    """Whether erasing the non-routing layers rules out any device inside a
    black box, so its routing only ever carries connectivity."""
    from .extract_finfet import is_finfet_deck

    if is_finfet_deck(deck):
        return False
    routing = {deck.contact, *deck.merge_layers}
    markers = [c.top_plate for c in deck.capacitors]
    markers += [m.marker for m in deck.mom_capacitors]
    markers += [r.marker for r in deck.resistors]
    return not any(marker in routing for marker in markers) and not any(
        set(inductor.recognition_layers) <= routing for inductor in deck.inductors
    )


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
) -> bool:
    """Whether a pin probe point sits between two cuts with no metal joining
    them *at the point*. ``probe_net`` then picks one of two nets by internal
    cluster order, which dropping geometry anywhere can change."""
    import klayout.db as kdb

    joined = links(deck)
    cuts = {
        metal: {b if a == metal else a for a, b in joined if metal in (a, b)}
        for metal in deck.metals
    }
    # Only cut layers are read per point; a metal only where two of its meet.
    pair_of = {
        layers[pair]: pair
        for found in cuts.values()
        for pair in found
        if pair in layers and not top_cell.bbox(layers[pair]).empty()
    }
    # Device recognition runs after pruning and subtracts a resistor body from
    # its own conductor, so metal drawn at the point is not necessarily metal
    # the connectivity pass sees there.
    cut_out = {
        metal: {
            spec.marker
            for spec in deck.resistors
            if spec.body == metal and spec.marker is not None
        }
        for metal in deck.metals
    }
    points = top_cell.begin_shapes_rec(probes)
    while not points.at_end():
        box = points.shape().bbox().transformed(points.trans())
        found = set()
        near = kdb.RecursiveShapeIterator(layout, top_cell, list(pair_of), box)
        near.shape_flags = kdb.Shapes.SRegions
        while not near.at_end():
            found.add(pair_of[near.layer()])
            near.next()
        for metal, linked in cuts.items():
            if len(found) < 2 or len(linked & found) < 2:
                continue
            at = kdb.Box(box.center(), box.center())
            if metal not in layers or not _reaches(
                kdb.RecursiveShapeIterator(layout, top_cell, layers[metal], box), at
            ):
                return True
            if _recognised_away(layout, top_cell, layers, cut_out[metal], at):
                return True
        points.next()
    return False


def _recognised_away(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    layers: dict[Pair, int],
    markers: set[Any],
    at: kdb.Box,
) -> bool:
    """Whether a device-recognition marker covers the probe point ``at``.

    The metal that joins two cuts at the point is then taken out of the
    connectivity metal by device recognition, leaving the cuts on independent
    nets again -- the ambiguity the caller guards against.
    """
    import klayout.db as kdb

    for marker in markers:
        index = layers.get(marker)
        if index is None:
            index = layout.find_layer(*marker)
        if index is None:
            continue
        shapes = kdb.RecursiveShapeIterator(layout, top_cell, index, at)
        if _reaches(shapes, at):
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
