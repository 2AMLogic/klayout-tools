"""Narrowing of a ``DrcRule``'s input regions for ``klt drc``, and the
coverage grading that depends on it (issues #2688, #2943/#3139, #5435, #7954).

Split out of :mod:`klayout_tools.drc` to satisfy the per-file size ratchet,
the same way :mod:`klayout_tools.drc_check_kinds` was.

A ``DrcRule``'s ``layer_selection`` / ``other_layer_selection`` narrows the
rule to a whole-polygon sub-population of its own layer (sg13g2's ``cont_sq``:
square contacts only, never contact bars). Because such a narrowing can select
away *everything*, the same module decides applicability from it:
:func:`selection_is_empty` grades a rule whose selected region is
empty in every top cell as inapplicable rather than checked, so a ``clean``
verdict never names a rule that measured zero polygons (#5435).

``other_layer_subtract`` (#7954) is the geometric counterpart on the
``other_layer`` side: :func:`cell_other_region` carves the rule's marker
layers out of that region before anything measures it.

:func:`scope_other` (issue #11285) narrows the ``other_layer`` side to the
polygons overlapping a rule's ``DerivedLayer`` zone, which then encloses
nothing itself: the threshold is measured against the raw ``layer``.

``DrcRule.other_derived_layer`` (issue #11308) is a second operand that is
itself a ``DerivedLayer`` (with no ``other_layer``), for a foundry rule whose
two operands are both boolean combinations of drawn layers;
:func:`derived_other_region` builds it and :func:`carve` applies
``DerivedLayer.subtract`` to either side.
"""

from __future__ import annotations

from typing import Any

from .decks import DerivedLayer, DrcRule, sky130_cuts
from .drc_check_kinds import (
    _ANTENNA_CHECKS,
    _AREA_CHECKS,
    _BOUNDARY_CHECKS,
    _DENSITY_CHECKS,
    _NO_OVERLAP_CHECKS,
    _SINGLE_LAYER_CHECKS,
    _TWO_LAYER_CHECKS,
)

# `DrcRule.other_derived_layer` (#11308) modes whose derivation is a plain
# region of its own, so it can stand as the second operand of a two-layer
# check: `sized_intersection` (a 0 um sizing is a plain AND, gf180mcu's CO.7
# `poly2.and(comp).not(res_mk)`), `overlapping` and `not_interacting`.
# `union` needs a both-absent skip rule, `holes` reads one layer, and
# `scope_other`/`gate_endcap` are checked-side-only zones.
_OTHER_DERIVED_MODES = frozenset(
    {"sized_intersection", "overlapping", "not_interacting"}
)

# `DerivedLayer.context` / `.context2` mode -> the `kdb.Region` method that
# selects by it. The one list of known modes: the validator accepts its keys
# and `drc._apply_context` dispatches on it, so a mode cannot be accepted and
# then measured as a different one.
CONTEXT_SELECTORS = {
    "near": "interacting",
    "far": "not_interacting",
    "overlapping": "overlapping",
}

# Check kinds for which an *empty primary region* -- the rule's own `layer`
# region after `rule.layer_selection` is applied (`select_primary_region`)
# -- provably reports no violation, so a rule whose selection selects away
# every polygon in every top cell measured nothing and is graded
# `inapplicable` rather than `checked` (issue #5435, see
# `selection_is_empty`).
#
# Confirmed per kind against the primitive each one dispatches to, rather
# than assumed from "no geometry, no findings":
#
# - `_SINGLE_LAYER_CHECKS`: `Region.{width,space,notch,isolated}_check` on an
#   empty region returns empty `EdgePairs`. The additive upper-bound term a
#   `"width"` rule may carry (`_run_width_max_check`) is
#   `empty.merged().with_bbox_max(...)` -- also empty.
# - `_TWO_LAYER_CHECKS`: `empty.{separation,enclosing,enclosed,overlap}_check
#   (other, d)` measures facing edges of the primary region, of which there
#   are none; `enclosing_adjacent` derives its cuts from that same empty
#   edge-pair set. The `_OUTSIDE_CHECKS` escape term (#318) is
#   `other.interacting(empty) - empty` / `empty.interacting(other) - other`,
#   both empty -- *except* under `require_containment` on an `"enclosing"`
#   rule, where it drops the `.interacting()` pre-filter and becomes the
#   whole of `other_region` (the #2726 absent-conductor violation). That one
#   shape is excluded in `selection_is_empty`, not here,
#   since it turns on a rule flag rather than the check kind.
# - `_AREA_CHECKS`: `empty.with_area(..., inverse=True)` selects from no
#   polygons, so a minimum-area rule reports nothing (it faults undersized
#   drawn shapes, never the absence of one).
# - `_DENSITY_CHECKS`: `_run_density_check` tiles `region.bbox()` and returns
#   no violations for an empty bbox -- a minimum-density rule included.
# - `_BOUNDARY_CHECKS`: an empty region has no corners or edges to check.
# - `_ANTENNA_CHECKS`: `_run_antenna_check` returns `None` as soon as the
#   primary region's area is zero (its absent-*protection*-layer fault needs
#   a non-empty primary region).
# - `_NO_OVERLAP_CHECKS` (#11665): `other.overlapping(empty)` selects nothing,
#   so an empty checked region excludes every `other_layer` polygon.
#
# Deliberately excluded: `_NET_SPACE_CHECKS`, whose `_run_net_space_check`
# rebuilds its own regions from the layout and never reads the selected
# `region` at all, so an empty selection says nothing about what it measured;
# and `_REGION_CHECKS`, which `_dispatch_region_rule` has already graded
# (with this same reason token) before the grading below is reached.
SELECTION_VACUOUS_CHECKS = (
    _SINGLE_LAYER_CHECKS
    | _TWO_LAYER_CHECKS
    | _AREA_CHECKS
    | _DENSITY_CHECKS
    | _BOUNDARY_CHECKS
    | _ANTENNA_CHECKS
    | _NO_OVERLAP_CHECKS
)


def select_other_region(rule: DrcRule, other_region: Any) -> Any:
    """Apply ``rule.other_layer_selection`` to the resolved ``other_layer``
    region; returned unchanged when no selection is set.

    ``"squares"`` (#2688) is whole-polygon square selection: the complement
    of the DRC-DSL ``non_squares`` selector, applied to the *merged* layer
    so two abutting squares forming a bar count as the bar they are.
    Non-square shapes (contact bars) are dropped from both the margin check
    and the #318 escape term.
    """
    if rule.other_layer_selection == "squares":
        return other_region.merged().squares()
    return other_region


def scope_other(
    rule: DrcRule,
    cell: Any,
    layer_index: int | None,
    region: Any,
    other_region: Any,
) -> tuple[Any, Any]:
    """``(region, other_region)`` of a ``"scope_other"`` derived rule (issue
    #11285); any other rule is returned unchanged.

    The derived region is a zone that only *selects* which ``other_layer``
    polygons are held to the rule -- those **overlapping** it (sharing area,
    as ``Region.overlapping`` selects; one that merely touches its boundary
    is not) -- and they are measured against the raw ``rule.layer`` shapes
    instead of against the zone. gf180mcu's ``MIMTM.2`` reads
    ``top_via.overlapping(mimtm_virtual).enclosed(topmin1_metal, 0.4.um)`` in
    ``rule_decks/mim_b.rb``: the zone decides *which* ``Via4`` owe 0.4um of
    bottom-plate enclosure, and raw ``Metal4`` provides it.
    """
    if rule.derived_layer is None or rule.derived_layer.mode != "scope_other":
        return region, other_region
    selected = other_region.overlapping(region)
    return cell_primary_region(rule, cell, layer_index), selected


def _cell_region_or_empty(cell: Any, layer_index: int | None) -> Any:
    """``cell``'s recursive shapes on ``layer_index`` as a ``kdb.Region``,
    or an empty ``kdb.Region`` when the layer is absent (``None``)."""
    import klayout.db as kdb

    if layer_index is None:
        return kdb.Region()
    return kdb.Region(cell.begin_shapes_rec(layer_index))


def cell_other_region(rule: DrcRule, cell: Any, layout: Any, other_index: int) -> Any:
    """``rule``'s ``other_layer`` region in one top ``cell``, with every
    :attr:`DrcRule.other_layer_subtract` layer (issue #7954) carved out.

    A foundry rule sometimes measures a cut layer *minus* exclusion
    markers. gf180mcu's CO.4 is ``contact.not(sramcore).enclosed(comp,
    0.07.um, euclidian)`` plus the escape term
    ``contact.not(sramcore).not_outside(comp).not(comp)``
    (``rule_decks/contact.rb``), so a contact inside ``SramCore`` (108/5)
    is outside the rule. The subtraction is applied here, to the whole
    region, so every term ``drc._run_check`` derives from it -- the
    ``Region.*_check`` edge pairs and the #318 zero-overlap escape alike --
    sees the operand the foundry deck does. It is a geometric subtraction,
    not a whole-shape selection: a cut straddling a marker keeps its
    unmasked part, and that part is still measured.

    Each marker is read through the same recursive path as the cut
    (``Cell.begin_shapes_rec``), so one drawn in a child cell counts. An
    absent marker layer is an empty region: nothing is subtracted. The
    region is returned unselected -- :func:`select_other_region` narrows it
    afterwards, when the rule asks for that.
    """
    import klayout.db as kdb

    return carve(
        kdb.Region(cell.begin_shapes_rec(other_index)),
        cell,
        layout,
        rule.other_layer_subtract,
    )


def carve(
    region: Any, cell: Any, layout: Any, layers: tuple[tuple[int, int], ...]
) -> Any:
    """``region`` minus every layer in ``layers`` drawn under ``cell``, each
    read recursively; an absent layer is an empty region and carves nothing."""
    import klayout.db as kdb

    for layer in layers:
        index = layout.find_layer(*layer)
        if index is not None:
            region -= kdb.Region(cell.begin_shapes_rec(index))
    return region


def carve_derived(region: Any, cell: Any, layout: Any, derived: DerivedLayer) -> Any:
    """``derived.subtract`` carved from ``region``, then whole polygons of
    the *remainder* not ``outside`` ``derived.outside_layers`` dropped.

    The order is gf180mcu's ``poly_pl_mv.outside(sramcore)`` (#12046):
    selecting before the carve would drop a fragment lying clear of the
    marker along with the polygon it was cut from."""
    import klayout.db as kdb

    region = carve(region, cell, layout, derived.subtract)
    if not derived.outside_layers:
        return region
    marker = kdb.Region()
    for layer in derived.outside_layers:
        index = layout.find_layer(*layer)
        if index is not None:
            marker += kdb.Region(cell.begin_shapes_rec(index))
    return region.outside(marker)


def required_derived_layers(derived: DerivedLayer) -> set[tuple[int, int]]:
    """Drawn layers whose absence empties a :data:`_OTHER_DERIVED_MODES`
    derivation: ``base`` always, ``intersect_with`` unless the mode selects
    whole ``base`` polygons that touch no marker (``not_interacting``).
    Missing context and subtraction layers are treated as empty regions."""
    layers = {derived.base}
    if derived.intersect_with is not None and derived.mode != "not_interacting":
        layers.add(derived.intersect_with)
    return layers


def derived_layer_dependencies(derived: DerivedLayer) -> set[tuple[int, int]]:
    """Drawn layers the derivation reads, including optional masks."""
    layers = {derived.base, *derived.context_layers, *derived.context2_layers}
    if derived.intersect_with is not None:
        layers.add(derived.intersect_with)
    layers.update(derived.subtract)
    layers.update(derived.implicit_exclude)
    layers.update(derived.outside_layers)
    return layers


def other_derived_absent(rule: DrcRule, layout: Any) -> bool:
    """Whether ``rule.other_derived_layer``'s inputs are absent from
    ``layout``, so the rule is skipped like any other missing-layer rule;
    ``False`` for a rule without one."""
    derived = rule.other_derived_layer
    if derived is None:
        return False
    return any(
        layout.find_layer(*layer) is None for layer in required_derived_layers(derived)
    )


def derived_other_region(rule: DrcRule, cell: Any, layout: Any) -> Any:
    """The second operand of a rule with ``other_derived_layer`` (#11308).

    gf180mcu's CO.7 is ``contact.and(comp).not(otp_mk).separation(tgate.not(
    otp_mk), 0.15.um)`` with ``tgate = poly2.and(comp).not(res_mk)``: both
    operands are boolean combinations of drawn layers, and measuring the
    contact against drawn ``poly2 - res_mk`` instead would also reach field
    poly. ``DrcRule.derived_layer`` already builds the checked side; this
    builds the other side by the same derivation (:func:`carve` applying
    ``subtract`` after it). ``DerivedLayer.subtract`` carves the checked
    side the same way in ``drc._cell_check_regions``.
    """
    from dataclasses import replace

    from .drc import (  # local: `drc` imports this module
        _cell_region_or_empty,
        _context_region,
        _derived_region,
    )

    derived = rule.other_derived_layer
    assert derived is not None, "derived_other_region requires other_derived_layer"
    scoped = replace(rule, derived_layer=derived)
    region = _derived_region(
        scoped,
        _cell_region_or_empty(cell, layout.find_layer(*derived.base)),
        _cell_region_or_empty(
            cell,
            layout.find_layer(*derived.intersect_with)
            if derived.intersect_with is not None
            else None,
        ),
        cell,
        _context_region(cell, layout, scoped),
        _context_region(cell, layout, scoped, stage=2),
    )
    return carve_derived(region, cell, layout, derived)


def select_primary_region(rule: DrcRule, region: Any) -> Any:
    """Apply ``rule.layer_selection`` to the rule's own ``layer`` region;
    returned unchanged when no selection is set.

    ``"squares"`` mirrors :func:`select_other_region`: the *merged* layer
    filtered by ``Region.squares()``, so a contact bar -- or a row of
    abutting legal contacts that merges into one strip -- is dropped
    (``cont_sq = cont.not(cont.non_squares)`` in the IHP runset) rather than
    measured as a single oversized contact.

    Because this can select away *everything*, it also decides coverage:
    :func:`selection_is_empty` grades a rule whose selected
    region is empty in every top cell as ``inapplicable`` rather than
    ``checked`` (issue #5435), so a ``clean`` verdict never names a rule that
    measured zero polygons.
    """
    if rule.layer_selection == "squares":
        return region.merged().squares()
    return region


def cell_primary_region(rule: DrcRule, cell: Any, layer_index: int | None) -> Any:
    """``rule``'s own ``layer`` region in one top ``cell``, after
    :func:`select_primary_region`.

    Used for a plain rule and for the raw primary operand of a
    ``"scope_other"`` rule. Other derived primary regions are built by
    ``drc._derived_region``.

    ``layer_index`` is ``None`` for an absent conductor (#2726), which reads
    as an empty region rather than a skip.
    """
    import klayout.db as kdb

    region = (
        kdb.Region(cell.begin_shapes_rec(layer_index))
        if layer_index is not None
        else kdb.Region()
    )
    if rule.layer_selection == sky130_cuts.ORDINARY_LICON:
        return sky130_cuts.ordinary_licon(cell, region)
    if rule.layer_selection == sky130_cuts.ORDINARY_MCON:
        return sky130_cuts.ordinary_mcon(cell, region)
    if rule.layer_selection in (
        sky130_cuts.OUTSIDE_EN_UHVI,
        sky130_cuts.INSIDE_EN_UHVI,
    ):
        inside = rule.layer_selection == sky130_cuts.INSIDE_EN_UHVI
        return sky130_cuts.en_uhvi_scope(cell, region, inside=inside)
    if rule.layer_selection == sky130_cuts.ISOLATED_TAP:
        return sky130_cuts.isolated_tap(cell, region)
    return select_primary_region(rule, region)


def selection_is_empty(rule: DrcRule, region: Any, other_region: Any) -> bool:
    """Whether this cell has no geometry left to measure after selection.

    A scoped two-layer check selects the secondary operand. Primary selection
    is vacuous only for the checks above: required containment, for example,
    still reports cuts when their selected enclosing conductor is empty.
    """
    derived = rule.derived_layer
    if derived is not None and derived.mode == "scope_other":
        return other_region.is_empty()
    if derived is not None and derived.mode == "implicit_implant":
        if rule.check in _TWO_LAYER_CHECKS:
            # A missing declaration still goes through the check's own validation.
            return other_region is not None and (
                region.is_empty() or other_region.is_empty()
            )
        return rule.check in SELECTION_VACUOUS_CHECKS and region.is_empty()
    return (
        rule.layer_selection is not None
        and rule.check in SELECTION_VACUOUS_CHECKS
        and not (rule.require_containment and rule.check == "enclosing")
        and region.is_empty()
    )


def voltage_warning_layers(rule: DrcRule) -> set[tuple[int, int]]:
    """Layers whose overlap with a voltage marker can trigger a warning
    (#1110), moved here from :mod:`klayout_tools.drc` for its size ratchet
    (#11308).

    A derived rule contributes its source layers, on either operand. Subtraction
    masks only select geometry on the other operand, so their shapes alone
    cannot trigger the warning.
    """
    layers = set()
    if rule.derived_layer is not None:
        layers.add(rule.derived_layer.base)
        if rule.derived_layer.intersect_with is not None:
            layers.add(rule.derived_layer.intersect_with)
    else:
        layers.add(rule.layer)
    if rule.other_derived_layer is not None:
        layers.update(required_derived_layers(rule.other_derived_layer))
    if rule.other_layer is not None:
        layers.add(rule.other_layer)
    return layers


def validate_derived_filters(rule_id: str, derived: DerivedLayer, field: str) -> None:
    """Validate the implicit implant exclusions and context stages of either operand."""
    from .drc import DrcError  # local: `drc` imports this module

    if bool(derived.implicit_exclude) != (derived.mode == "implicit_implant"):
        raise DrcError(
            f"rule '{rule_id}': {field} implicit_implant and implicit_exclude "
            "must be set together"
        )
    if derived.mode == "implicit_implant" and derived.sized_by_um != 0:
        raise DrcError(f"rule '{rule_id}': implicit_implant requires sized_by_um=0")
    for name, context, layers in (
        ("context", derived.context, derived.context_layers),
        ("context2", derived.context2, derived.context2_layers),
    ):
        if context is not None and context not in CONTEXT_SELECTORS:
            raise DrcError(
                f"rule '{rule_id}': unknown {field} {name} "
                f"'{context}' (known: {', '.join(CONTEXT_SELECTORS)}, or unset)"
            )
        if (context is None) == bool(layers):
            raise DrcError(
                f"rule '{rule_id}': {field} {name} and {name}_layers "
                "must be set together"
            )
    if derived.context2 is not None and derived.context is None:
        raise DrcError(
            f"rule '{rule_id}': {field} context2 requires context "
            "(stage 2 applies after stage 1)"
        )


def validate_other_derived_layer(rule: DrcRule) -> None:
    """Reject an :attr:`DrcRule.other_derived_layer` (#11308) that is not a
    plain region, or that sits beside an ``other_layer`` or on a check kind
    that measures one region. Same fail-loudly contract as
    ``drc._validate_derived_layer``; runs whether or not the rule also has a
    ``derived_layer``."""
    from .drc import DrcError  # local: `drc` imports this module

    other = rule.other_derived_layer
    if other is None:
        return
    if other.mode not in _OTHER_DERIVED_MODES:
        raise DrcError(
            f"rule '{rule.id}': other_derived_layer mode '{other.mode}' is not a "
            f"plain region (known: {', '.join(sorted(_OTHER_DERIVED_MODES))})"
        )
    if rule.other_layer is not None or rule.check not in _TWO_LAYER_CHECKS:
        raise DrcError(
            f"rule '{rule.id}': other_derived_layer replaces other_layer on a "
            "two-layer check"
        )
    validate_derived_filters(rule.id, other, "other_derived_layer")
