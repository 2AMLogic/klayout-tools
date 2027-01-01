"""Keep a black-boxed macro's isolated routing out of extraction (issue #12398).

``--abstract-cells`` erases a matched cell's device layers but keeps its
``contact``/``metals``/``vias``, so the parent can reach a pin through the
cell's own interconnect. In a large LEF-backed macro (a pad, an SRAM) most of
that routing joins nothing once the devices are gone, yet every copy was traced.

:func:`prune_abstract_interiors` drops the conductor clusters **nothing can
observe**. A cluster is kept when any instance of its cell type has, on it:

- a point pin binding probes (a label, a label-derived candidate, or the
  centre of a LEF ``PORT`` box, on whatever layer);
- a connection from outside the instance: parent or neighbouring-instance
  geometry on a layer that can join it, a label outside every abstracted cell,
  or one of the restored well-tie, terminal-poly or capacitor-via covers.

Every other cluster has no pin, no device and no name, so a full trace would
purge its net. Only drawn geometry is kept, so no connection is created. The
rewrite is temporary: once connectivity is extracted,
:meth:`PrunedInteriors.restoring` puts the layout back as drawn, and
``dead_metal[]`` reports the dropped shapes as before.

The full routing is traced for a cell type placed once, without a complete LEF
interface, with a non-orthogonal placement, or when the walk does not settle.
Unmodelled geometry (e.g. a drawing layer preserved as a label purpose), an
ambiguous probe, whole-geometry readers, annotations and decks that recognise
devices from routing alone also require the full trace.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any, NamedTuple

from . import extract_abstract_trace as walk
from .extract_abstract import _abstract_cell_mask_layers, _resolve_abstract_cell_pins
from .extract_abstract_trace import poly_cut_pairs as poly_cut_pairs
from .extract_dead_metal import skipped

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck

    #: ``(layer, datatype)``.
    Pair = tuple[int, int]


class _Interior(NamedTuple):
    """One prunable cell type: its flat routing in its own frame."""

    transforms: list[kdb.ICplxTrans]
    drawn: dict[Pair, kdb.Region]
    merged: dict[Pair, kdb.Region]
    hull: kdb.Box


class PrunedInteriors:
    """What :func:`prune_abstract_interiors` changed, and how to undo it."""

    def __init__(
        self,
        sides: dict[Pair, int] | None = None,
        ghosts: Sequence[tuple[int, int]] = (),
        hidden: Sequence[int] = (),
        copies: dict[int, int] | None = None,
    ) -> None:
        #: Routing pair -> the scratch layer holding its dropped shapes.
        self._sides = sides or {}
        #: ``(drawn layer index, scratch layer holding its original shapes)``.
        self._ghosts = list(ghosts)
        #: The cells whose routing is on the ghost layers.
        self._hidden = list(hidden)
        #: Temporary copy of a shared child -> the cell it stands in for.
        self._originals = {copy: cell for cell, copy in (copies or {}).items()}

    def restoring(self, detect: Callable[..., Any]) -> Callable[..., Any]:
        """``detect`` (the ``dead_metal[]`` pass) preceded by putting the
        layout back as drawn, with each level's region extended by the dropped
        shapes. Call it once connectivity has been extracted."""
        if not self._hidden:
            return detect

        def restored(
            l2n: Any,
            circuit: Any,
            layout: kdb.Layout,
            top_cell: kdb.Cell,
            dbu: float,
            routing_layers: list[tuple[str, Pair, kdb.Region, int]],
        ) -> Any:
            dropped = self._restore(layout, top_cell, detect is not skipped)
            routing_layers = [
                (role, pair, region + dropped[pair] if pair in dropped else region, i)
                for role, pair, region, i in routing_layers
            ]
            return detect(l2n, circuit, layout, top_cell, dbu, routing_layers)

        return restored

    def _restore(
        self, layout: kdb.Layout, top_cell: kdb.Cell, wanted: bool
    ) -> dict[Pair, kdb.Region]:
        """Undo the rewrite; return the dropped shapes in top-cell coordinates
        if ``wanted``."""
        import klayout.db as kdb

        dropped: dict[Pair, kdb.Region] = {}
        for pair, side in self._sides.items() if wanted else ():
            dropped[pair] = _flat(kdb.Region(top_cell.begin_shapes_rec(side)))
        for cell_index in self._hidden:
            cell = layout.cell(cell_index)
            _put_back(cell, self._ghosts)
            for instance in list(cell.each_inst()):
                if instance.cell_index in self._originals:
                    instance.cell_index = self._originals[instance.cell_index]
        for copy in self._originals:
            layout.delete_cell(copy)
        for layer_index in [*self._sides.values(), *(g for _, g in self._ghosts)]:
            layout.delete_layer(layer_index)
        return dropped


#: What every run that prunes nothing carries.
UNPRUNED = PrunedInteriors()


def prune_abstract_interiors(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    instances: list[tuple[int, kdb.ICplxTrans]],
    lef_macros: dict[str, tuple[str, dict[str, list[dict[str, Any]]]]],
    *,
    candidates: dict[int, Any],
    lef_layer_roles: dict[str, str],
    bridges: Sequence[tuple[kdb.Region | None, Sequence[Pair]]],
    via_bridges: dict[int, kdb.Region] | None,
    whole_geometry_readers: Sequence[Any],
) -> PrunedInteriors:
    """Drop each LEF-backed abstracted cell type's unobservable routing from
    ``layout``, in place. Runs after erasure and before extraction.

    ``bridges`` are top-frame covers restored after erasure (well ties,
    terminal poly), each with every routing layer the extractor connects it to;
    ``via_bridges`` the capacitor via exclusions by ``vias`` index. Any truthy
    ``whole_geometry_readers`` entry keeps everything.
    """
    if (
        not lef_macros
        or not instances
        or any(whole_geometry_readers)
        or not walk.traceable_deck(deck)
        or walk.has_annotation_geometry(layout, top_cell)
    ):
        return UNPRUNED

    layers = {
        pair: index
        for pair in (deck.contact, *deck.metals, *deck.vias, *walk.sub_pairs(deck))
        if (index := layout.find_layer(*pair)) is not None
    }
    placed: dict[int, list[kdb.ICplxTrans]] = defaultdict(list)
    for cell_index, trans in instances:
        placed[cell_index].append(trans)

    large = {
        cell_index
        for cell_index, transforms in placed.items()
        if _worth_pruning(layout.cell(cell_index), transforms, lef_macros, layers)
    }
    if not large or walk.has_surviving_nonrouting_geometry(
        layout, deck, placed, _abstract_cell_mask_layers(deck)
    ):
        return UNPRUNED

    # Where pin binding will probe, drawn on a scratch layer of the top cell,
    # one box per placement around the *transformed* point -- the point pin
    # binding actually probes. A cell-local box would be placed by the
    # hierarchy, but a scaled placement can round it to nothing (#12398). A
    # point can land on a neighbouring instance, so every matched type
    # contributes, prunable or not.
    probes = layout.layer()
    interiors: dict[int, _Interior] = {}
    for cell_index, transforms in placed.items():
        cell = layout.cell(cell_index)
        pins, source, *_ = _resolve_abstract_cell_pins(
            layout, cell, deck, lef_macros, candidates.get(cell_index), lef_layer_roles
        )
        points = [point for _name, found in pins for point, _role in found]
        for trans in transforms:
            at = walk.at_points(trans.trans(point) for point in points)
            top_cell.shapes(probes).insert(at)
        if cell_index in large and source is not None:
            interiors[cell_index] = _read_interior(cell, layers, transforms)

    # Everything is read before anything is moved: an instance's surroundings
    # include its neighbours' complete interiors.
    if not interiors or walk.ambiguous_probe(layout, top_cell, deck, layers, probes):
        layout.delete_layer(probes)
        return UNPRUNED
    outside = _surroundings(
        layout, top_cell, deck, layers, interiors, placed.keys(), probes
    )
    layout.delete_layer(probes)
    covers = [
        (pair, cover) for cover, pairs in bridges if cover is not None for pair in pairs
    ]
    covers += [(deck.vias[i], region) for i, region in (via_bridges or {}).items()]
    links = walk.links(deck)
    retained: dict[int, dict[Pair, kdb.Region]] = {}
    for cell_index, interior in interiors.items():
        seeds = _seeds(deck, interior, outside[cell_index], covers)
        kept = walk.trace(interior.merged, seeds, links)
        if kept is not None:
            retained[cell_index] = kept
    return _set_aside(layout, layers, interiors, retained)


def _worth_pruning(
    cell: kdb.Cell,
    transforms: list[kdb.ICplxTrans],
    lef_macros: dict[str, tuple[str, dict[str, list[dict[str, Any]]]]],
    layers: dict[Pair, int],
) -> bool:
    """Whether the cell type has a complete LEF interface, repeated placements
    that keep rectangles and sizes, and enough routing to matter."""
    pins = lef_macros.get(cell.name, ("", {}))[1]
    if len(transforms) < walk.MIN_PLACEMENTS or not pins or not all(pins.values()):
        return False
    if any(abs(t.mag - 1.0) >= 1e-9 or abs(t.angle % 90.0) >= 1e-9 for t in transforms):
        return False
    import klayout.db as kdb

    regions = (kdb.Region(cell.begin_shapes_rec(i)) for i in layers.values())
    return sum(r.count() for r in regions) >= max(walk.MIN_INTERIOR_SHAPES, 1)


def _flat(region: kdb.Region) -> kdb.Region:
    """``region`` detached from the layout, with its shapes kept as drawn.

    A region built from a shape iterator reads the layout when it is used, so
    it has to be materialized before the layout changes underneath it.
    """
    region.merged_semantics = False
    region.flatten()
    return region


def _read_interior(
    cell: kdb.Cell, layers: dict[Pair, int], transforms: list[kdb.ICplxTrans]
) -> _Interior:
    import klayout.db as kdb

    drawn: dict[Pair, kdb.Region] = {}
    merged: dict[Pair, kdb.Region] = {}
    hull = kdb.Box()
    for pair, index in layers.items():
        drawn[pair] = _flat(kdb.Region(cell.begin_shapes_rec(index)))
        merged[pair] = drawn[pair].merged()
        hull += drawn[pair].bbox()
    return _Interior(transforms, drawn, merged, hull.enlarged(2, 2))


def _surroundings(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    layers: dict[Pair, int],
    interiors: dict[int, _Interior],
    abstracted: Iterable[int],
    probes: int,
) -> dict[int, dict[Any, kdb.Region]]:
    """What reaches into each cell type's footprint, over all of its
    placements, in the cell's own frame. Keys are layer pairs for outside
    geometry, ``("label", i)`` for labels that name a net on ``metals[i]``,
    and ``"probe"`` for any instance's pin probe points."""
    import klayout.db as kdb

    partners = walk.partners(deck)
    wanted = {
        pair: index
        for found in partners.values()
        for pair in found
        if (index := layout.find_layer(*pair)) is not None
    }
    labels = {
        i: index
        for i, pair in enumerate(deck.metal_labels[: len(deck.metals)])
        if pair is not None and (index := layout.find_layer(*pair)) is not None
    }
    hidden, black_boxes = list(interiors), list(abstracted)
    placements = [
        (cell_index, trans, interior.hull.transformed(trans))
        for cell_index, interior in interiors.items()
        for trans in interior.transforms
    ]
    neighbours = _touching([box for *_, box in placements])

    outside: dict[int, dict[Any, kdb.Region]] = {
        cell_index: defaultdict(kdb.Region) for cell_index in interiors
    }
    # Lift the interiors off their drawn layers while querying, so reading what
    # is around them never walks them (``unselect_cells`` alone still does).
    # What stays drawn under them is only cells shared with the outside.
    ghosts = [(index, layout.layer()) for index in layers.values()]
    lifted = [*hidden, *_private_descendants(layout, set(hidden))]
    for cell_index in lifted:
        _lift(layout.cell(cell_index), ghosts)
    ghost_of = dict(ghosts)
    for number, (cell_index, trans, box) in enumerate(placements):
        inverse = trans.inverted()
        found = outside[cell_index]
        beside = [placements[other][:2] for other in neighbours[number]]
        for pair, index in wanted.items():
            ghost = ghost_of.get(index, index)
            region = _around(layout, top_cell, box, (index, ghost), hidden, beside)
            if not region.is_empty():
                found[pair] += region.transformed(inverse)
        shapes = top_cell.begin_shapes_rec_touching(probes, box)
        found["probe"] += _flat(kdb.Region(shapes)).transformed(inverse)
        for i, index in labels.items():
            shapes = top_cell.begin_shapes_rec_touching(index, box)
            shapes.unselect_cells(black_boxes)
            named = walk.at_texts(kdb.Texts(shapes))
            if not named.is_empty():
                found[("label", i)] += named.transformed(inverse)
    for cell_index in lifted:
        _put_back(layout.cell(cell_index), ghosts)
    for _index, ghost in ghosts:
        layout.delete_layer(ghost)
    return outside


def _around(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    box: kdb.Box,
    indexes: tuple[int, int],
    hidden: Sequence[int],
    beside: Sequence[tuple[int, kdb.ICplxTrans]],
) -> kdb.Region:
    """One layer's geometry touching ``box``: the parent's and that of the
    cells nothing is pruned from, then each neighbouring instance's in
    ``beside``. ``indexes`` are the drawn layer and its ghost."""
    import klayout.db as kdb

    shapes = top_cell.begin_shapes_rec_touching(indexes[0], box)
    shapes.unselect_cells(hidden)
    region = _flat(kdb.Region(shapes))
    for cell_index, trans in beside:
        near = box.transformed(trans.inverted())
        for layer_index in set(indexes):
            cell = layout.cell(cell_index)
            shapes = cell.begin_shapes_rec_touching(layer_index, near)
            region += _flat(kdb.Region(shapes)).transformed(trans)
    return region


def _lift(cell: kdb.Cell, ghosts: Sequence[tuple[int, int]]) -> None:
    """Move the cell's routing to the ghost layers, leaving its labels."""
    import klayout.db as kdb

    for index, ghost in ghosts:
        cell.swap(index, ghost)
        for label in cell.shapes(ghost).each(kdb.Shapes.STexts):
            cell.shapes(index).insert(label)


def _put_back(cell: kdb.Cell, ghosts: Sequence[tuple[int, int]]) -> None:
    """Undo :func:`_lift`, discarding whatever was drawn in its place."""
    for index, ghost in ghosts:
        cell.shapes(index).clear()
        cell.swap(index, ghost)


def _touching(boxes: list[kdb.Box]) -> list[list[int]]:
    """For each box, the indexes of the others that touch it."""
    found: list[list[int]] = [[] for _ in boxes]
    order = sorted(range(len(boxes)), key=lambda i: boxes[i].left)
    for position, i in enumerate(order):
        for j in order[position + 1 :]:
            if boxes[j].left > boxes[i].right:
                break
            if boxes[i].touches(boxes[j]):
                found[i].append(j)
                found[j].append(i)
    return found


def _seeds(
    deck: ExtractionDeck,
    interior: _Interior,
    outside: dict[Any, kdb.Region],
    covers: list[tuple[Pair, kdb.Region]],
) -> dict[Pair, kdb.Region]:
    """Per layer, what marks a cluster of ``interior`` as observable."""
    import klayout.db as kdb

    partners = walk.partners(deck)
    seeds: dict[Pair, kdb.Region] = {}
    for pair in interior.merged:
        seed = outside["probe"].dup()
        for other in partners[pair]:
            if other in outside:
                seed += outside[other]
        for i, metal in enumerate(deck.metals):
            if metal == pair and ("label", i) in outside:
                seed += outside[("label", i)]
        seeds[pair] = seed
    for pair, cover in covers:
        if pair not in seeds:
            continue
        for trans in interior.transforms:
            near = cover.interacting(kdb.Region(interior.hull.transformed(trans)))
            seeds[pair] += near.transformed(trans.inverted())
    return seeds


def _set_aside(
    layout: kdb.Layout,
    layers: dict[Pair, int],
    interiors: dict[int, _Interior],
    retained: dict[int, dict[Pair, kdb.Region]],
) -> PrunedInteriors:
    """Rewrite each cell type that has something to drop so that its routing
    is just the kept shapes, drawn flat in the cell itself. The originals move
    to ghost layers of the same cells, which keeps every bounding box and name
    as it was until they move back."""
    dropped = _dropped(interiors, retained)
    if not dropped:
        return UNPRUNED
    sides = {pair: layout.layer() for pair in layers}
    ghosts = [(index, layout.layer()) for index in layers.values()]
    private = _private_descendants(layout, set(dropped))
    copies: dict[int, int] = {}
    for cell_index in [*dropped, *private]:
        _lift(layout.cell(cell_index), ghosts)
        for instance in list(layout.cell(cell_index).each_inst()):
            if instance.cell_index not in private:
                child = instance.cell_index
                instance.cell_index = _copy_of(layout, child, copies, ghosts)
    for cell_index, regions in dropped.items():
        cell = layout.cell(cell_index)
        for pair, index in layers.items():
            drawn = interiors[cell_index].drawn[pair]
            cell.shapes(index).insert(drawn.interacting(retained[cell_index][pair]))
            cell.shapes(sides[pair]).insert(regions[pair])
    hidden = [*dropped, *private, *copies.values()]
    return PrunedInteriors(sides, ghosts, hidden, copies)


def _dropped(
    interiors: dict[int, _Interior], retained: dict[int, dict[Pair, kdb.Region]]
) -> dict[int, dict[Pair, kdb.Region]]:
    """The shapes outside the kept clusters, for each cell type that has any."""
    found: dict[int, dict[Pair, kdb.Region]] = {}
    for cell_index, kept in retained.items():
        drawn = interiors[cell_index].drawn
        regions = {p: region.not_interacting(kept[p]) for p, region in drawn.items()}
        if not all(region.is_empty() for region in regions.values()):
            found[cell_index] = regions
    return found


def _copy_of(
    layout: kdb.Layout,
    child_index: int,
    copies: dict[int, int],
    ghosts: Sequence[tuple[int, int]],
) -> int:
    """A routing-free copy of a child shared with a cell that keeps its routing,
    made once and recorded in ``copies`` (original -> copy)."""
    if child_index not in copies:
        name = layout.unique_cell_name(f"{layout.cell(child_index).name}$pruned")
        copies[child_index] = layout.create_cell(name).cell_index()
        copy = layout.cell(copies[child_index])
        for index in list(layout.layer_indexes()):
            shapes = layout.cell(child_index).shapes(index)
            if not shapes.is_empty():
                copy.shapes(index).insert(shapes)
        for instance in list(layout.cell(child_index).each_inst()):
            array = instance.cell_inst.dup()
            array.cell_index = _copy_of(layout, instance.cell_index, copies, ghosts)
            copy.insert(array)
        _lift(copy, ghosts)
    return copies[child_index]


def _private_descendants(layout: kdb.Layout, roots: set[int]) -> set[int]:
    """The cells called only from ``roots`` or from other such cells, so their
    routing can be hidden in place."""
    private = {child for root in roots for child in layout.cell(root).called_cells()}
    private -= roots
    while True:
        shared = {
            cell_index
            for cell_index in private
            if any(
                parent not in roots and parent not in private
                for parent in layout.cell(cell_index).each_parent_cell()
            )
        }
        if not shared:
            return private
        private -= shared
