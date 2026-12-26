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
  edges both have that length is left to ``"edge_length_space"``.

Every layer the operand reads must be present for the rule to run; absent
input layers are recorded like any other rule's skip. Distances rescale
with the layout's database unit exactly as ``drc._run_check``'s do.

Split out of :mod:`klayout_tools.drc` to respect its per-file size ratchet,
and following :mod:`klayout_tools.drc_via_side_overlap` (#10348) in keeping
the deck-owned descriptor (:class:`OperandSpec`) beside its evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._drc_edge_pair_hull import _edge_pair_hull_points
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

#: Kinds whose checked region is built from an :class:`OperandSpec`.
_SPEC_CHECKS = frozenset({OPERAND_ENCLOSED, EDGE_LENGTH_SPACE, OPERAND_SEPARATION})

#: An operand edge counts as ``edge_length_um`` long within this much either
#: side: the DRC-DSL ``with_length(l)`` is an exact-length selector, and a
#: stream's database unit rounds a drawn length. Two layout units at the
#: sky130 1 nm grid.
EDGE_LENGTH_TOLERANCE_UM = 0.002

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


@dataclass(frozen=True)
class OperandSpec:
    """The checked region of an operand check: ``clip`` plain-intersected,
    then, with ``select``, further intersected with the whole polygons of
    ``select[0]`` that touch ``select[1]``.

    ``edge_length_um`` is the edge length ``"edge_length_space"`` selects
    and the one ``"operand_separation"`` exempts; a real micrometre
    distance, rescaled against the layout's own database unit. An invalid
    descriptor raises :class:`ValueError` at construction; how it combines
    with its rule is :func:`validate_operand_rule`'s to check.
    """

    clip: tuple[tuple[int, int], ...]
    select: tuple[tuple[int, int], tuple[int, int]] | None = None
    edge_length_um: float | None = None

    def __post_init__(self) -> None:
        if not self.clip:
            raise ValueError("clip must name at least one layer")
        if self.edge_length_um is not None and self.edge_length_um <= 0:
            raise ValueError("edge_length_um must be positive")

    def layers(self) -> tuple[tuple[int, int], ...]:
        """Every layer this spec reads, in declaration order."""
        return (*self.clip, *self.select) if self.select else self.clip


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


def _is_length(edge: Any, length_dbu: int, tolerance: int) -> bool:
    return length_dbu - tolerance <= edge.length() < length_dbu + tolerance + 1


def _pair_markers(pairs: Any):
    """``(bbox, points)`` for every edge pair, in the shape every distance
    rule reports."""
    for pair in pairs.each():
        yield pair.bbox(), _edge_pair_hull_points(pair)


def _straddle_findings(cell: Any, layout: Any, rule: Any, distance: int):
    """``"edge_straddle"``: each edge of ``layer & other_layer`` that is not
    an edge of ``other_layer`` itself, as its own marker. ``distance`` is
    unused: it is part of the shared :data:`_FINDINGS` signature."""
    import klayout.db as kdb

    other = _merged(cell, layout, rule.other_layer)
    inner = _merged(cell, layout, rule.layer) & other
    for edge in (inner.edges() - other.edges()).each():
        pair = kdb.EdgePair(edge, edge)
        yield pair.bbox(), _edge_pair_hull_points(pair)


def _enclosed_findings(cell: Any, layout: Any, rule: Any, distance: int):
    """``"operand_enclosed"``: the marginal shortfall edge pairs, then each
    part of the operand that escapes the cover (all of it when the cover is
    absent). A partly covered operand can therefore be reported by both, as
    an edge pair and as its uncovered polygon."""
    spec = spec_of(rule)
    assert spec is not None  # validated with the rule
    operand = operand_region(cell, layout, spec)
    cover = _merged(cell, layout, rule.other_layer)
    yield from _pair_markers(operand.enclosed_check(cover, distance))
    for polygon in (operand - cover).each_merged():
        yield polygon.bbox(), _hull(polygon)


def _edge_space_findings(cell: Any, layout: Any, rule: Any, distance: int):
    """``"edge_length_space"``: the operand's edges of the selected length
    against each other."""
    spec = spec_of(rule)
    assert spec is not None  # validated with the rule
    length, tolerance = _edge_window(spec, layout.dbu)
    edges = (
        operand_region(cell, layout, spec)
        .edges()
        .with_length(length - tolerance, length + tolerance + 1, False)
    )
    yield from _pair_markers(edges.space_check(distance))


def _separation_findings(cell: Any, layout: Any, rule: Any, distance: int):
    """``"operand_separation"``: the operand against ``other_layer`` minus
    itself, or against its other polygons, less the pairs of two selected-
    length edges."""
    spec = spec_of(rule)
    assert spec is not None  # validated with the rule
    operand = operand_region(cell, layout, spec)
    other = (
        operand
        if rule.other_layer is None
        else _merged(cell, layout, rule.other_layer) - operand
    )
    window = _edge_window(spec, layout.dbu) if spec.edge_length_um is not None else None

    def exempt(edge: Any) -> bool:
        return window is not None and _is_length(edge, *window)

    for pair in operand.separation_check(other, distance).each():
        if exempt(pair.first) and exempt(pair.second):
            continue
        yield pair.bbox(), _edge_pair_hull_points(pair)


_FINDINGS = {
    EDGE_STRADDLE: _straddle_findings,
    OPERAND_ENCLOSED: _enclosed_findings,
    EDGE_LENGTH_SPACE: _edge_space_findings,
    OPERAND_SEPARATION: _separation_findings,
}


def _edge_window(spec: OperandSpec, dbu: float) -> tuple[int, int]:
    """``(length, tolerance)`` in layout dbu for the spec's ``edge_length_um``."""
    assert spec.edge_length_um is not None  # validated with the rule
    return (
        _foundry_dbu(spec.edge_length_um, dbu),
        max(1, _foundry_dbu(EDGE_LENGTH_TOLERANCE_UM, dbu)),
    )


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
    state.rules_checked.append(rule.id)

    distance = round(rule.threshold_dbu * setup.dbu_scale)
    label = setup.layer_names.get(rule.layer, f"{rule.layer[0]}/{rule.layer[1]}")
    for cell in setup.top_cells:
        for bbox, points in _FINDINGS[rule.check](cell, layout, rule, distance):
            record(state, rule, label, cell, bbox, points)


def _hull(polygon: Any) -> list[list[int]]:
    """A polygon's outer outline, as ``violations[].polygon`` spells it."""
    return [[point.x, point.y] for point in polygon.each_point_hull()]
