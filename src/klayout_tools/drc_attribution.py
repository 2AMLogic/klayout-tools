"""Source attribution for ``klt drc`` violations (per-instance ownership, and
the geometry-based grid-marker rule of issue #6447).

Split out of :mod:`klayout_tools.drc` to satisfy the per-file size ratchet, the same way
:mod:`klayout_tools.drc_layer_selection` was. It answers one question for every recorded
violation: *which placed instance owns it?* -- reported as the ``"source_cell"`` /
``"source_path"`` pair (both ``None`` when no single placement can be named; the
caller's top-cell attribution is then the only honest answer).

The curated engine uses these attribution rules:

- :func:`attribute_to_instance` -- the containment lookup: the innermost
  placement whose bounding box wholly contains the violation's ``bbox``. Right
  for a violation that sits *inside* one placement (a width or area fault),
  but containment alone only says where the marker *landed*: a vertex marker
  can land on a child's boundary without the child having drawn anything
  there, and a marker on a *derived* polygon can leave the bbox of the
  placement that drew it altogether.
- :func:`attribute_marker` -- the rule for other markers (issue #9548): the
  innermost containing placement that owns a source shape of the marker,
  unless a deeper placement owns all of them. That placement is also the
  answer when no containing placement owns any.
- clipped-operand spacing -- the deepest placement enclosing the
  source shapes of both measured edges in a clipped-operand spacing pair.
- :func:`attribute_grid_marker` -- the rule for ``"ongrid"`` point markers on a
  physical layer (issue #6447). The check runs on the *merged* region, whose
  boundary gains T-vertices where one shape's edge crosses another's. A
  top-level shape with an off-grid edge overlapping an on-grid child therefore
  produced a marker on the child's boundary, and bbox containment named the
  child although the child drew nothing off-grid. The marker is instead
  attributed to the placement whose *own source edges* supply the offending
  coordinate(s) at that point, and to no one when that evidence is absent,
  conflicting, or unprovable.

No rule touches detection: the merged region stays the source of truth
for *what* is reported; this module only decides who it is filed under.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from .decks import DerivedLayer
from .drc_butted_enclosed_spec import ButtedDiffusionSpec
from .drc_check_kinds import _GRID_CHECKS
from .drc_operand_spec import OperandSpec
from .drc_poly_res import PolyResSpec

#: ``(source_cell, source_path)`` -- both ``None`` when unattributed.
Attribution = tuple[str | None, list[str] | None]

#: One placed instance whose bbox touches a marker: the instance-name path
#: from the checked cell's direct child down to it (inclusive), the instanced
#: cell, the transforms from its own and its parent placement's coordinates to
#: the checked cell's, and the instance's bbox in the checked cell's.
_Candidate = tuple[list[str], Any, Any, Any, Any]

#: One placed occurrence of a shape's owning cell: the cell-name chain from the
#: checked cell's direct child down to the cell holding the shape (empty for a
#: shape drawn in the checked cell itself), and the accumulated transform that
#: pins *which* placement of that chain it is. Names alone cannot tell two
#: placements of one definition apart; the transform can.
_Origin = tuple[tuple[str, ...], str]

#: Per axis (``"x"``: supplied by a vertical edge, ``"y"``: by a horizontal
#: one), the origins owning a source edge through the marker at that coordinate.
_Evidence = dict[str, set[_Origin]]


def attribute_to_instance(top_cell: Any, bbox: Any) -> Attribution:
    """Map a violation ``bbox`` (in ``top_cell`` coordinates) back to the
    innermost placed instance whose own bounding box fully contains it.

    Returns a ``(source_cell, source_path)`` pair. ``source_cell`` is the
    cell-definition name of that innermost instance and ``source_path`` is the chain of
    cell names from ``top_cell``'s direct child down to it (inclusive). Both are
    ``None`` when no single placed instance contains ``bbox`` -- i.e. the violation is
    top-level geometry, or its bbox straddles an instance boundary (a spacing/enclosure
    violation *between* two placements belongs to neither), so the caller's top-cell
    attribution is the only honest answer.

    This never touches the flattened geometry the check actually ran on: it
    is a pure, additive lookup over the instance tree, spatially restricted
    to ``bbox`` via ``Cell.begin_instances_rec_touching`` so it stays cheap
    even for macros with hundreds of thousands of placements. The instance
    tree is walked depth-first by KLayout; among every candidate whose world
    bbox contains the violation, the *deepest* one (longest instance path)
    wins, with a deterministic tie-break (smallest world-bbox area, then
    lexicographic path) so repeated runs and different KLayout builds agree.

    Containment alone only says where the marker *landed*; the curated
    engine's own rule is :func:`attribute_marker`, which asks who drew it.
    """
    best = min(_touching(top_cell, bbox, contain=True), key=_innermost, default=None)
    if best is None:
        return None, None
    return best[0][-1], best[0]


def _touching(top_cell: Any, bbox: Any, contain: bool = False) -> Iterator[_Candidate]:
    """Every placed instance under ``top_cell`` whose own bounding box touches
    ``bbox``, in KLayout's depth-first order -- or only those that fully
    contain it when ``contain`` is set.

    ``begin_instances_rec_touching`` over-returns edge-touching neighbours,
    so full containment is never implied. A placement's subtree can hold a
    shape touching ``bbox`` only if the placement's own bbox touches it, so
    the unrestricted walk visits every placement that can own any of it.
    """
    it = top_cell.begin_instances_rec_touching(bbox)
    while not it.at_end():
        inst_cell = it.inst_cell()
        parent = it.trans()
        trans = parent * it.inst_trans()
        world = trans * inst_cell.bbox()
        if contain and not _holds_box(world, bbox):
            it.next()
            continue
        path = [ie.inst().cell.name for ie in it.path()]
        path.append(inst_cell.name)
        it.next()
        yield path, inst_cell, trans, parent, world


def _holds_box(world: Any, bbox: Any) -> bool:
    """Whether the closed box ``world`` contains the closed box ``bbox``."""
    return (
        world.left <= bbox.left
        and world.bottom <= bbox.bottom
        and world.right >= bbox.right
        and world.top >= bbox.top
    )


def _holds(candidate: _Candidate, bbox: Any) -> bool:
    """Whether a placed instance's own bounding box fully contains ``bbox``."""
    return _holds_box(candidate[4], bbox)


def _innermost(candidate: _Candidate) -> tuple[int, int, list[str]]:
    """Sort key preferring the deepest placement, then the smallest world
    bbox, then the lexicographic path: a total order, so the same answer comes
    out whichever instance KLayout's walk happens to visit first."""
    path, _, _, _, world = candidate
    return -len(path), world.width() * world.height(), path


def attribute_marker(rule: Any, cell: Any, bbox: Any) -> Attribution:
    """The ``(source_cell, source_path)`` for a non-``"ongrid"`` marker of
    ``rule`` whose bounding box ``bbox`` is in the checked ``cell``'s
    coordinates: the placed instance that *owns* the marker (issue #9548).

    A placement owns the marker when a shape drawn in it, on one of the layers
    the rule measures (:func:`_source_layers`), touches ``bbox``. Containment
    -- :func:`attribute_to_instance`'s order -- then decides which owner is
    named, and who drew the marker decides whether containment is believed:

    - the innermost instance whose bbox holds the marker **and** that owns a
      source shape of it. An instance that drew none of it is skipped, however
      well its bbox fits: a child whose bbox spans a gap, or a sibling
      container that a derived polygon strayed into (sky130's endcap probe
      zone reaches 0.13 um past the diffusion, so it can leave the cell that
      drew it).
    - that instance is traded for the deeper one that owns *all* of the
      marker's source shapes when there is one (:func:`_single_owner_chain`):
      a marker that left its owner's bbox is still the owner's own. Shapes
      drawn elsewhere -- a top-level wire over a macro's via, say -- keep the
      containing instance, as before.
    - when no containing instance owns any of the marker, that single owner
      is the answer on its own.

    When no placement is named, the pair is ``None``: the marker is owed to geometry
    drawn in the checked cell itself, its source shapes lie under more than one of the
    checked cell's direct placements and no instance contains it, or nothing on the
    rule's layers touches it at all. No bounding-box fallback is applied, so a waiver
    cannot reach such a marker through a cell that drew none of it.
    """
    layers = _layer_indexes(cell.layout(), rule)
    if not layers:
        # No measured layer is in the stream, so ownership cannot be looked
        # up -- nor can this rule have drawn anything. Keep the old answer.
        return attribute_to_instance(cell, bbox)
    touching = list(_touching(cell, bbox))

    def owns(candidate: _Candidate) -> bool:
        return _owns_shapes(candidate[1], candidate[2].inverted() * bbox, layers)

    innermost = next(
        (
            candidate
            for candidate in sorted(
                (c for c in touching if _holds(c, bbox)), key=_innermost
            )
            if owns(candidate)
        ),
        None,
    )
    if innermost is not None and not _single_owner_chain(
        cell, innermost, touching, bbox, layers, owns
    ):
        return innermost[0][-1], innermost[0]  # nothing below it owns all alone
    chain = _single_owner_chain(cell, None, touching, bbox, layers, owns)
    if innermost is not None and not _same_placement(
        _chain_hop(chain, len(innermost[0])), innermost
    ):
        # A source shape lies outside `innermost`'s subtree (a top-level wire
        # over a macro's via, say): it stays the container, as before.
        return innermost[0][-1], innermost[0]
    if not chain:
        return None, None
    return chain[-1][0][-1], chain[-1][0]


def _derived_geometry_layers(derived: DerivedLayer) -> set[tuple[int, int]]:
    """Drawn layers that supply geometry to a derived region."""
    layers = {derived.base, *derived.implicit_exclude}
    if derived.mode in ("sized_intersection", "union", "implicit_implant") and (
        derived.intersect_with is not None
    ):
        layers.add(derived.intersect_with)
    return layers


def _source_layers(rule: Any) -> tuple[tuple[int, int], ...]:
    """The drawn layers a ``rule`` marker is made of: what the checked region
    is built from and, for a two-layer rule, its other operand.

    A derived region contributes the layers its derivation takes geometry from --
    ``base``, plus ``intersect_with`` where the mode clips or joins it -- and not
    ``rule.layer``, which on a derived rule is only the reporting name; a
    butted-enclosure rule (issue #11309) adds the cut and the butted implant to
    that. A layer that merely *selects* whole polygons or edges (a voltage marker,
    the poly that scopes ``gate_endcap``, a well context, the zone a
    ``"scope_other"`` rule selects with, issue #11285, the other implant of a
    butted pair) forms no part of a marker and is deliberately absent; a
    ``"scope_other"`` marker is made of the raw ``layer`` shapes its selected
    polygons are measured against.
    """
    derived = rule.derived_layer
    operand = rule.region_spec
    if isinstance(operand, (OperandSpec, PolyResSpec)):
        layers = set(operand.geometry_layers())
    elif isinstance(operand, ButtedDiffusionSpec):
        layers = {rule.layer, *operand.geometry_layers()}
    elif derived is None or derived.mode == "scope_other":
        layers = {rule.layer}
    else:
        layers = _derived_geometry_layers(derived)
    if rule.other_layer is not None:
        layers.add(rule.other_layer)
    other = rule.other_derived_layer
    if other is not None:
        layers.update(_derived_geometry_layers(other))
    return tuple(layers)


def _layer_indexes(layout: Any, rule: Any) -> list[int]:
    """``layout.find_layer`` for every :func:`_source_layers` entry that is
    in the stream."""
    return [
        index
        for index in (layout.find_layer(*layer) for layer in _source_layers(rule))
        if index is not None
    ]


def _owns_shapes(cell: Any, box: Any, layers: list[int], own: bool = False) -> bool:
    """Whether a drawn shape on one of ``layers`` touches ``box`` (in
    ``cell``'s coordinates), searching ``cell`` and every cell placed below it
    -- or ``cell`` itself alone when ``own`` is set.

    Touching is enough: an edge pair or a derived polygon lies on the boundary
    of the shapes it was measured on. A text is not drawn geometry -- it forms
    no marker, so it owns none.
    """
    import klayout.db as kdb

    it = kdb.RecursiveShapeIterator(cell.layout(), cell, layers, box)
    it.shape_flags = kdb.Shapes.SBoxes | kdb.Shapes.SPolygons | kdb.Shapes.SPaths
    if own:
        it.max_depth = 0
    return not it.at_end()


def _children(
    touching: list[_Candidate], names: list[str], parent: Any
) -> dict[tuple[tuple[str, ...], Any], _Candidate]:
    """The direct child placements, among ``touching``, of the placement at
    path ``names`` and transform ``parent`` -- keyed by path and transform,
    so two *identical* placements (one cell, one spot) are one: they draw the
    same shapes."""
    return {
        (tuple(candidate[0]), candidate[2]): candidate
        for candidate in touching
        if len(candidate[0]) == len(names) + 1
        and candidate[0][:-1] == names
        and candidate[3] == parent
    }


def _chain_hop(chain: list[_Candidate], depth: int) -> _Candidate | None:
    """The placement at ``depth`` hops below the checked cell -- ``depth`` is
    1 for a direct child -- or ``None`` when the chain stops above it."""
    return chain[depth - 1] if 0 < depth <= len(chain) else None


def _same_placement(first: _Candidate | None, second: _Candidate | None) -> bool:
    """Whether two walk entries name one placement. Transform equality is
    what tells two placements of one cell definition apart."""
    return (
        first is not None
        and second is not None
        and first[0] == second[0]
        and first[2] == second[2]
    )


def _single_owner_chain(
    top_cell: Any,
    start: _Candidate | None,
    touching: list[_Candidate],
    bbox: Any,
    layers: list[int],
    owns: Callable[[_Candidate], bool],
) -> list[_Candidate]:
    """One placement per level below ``start`` (the checked cell itself when
    ``None``): the single child whose subtree owns a source shape touching
    ``bbox``, then the single such child below it, and so on.

    The walk stops where the owners fork -- no single child owns, or the cell draws
    a source shape of its own -- so every placement it returns has a subtree
    holding *all* of the marker's source shapes that lie below ``start``.
    """
    import klayout.db as kdb

    cell = top_cell if start is None else start[1]
    names: list[str] = [] if start is None else start[0]
    parent = kdb.Trans() if start is None else start[2]
    chain: list[_Candidate] = []
    while True:
        owning = [
            candidate
            for candidate in _children(touching, names, parent).values()
            if owns(candidate)
        ]
        if len(owning) != 1 or _owns_shapes(
            cell, parent.inverted() * bbox, layers, own=True
        ):
            return chain
        chain.append(owning[0])
        cell, names, parent = owning[0][1], owning[0][0], owning[0][2]


def attribute_violation(rule: Any, cell: Any, bbox: Any) -> Attribution:
    """The ``(source_cell, source_path)`` for one violation of ``rule`` found
    under the checked ``cell``: the scoped geometry rule for a native
    physical-layer ``"ongrid"`` point marker (:func:`attribute_grid_marker`),
    the ownership rule (:func:`attribute_marker`) for everything else."""
    if _is_scoped_grid_marker(rule, bbox):
        return attribute_grid_marker(rule, cell, bbox.left, bbox.bottom)
    return attribute_marker(rule, cell, bbox)


def _is_scoped_grid_marker(rule: Any, bbox: Any) -> bool:
    """Whether ``bbox`` is the single-point marker of a native ``"ongrid"``
    rule on a physical layer -- the only shape this module's edge rule
    covers. A ``derived_layer`` rule checks a region built by boolean
    derivation rather than a drawn layer, so its markers have no source edge
    on ``rule.layer`` to inspect; they take the ownership rule like every
    other marker. A non-point ``bbox`` is not a vertex marker."""
    return (
        rule.check in _GRID_CHECKS
        and rule.derived_layer is None
        and bbox.left == bbox.right
        and bbox.bottom == bbox.top
    )


def attribute_grid_marker(rule: Any, cell: Any, x: int, y: int) -> Attribution:
    """Attribute the ``"ongrid"`` marker at ``(x, y)`` (checked-cell dbu) to
    the one placement whose own source edges supply its offending
    coordinate(s), else to no one.

    Both fields are ``None`` together, or are the existing cell name and
    instance-name path types. A top-level origin (the marker is owed to
    geometry drawn in the checked cell itself) is ``None``, exactly as before.
    """
    origin = _grid_marker_origin(rule, cell, x, y)
    if origin is None or not origin[0]:
        return None, None
    path = list(origin[0])
    return path[-1], path


def _grid_dbu(rule: Any, dbu: float) -> int | None:
    """``rule.grid_um`` in whole database units -- the integer grid
    ``_run_grid_check`` handed ``Region.grid_check`` -- or ``None`` when the
    rule has no grid or it is finer than one database unit (every coordinate
    is then on-grid and no marker exists to attribute)."""
    if rule.grid_um is None:
        return None
    grid = round(rule.grid_um / dbu)
    return grid if grid >= 1 else None


def _grid_marker_origin(rule: Any, cell: Any, x: int, y: int) -> _Origin | None:
    """The single :data:`_Origin` owning the marker at ``(x, y)``, or ``None``
    when the evidence does not name exactly one."""
    layout = cell.layout()
    layer_index = layout.find_layer(*rule.layer)
    grid = _grid_dbu(rule, layout.dbu)
    if layer_index is None or grid is None:
        return None
    evidence = _edge_evidence(layout, cell, layer_index, x, y)
    if evidence is None:
        return None
    axes = [axis for axis, value in (("x", x), ("y", y)) if value % grid != 0]
    return _single_origin(evidence, axes)


def _single_origin(evidence: _Evidence, axes: list[str]) -> _Origin | None:
    """The one origin supplying *every* offending axis, else ``None``.

    An offending axis with no source edge is incomplete evidence; two or more
    origins -- across axes (an edge from one placement, the crossing
    coordinate from another) or within one (overlapping placements both
    drawing an edge there) -- are conflicting evidence. Neither is guessed at.
    """
    if not axes or any(not evidence[axis] for axis in axes):
        return None
    origins = set().union(*(evidence[axis] for axis in axes))
    if len(origins) != 1:
        return None
    return next(iter(origins))


def _edge_evidence(
    layout: Any, cell: Any, layer_index: int, x: int, y: int
) -> _Evidence | None:
    """Source edges through the point ``(x, y)`` on ``layer_index``, grouped by
    the axis each one supplies and the placement that owns it.

    The shape search is spatially restricted to the point, so it stays cheap
    on a chip-scale hierarchy; shapes are taken in checked-cell coordinates
    through their full instance transform, i.e. exactly as the checked region
    read them. ``None`` means the geometry at the point cannot be proven
    (a non-Manhattan edge passes through it): the caller treats that as
    unattributed rather than reading evidence off a partial picture.
    """
    import klayout.db as kdb

    evidence: _Evidence = {"x": set(), "y": set()}
    it = kdb.RecursiveShapeIterator(layout, cell, layer_index, kdb.Box(x, y, x, y))
    while not it.at_end():
        polygon = it.shape().polygon  # `None` for text and other non-polygons
        if polygon is not None:
            origin = (
                tuple(ie.inst().cell.name for ie in it.path()),
                it.trans().to_s(),
            )
            if not _add_edge_evidence(
                evidence, polygon.transformed(it.trans()), origin, x, y
            ):
                return None
        it.next()
    return evidence


def _add_edge_evidence(
    evidence: _Evidence, polygon: Any, origin: _Origin, x: int, y: int
) -> bool:
    """Record ``origin`` for each edge of ``polygon`` through ``(x, y)``: a
    horizontal edge supplies the Y coordinate, a vertical one the X. Returns
    ``False`` on a diagonal edge through the point -- diagonal attribution is
    out of scope, so the point's ownership is unprovable."""
    for edge in polygon.each_edge():
        if not _edge_contains(edge, x, y):
            continue
        if edge.dx() == 0 and edge.dy() == 0:
            continue  # a zero-length edge supplies no coordinate
        if edge.dy() == 0:
            evidence["y"].add(origin)
        elif edge.dx() == 0:
            evidence["x"].add(origin)
        else:
            return False
    return True


def _edge_contains(edge: Any, x: int, y: int) -> bool:
    """Whether ``(x, y)`` lies on the closed segment of ``edge``: endpoints
    count, because a source *corner* is exactly where an edge's own offending
    coordinate becomes a vertex."""
    p1, p2 = edge.p1, edge.p2
    return (
        min(p1.x, p2.x) <= x <= max(p1.x, p2.x)
        and min(p1.y, p2.y) <= y <= max(p1.y, p2.y)
        and (p2.x - p1.x) * (y - p1.y) == (p2.y - p1.y) * (x - p1.x)
    )
