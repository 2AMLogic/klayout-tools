"""``DrcRule.region_spec``: checks on a clipped operand region (issue #11358).

sky130's precision-poly-resistor rules are written over an operand that is
a boolean clip of two or three drawn layers -- ``poly.and(poly_rs).and(rpm)``
(``rpm.4``/``rpm.5``), ``licon.and(poly.interacting(poly_rs).and(rpm))``
(``licon.2b``/``.2c``/``.2d``) -- and
``rpm.8`` is an edge difference, ``(rpm.and(poly)).edges.not(poly.edges)``.
``DerivedLayer`` clips one layer to one other and otherwise selects whole
polygons, and the two-layer checks skip when the enclosing layer is absent,
so none of these could be transcribed before. This module adds four
``DrcRule.check`` kinds that share one operand builder,
:class:`OperandSpec`, and resolve their own layers like the two-mask checks
do (:mod:`klayout_tools.drc_two_mask`):

- ``"operand_enclosed"`` -- ``other_layer`` encloses the operand by
  ``threshold_dbu``. A cover that is absent from the stream is an empty
  region: every operand polygon then escapes and is reported, which is the
  defect (a marked resistor with no ``psdm``).
- ``"edge_straddle"`` -- each edge of ``layer & other_layer`` that is not an
  edge of ``other_layer`` itself is one violation: ``other_layer`` crosses
  the boundary of ``layer``. ``threshold_dbu`` is unused.
- ``"edge_length_space"`` -- the operand's edges of length
  ``edge_length_um`` keep ``threshold_dbu`` from each other.
- ``"operand_separation"`` -- the operand keeps ``threshold_dbu`` from
  ``other_layer`` minus the operand, or from its other polygons when
  ``other_layer`` is unset. With ``edge_length_um`` set, a pair whose two
  edges both have that length is left to ``"edge_length_space"``. With
  ``slot_length_um`` set, the operand's slots are its polygons with an edge of
  that length: without ``other_layer`` only the slots are spaced from each
  other, and with it each slot is also spaced from the operand's non-slots.

Every layer the operand reads must be present for the rule to run; absent
input layers are recorded like any other rule's skip. A rule with nothing to
measure in any selected top cell (an empty operand, no edge of the selected
length for ``"edge_length_space"``, no slot for slot-to-slot separation) is
inapplicable. Distances rescale with the layout's database unit, a half unit
rounding up as in KLayout DRC.

Split out of :mod:`klayout_tools.drc` to respect its per-file size ratchet.
The deck-owned descriptor, :class:`OperandSpec`, is declared in
:mod:`klayout_tools.drc_operand_spec` so that ``DrcRule`` can name its type
at runtime, and is re-exported here.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from ._drc_edge_pair_hull import _edge_pair_hull_points
from .drc_attribution import Attribution
from .drc_check_kinds import (
    _OPERAND_CHECKS as OPERAND_CHECKS,
)
from .drc_check_kinds import (
    EDGE_LENGTH_SPACE,
    EDGE_STRADDLE,
    OPERAND_ENCLOSED,
    OPERAND_SEPARATION,
)
from .drc_edge_band import _foundry_dbu
from .drc_operand_spec import OperandSpec

#: Each step carries the cell name and the transform relative to its parent,
#: including offsets for array members.
_PlacementPath = tuple[tuple[str, str], ...]

#: Kinds whose checked region is built from an :class:`OperandSpec`.
_SPEC_CHECKS = frozenset({OPERAND_ENCLOSED, EDGE_LENGTH_SPACE, OPERAND_SEPARATION})

#: ``DrcRule`` fields that reshape a checked region or its result. These
#: checks read the drawn layers as they are, so setting one is a
#: deck-authoring error rather than something to ignore.
_UNSUPPORTED_FIELDS = (
    "derived_layer",
    "layer_selection",
    "other_layer_selection",
    "other_layer_subtract",
    "net_spec",
    "text_exempt",
    "band_spec",
    "butted_spec",
    "extension_spec",
    "via_side_overlap_spec",
    "require_containment",
    "threshold_max_dbu",
)


def spec_of(rule: Any) -> OperandSpec | None:
    """``rule.region_spec`` when it is an :class:`OperandSpec`, else ``None``
    (the field is shared with the region rules, issue #3587)."""
    spec = rule.region_spec
    return spec if isinstance(spec, OperandSpec) else None


def required_layers(rule: Any) -> set[tuple[int, int]]:
    """Layers whose absence leaves ``rule`` nothing to measure.

    The cover of ``"operand_enclosed"`` is deliberately not among them: run
    with an empty cover it reports every escape, so an absent cover hides a
    finding rather than making the rule vacuous
    (:func:`klayout_tools.drc._vacuity_layers`).
    """
    if rule.check == EDGE_STRADDLE:
        return {rule.layer, rule.other_layer}
    spec = spec_of(rule)
    assert spec is not None
    layers = set(spec.layers())
    if rule.check == OPERAND_SEPARATION and rule.other_layer is not None:
        layers.add(rule.other_layer)
    return layers


#: Per kind, what else the declaration must carry: whether ``region_spec``
#: is required, forbidden or merely allowed, and which layer inputs.
_DECLARATION = {
    OPERAND_ENCLOSED: (True, ("other_layer",)),
    EDGE_LENGTH_SPACE: (True, ("edge_length_um",)),
    OPERAND_SEPARATION: (True, ()),
    EDGE_STRADDLE: (False, ("other_layer",)),
}


def _reject(rule: Any, problem: str) -> None:
    from .drc import DrcError  # local: `drc` imports this module

    raise DrcError(f"rule '{rule.id}': check '{rule.check}' {problem}")


def validate_operand_rule(rule: Any) -> None:
    """Reject an operand rule that is malformed or cannot be answered as
    asked. Same "fail loudly with the rule id" contract as
    ``drc._validate_derived_layer``."""
    spec = spec_of(rule)
    if spec is None and rule.check not in OPERAND_CHECKS:
        return  # not an operand rule
    if rule.check not in OPERAND_CHECKS:
        kinds = ", ".join(sorted(_SPEC_CHECKS))
        _reject(rule, f"takes no OperandSpec region_spec (only {kinds} do)")
    for name in _UNSUPPORTED_FIELDS:
        if getattr(rule, name):
            _reject(rule, f"rejects {name}")
    wants_spec, needs = _DECLARATION[rule.check]
    if wants_spec and spec is None:
        _reject(rule, "requires an OperandSpec region_spec")
    if not wants_spec and spec is not None:
        _reject(rule, "takes no OperandSpec region_spec")
    if getattr(spec, "slot_length_um", None) and rule.check != OPERAND_SEPARATION:
        _reject(rule, "takes no slot_length_um")
    for name in needs:
        missing = getattr(rule, name, None) is None and (
            name != "edge_length_um" or getattr(spec, "edge_length_um", None) is None
        )
        if missing:
            _reject(rule, f"requires {name}")


def operand_fields(rule: Any, nominal_dbu_um: float) -> dict[str, Any]:
    """``--list-rules`` JSON for an :class:`OperandSpec` ``region_spec``: an
    object naming its layers and, when set, its edge length in um. Empty for
    a rule without one, so no other rule's JSON changes."""
    spec = spec_of(rule)
    if spec is None:
        return {}
    operand: dict[str, Any] = {"clip": [list(layer) for layer in spec.clip]}
    if spec.select is not None:
        operand["select"] = [list(layer) for layer in spec.select]
    if spec.edge_length_um is not None:
        operand["edge_length_um"] = spec.edge_length_um
    if spec.slot_length_um is not None:
        operand["slot_length_um"] = spec.slot_length_um
    return {"operand": operand}


def _merged(cell: Any, layout: Any, layer: tuple[int, int]) -> Any:
    """``cell``'s recursive shapes on ``layer``, merged (an empty region
    when the layer is absent -- only the cover of ``"operand_enclosed"``
    reaches that)."""
    import klayout.db as kdb

    index = layout.find_layer(*layer)
    if index is None:
        return kdb.Region()
    return kdb.Region(cell.begin_shapes_rec(index)).merged()


def operand_region(cell: Any, layout: Any, spec: OperandSpec) -> Any:
    """The operand of ``spec`` in ``cell``: ``clip`` plain-intersected, then
    clipped to the whole ``select[0]`` polygons that touch ``select[1]``."""
    region = None
    for layer in spec.clip:
        shapes = _merged(cell, layout, layer)
        region = shapes if region is None else region & shapes
    assert region is not None
    if spec.select is not None:
        target, marker = spec.select
        region = region & _merged(cell, layout, target).interacting(
            _merged(cell, layout, marker)
        )
    return region.merged()


def _checked_regions(cell: Any, layout: Any, rule: Any) -> tuple[Any, Any]:
    """The clipped operand and the other drawn region (if the rule names one)."""
    other = (
        _merged(cell, layout, rule.other_layer)
        if rule.other_layer is not None
        else None
    )
    if rule.check == EDGE_STRADDLE:
        return _merged(cell, layout, rule.layer) & other, other
    spec = spec_of(rule)
    assert spec is not None
    return operand_region(cell, layout, spec), other


def _localized_pair_keys(sources: Any, distance: int):
    """Recreate the ordinary markers of whole edge pairs, ignoring pair order."""
    import klayout.db as kdb

    for source in sources.each():
        markers = kdb.Edges(source.first).separation_check(
            kdb.Edges(source.second), distance
        )
        for pair in markers.each():
            yield frozenset((pair.first, pair.second))


def _slots(region: Any, slot_length: int) -> Any:
    """The polygons of ``region`` with an edge of exactly ``slot_length``."""
    return region.interacting(region.edges().with_length(slot_length, False))


def _separation_inputs(operand: Any, other: Any, slot_length: int | None):
    """Yield the two regions ``"operand_separation"`` measures, and whether
    the neighbor is the drawn other layer minus the operand.

    With ``other`` set, a slot length adds the operand's slots against its
    non-slots. The two yields never share a pair of shapes: the first leaves
    the operand, the second stays inside it.
    """
    if other is None:
        yield operand, operand, False
        return
    yield operand, other - operand, True
    if slot_length is not None:
        slots = _slots(operand, slot_length)
        yield slots, operand - slots, False


def _separation_pairs(operand: Any, neighbor: Any, distance: int, length: int | None):
    """Keep the region check's shielded, localized markers, except those made
    by two full edges of the exempt length."""
    pairs = operand.separation_check(neighbor, distance)
    if length is None or pairs.is_empty():
        yield from pairs.each()
        return

    # Whole-edge shielding covers a different span. Classify the unshielded
    # source pairs by exact length, but report the original, shielded markers.
    sources = operand.separation_check(
        neighbor, distance, whole_edges=True, shielded=False
    )
    exempt = set(
        _localized_pair_keys(sources.with_length_both(length, False), distance)
    )
    if exempt:
        # Two different source pairs can collapse to the same corner marker.
        # Keep it if either source edge in a contributing pair is non-exempt.
        exempt.difference_update(
            _localized_pair_keys(sources.with_length(length, True), distance)
        )
    yield from (
        pair
        for pair in pairs.each()
        if frozenset((pair.first, pair.second)) not in exempt
    )


def _measured(
    rule: Any, operand: Any, other: Any, length: int | None, slot_length: int | None
) -> Any:
    """What ``rule`` actually measures of ``operand``: the edges of the
    selected length, the slots, or the whole region. An empty result means
    the rule has nothing to check in this cell."""
    if rule.check == EDGE_LENGTH_SPACE:
        return operand.edges().with_length(length, False)
    if slot_length is not None and other is None:
        return _slots(operand, slot_length)  # slot to slot only
    return operand


def _edge_pairs(
    rule: Any,
    operand: Any,
    other: Any,
    distance: int,
    length: int | None,
    slot_length: int | None,
):
    """Yield measured edge pairs and the kind of boundary on the second side."""
    import klayout.db as kdb

    if rule.check == OPERAND_SEPARATION:
        for region, neighbor, difference in _separation_inputs(
            operand, other, slot_length
        ):
            for pair in _separation_pairs(region, neighbor, distance, length):
                yield pair, difference
        return
    if rule.check == EDGE_STRADDLE:
        pairs = (
            kdb.EdgePair(edge, edge)
            for edge in (operand.edges() - other.edges()).each()
        )
    elif rule.check == OPERAND_ENCLOSED:
        pairs = operand.enclosed_check(other, distance).each()
    else:
        pairs = operand.space_check(distance).each()
    for pair in pairs:
        yield pair, False


def _attribute_spacing(
    rule: Any, cell: Any, pair: Any, *, other_is_difference: bool
) -> Attribution:
    """Find the deepest placement common to the source boundaries of both edges.

    Clipping can form an edge on any operand input. On the boundary of
    ``other - operand``, the drawn other layer faces the measured direction,
    and the edges cut out by the operand face the opposite direction.
    """
    layers = rule.region_spec.geometry_layers()
    first = _spacing_edge_origins(
        cell, pair.first, [(layer, False) for layer in layers]
    )
    peer_layers = [(layer, other_is_difference) for layer in layers]
    if other_is_difference:
        peer_layers.append((rule.other_layer, False))
    second = _spacing_edge_origins(cell, pair.second, peer_layers)
    if not first or not second:
        return None, None

    path: list[str] = []
    for hops in zip(*(first | second), strict=False):
        if len(set(hops)) != 1:
            break
        path.append(hops[0][0])
    return (path[-1], path) if path else (None, None)


def _spacing_edge_origins(
    cell: Any,
    edge: Any,
    layers: list[tuple[tuple[int, int], bool]],
) -> set[_PlacementPath]:
    """Find source placements only when their boundaries cover the measured edge."""
    import klayout.db as kdb

    layout = cell.layout()
    uncovered = kdb.Edges(edge)
    reversed_edge = kdb.Edge(edge.p2, edge.p1)
    origins: set[_PlacementPath] = set()
    for layer, reverse in layers:
        index = layout.find_layer(*layer)
        facing = reversed_edge if reverse else edge
        for origin, segment in _layer_edge_evidence(cell, index, facing):
            uncovered -= segment
            origins.add(origin)
    return origins if uncovered.is_empty() else set()


def _layer_edge_evidence(
    cell: Any, layer_index: int, edge: Any
) -> Iterator[tuple[_PlacementPath, Any]]:
    """Yield overlaps with the measured edge on the merged layer boundary.

    The iterator limits the search to shapes touching the edge's box. Merge
    those shapes to discard internal edges, then trace surviving segments
    back to the drawn polygons in their actual placements.
    """
    import klayout.db as kdb

    region = kdb.Region()
    sources: list[tuple[Any, _PlacementPath]] = []
    it = kdb.RecursiveShapeIterator(cell.layout(), cell, layer_index, edge.bbox())
    while not it.at_end():
        polygon = it.shape().polygon
        if polygon is not None:
            polygon = polygon.transformed(it.trans())
            region.insert(polygon)
            path = tuple(
                (hop.inst().cell.name, hop.specific_cplx_trans().to_s())
                for hop in it.path()
            )
            sources.append((polygon, path))
        it.next()

    boundary = kdb.Edges(edge) & _facing_edges(region.edges().each(), edge)
    if boundary.is_empty():
        return
    for polygon, path in sources:
        overlap = boundary & _facing_edges(polygon.each_edge(), edge)
        if not overlap.is_empty():
            yield path, overlap


def _facing_edges(edges: Iterable[Any], measured: Any) -> Any:
    """Keep the direction of the measured side; a corner marker has no direction."""
    import klayout.db as kdb

    dx, dy = measured.dx(), measured.dy()
    if dx == dy == 0:
        return kdb.Edges(list(edges))
    return kdb.Edges([edge for edge in edges if edge.dx() * dx + edge.dy() * dy > 0])


def _findings(
    rule: Any,
    cell: Any,
    operand: Any,
    other: Any,
    distance: int,
    length: int | None,
    slot_length: int | None,
):
    """Yield marker geometry and spacing attribution before serializing the pair."""
    for pair, difference in _edge_pairs(
        rule, operand, other, distance, length, slot_length
    ):
        attribution = (
            _attribute_spacing(rule, cell, pair, other_is_difference=difference)
            if rule.check in (EDGE_LENGTH_SPACE, OPERAND_SEPARATION)
            else None
        )
        yield pair.bbox(), _edge_pair_hull_points(pair), attribution
    if rule.check == OPERAND_ENCLOSED:
        # Marginal edge shortfalls and uncovered polygons can both be present.
        for polygon in (operand - other).each_merged():
            yield polygon.bbox(), _hull(polygon), None


def run_operand_rule(rule: Any, setup: Any, state: Any, record: Any) -> None:
    """Run one operand ``rule`` on every top cell, recording its violations
    in ``state``, or record it in ``state.rules_skipped``.

    ``record`` is ``drc._record_violation``, passed in by the caller.
    """
    validate_operand_rule(rule)
    layout = setup.layout
    if any(layout.find_layer(*layer) is None for layer in required_layers(rule)):
        state.rules_skipped.append(rule.id)
        return
    spec = spec_of(rule)
    length, slot_length = (
        None if um is None else _foundry_dbu(um, layout.dbu)
        for um in (
            getattr(spec, "edge_length_um", None),
            getattr(spec, "slot_length_um", None),
        )
    )
    distance = _foundry_dbu(rule.threshold_dbu * setup.nominal_dbu_um, layout.dbu)
    label = setup.layer_names.get(rule.layer, f"{rule.layer[0]}/{rule.layer[1]}")
    any_checked = False
    for cell in setup.top_cells:
        operand, other = _checked_regions(cell, layout, rule)
        operand = _measured(rule, operand, other, length, slot_length)
        if operand.is_empty():
            continue
        any_checked = True
        found = _findings(rule, cell, operand, other, distance, length, slot_length)
        for bbox, points, attribution in found:
            record(state, rule, label, cell, bbox, points, attribution=attribution)
    if any_checked:
        state.rules_checked.append(rule.id)
    else:
        state.rules_skipped.append(rule.id)
        state.empty_checked_region_ids.add(rule.id)


def _hull(polygon: Any) -> list[list[int]]:
    """A polygon's outer outline, as ``violations[].polygon`` spells it."""
    return [[point.x, point.y] for point in polygon.each_point_hull()]
