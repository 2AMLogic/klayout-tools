"""Check-kind groupings and rule-threshold reporting for ``klt drc`` (issue #5059).

Split out of :mod:`klayout_tools.drc` to satisfy the per-file size ratchet.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# Check kinds that operate on a single region (no other_layer).
# "isolated" (issue #1654) dispatches to `Region.isolated_check`, which
# -- unlike "space" (`Region.space_check`) -- measures spacing between
# *different* polygons of a merged region only, never a concave notch
# carved into one polygon. It exists as a first-class check kind so a rule
# transcribed from a source rule whose real semantics is `isolated` (e.g.
# sky130's `nwell.2a`, see `decks/sky130.py`'s `nwell.space.1`) can use the
# primitive that actually matches it, instead of the strictly-stricter
# `"space"` substitute. Already used internally for gf180mcu's
# `mim.space.1` peer check (see `peer_edge_pairs` below) before this issue
# exposed it as a `DrcRule.check` option.
_SINGLE_LAYER_CHECKS = {"width", "space", "notch", "isolated"}
# Check kinds `DrcRule.threshold_max_dbu` (issue #2370) is meaningful for --
# i.e. the ones whose published rule can carry an *upper* size bound
# alongside the lower one `threshold_dbu` already expresses (gf180mcu's
# `CO.1` fixed 0.22x0.22um contact, `Vn.1` fixed 0.26x0.26um via). Only
# "width" today; kept as a set (rather than an `== "width"` test) so the
# validation error message can name the admissible kinds the same way every
# other check-kind error in this module does. See
# `_validate_threshold_max`/`_run_width_max_check` below.
_MAX_BOUND_CHECKS = {"width"}
# Check kinds that compare a region against another region (other_layer required).
# "enclosing_adjacent" and "via_side_overlap" (issue #10348) are evaluated on
# the cut's adjacent edges rather than by one `Region.*_check` call, both in
# `drc_via_side_overlap`; "eol_overlap" (issue #11309) on the conductor's
# line-end edges, in `drc_eol_overlap`.
_TWO_LAYER_CHECKS = {
    "separation",
    "enclosing",
    "enclosed",
    "overlap",
    "enclosing_adjacent",
    "via_side_overlap",
    "eol_overlap",
}
# Single-layer check kind (issue #812) whose native primitive
# (`Region.with_area`) returns violating *polygons* directly (a `Region`),
# not an `EdgePairs` collection like every check kind above -- dispatched via
# `_run_area_check` rather than `_run_check`. See `DrcRule.area_min_dbu2`/
# `area_max_dbu2`.
_AREA_CHECKS = {"area"}
# Two-layer check kind (issue #11665) that is a plain boolean rather than a
# distance: every whole `other_layer` polygon sharing *area* with the checked
# region is one violation (`Region.overlapping`; a boundary touch alone is
# not). Reports polygons, not edge pairs -- `drc_no_overlap.run_no_overlap_check`. The
# user is gf180mcu's `MIMTM.10` (`mim.no_overlap.via3.1`): no `Via3` on the MiM
# virtual bottom plate, a `DerivedLayer` region. No threshold is read.
_NO_OVERLAP_CHECKS = {"no_overlap"}
# Single-layer check kind (issue #812) with no native `Region` primitive at
# all -- computed via windowed area accounting, `_run_density_check`. See
# `DrcRule.density_window_um`/`density_min`/`density_max`.
_DENSITY_CHECKS = {"density"}
# Two-layer check kind (issue #812) approximating an antenna/PAAR check as a
# flat, connectivity-free area-ratio comparison -- `_run_antenna_check`. See
# `DrcRule.antenna_ratio_max`'s docstring for why this is *not* a net-aware
# antenna check.
_ANTENNA_CHECKS = {"antenna"}

# Single-layer checks on merged polygon boundaries. Only the grid check
# needs the layout dbu. Both angle measurements are dimensionless.
_GRID_CHECKS = {"ongrid"}
_BOUNDARY_CHECKS = _GRID_CHECKS | {"angle", "edge_orientation"}
# Region rules (issues #3587, #3607): a typed `DrcRule.region_spec` descriptor
# evaluated by `_run_comp_coverage_check` / `_run_tap_distance_check`, not a
# distance primitive.
_COMP_COVERAGE_CHECKS = {"comp_coverage"}
_TAP_DISTANCE_CHECKS = {"tap_distance"}
# Marker-selected poly-resistor statements (issue #11185): a region rule too,
# evaluated by `drc_poly_res`; its `threshold_dbu` is a real distance.
_POLY_RES_CHECKS = {"poly_res"}
# Two-mask checks (issue #10984), run by `drc_two_mask.run_mask_rule`: they
# resolve their own layers, and `threshold_dbu` is a spacing in all three.
_MASK_CHECKS = {"same_mask_space", "diff_mask_space", "mask_split"}
# Clipped-operand checks (issue #11358), run by `drc_operand.run_operand_rule`
# on a boolean clip of two or three layers (`DrcRule.region_spec`). The
# threshold is an enclosure or a spacing in all but `edge_straddle`, an edge
# difference that reads no distance.
OPERAND_ENCLOSED = "operand_enclosed"
EDGE_STRADDLE = "edge_straddle"
EDGE_LENGTH_SPACE = "edge_length_space"
OPERAND_SEPARATION = "operand_separation"
_OPERAND_CHECKS = {
    OPERAND_ENCLOSED,
    EDGE_STRADDLE,
    EDGE_LENGTH_SPACE,
    OPERAND_SEPARATION,
}
# Butted-diffusion enclosure (issue #11309), run by
# `drc_butted_enclosed.run_butted_enclosed_rule` on a cut and the butted
# part of an implant (`DrcRule.region_spec`, a `ButtedDiffusionSpec`). It too
# resolves its own layers; `threshold_dbu` is the enclosure.
BUTTED_ENCLOSED = "butted_enclosed"

# Check kinds that do not read ``DrcRule.threshold_dbu`` as a distance:
# ``--list-rules`` reports ``threshold_um: null`` for these rather than the
# placeholder value the field may carry.
_NON_DISTANCE_CHECKS = (
    _AREA_CHECKS
    | _DENSITY_CHECKS
    | _ANTENNA_CHECKS
    | _BOUNDARY_CHECKS
    | _COMP_COVERAGE_CHECKS
    | _TAP_DISTANCE_CHECKS
    | _NO_OVERLAP_CHECKS
    | {EDGE_STRADDLE}
)


def _dbu_to_um(value_dbu: int | None, dbu_um: float) -> float | None:
    """Convert a dbu count to um, rounded to avoid float noise."""
    return None if value_dbu is None else round(value_dbu * dbu_um, 9)


def rule_threshold_fields(rule: Any, nominal_dbu_um: float) -> dict[str, float | None]:
    """``threshold_um`` / ``threshold_max_um`` entries for ``--list-rules``."""
    if rule.check in _NON_DISTANCE_CHECKS:
        return {"threshold_um": None, "threshold_max_um": None}
    return {
        "threshold_um": _dbu_to_um(rule.threshold_dbu, nominal_dbu_um),
        "threshold_max_um": _dbu_to_um(rule.threshold_max_dbu, nominal_dbu_um),
    }


def derived_layer_fields(
    derived: Any, fmt: Callable[[tuple[int, int] | None], str | None]
) -> dict[str, Any] | None:
    """The ``derived_layer`` / ``other_derived_layer`` object of a
    ``--list-rules`` entry (issues #345, #1110, #11308): ``None`` when the
    rule does not carry one. ``subtract`` (#11308) and ``outside_layers``
    (#12046) appear only when set, the way the two well-context stages do."""
    if derived is None:
        return None
    fields: dict[str, Any] = {
        "mode": derived.mode,
        "base": fmt(derived.base),
        "intersect_with": fmt(derived.intersect_with),
        "sized_by_um": derived.sized_by_um,
    }
    for stage in ("context", "context2"):
        mode = getattr(derived, stage)
        if mode is not None:
            fields[stage] = mode
            stage_layers = getattr(derived, f"{stage}_layers")
            fields[f"{stage}_layers"] = [fmt(c) for c in stage_layers]
            fields[f"{stage}_sized_by_um"] = getattr(derived, f"{stage}_sized_by_um")
    if derived.implicit_exclude:
        fields["implicit_exclude"] = [fmt(s) for s in derived.implicit_exclude]
    if derived.subtract:
        fields["subtract"] = [fmt(s) for s in derived.subtract]
    if derived.outside_layers:
        fields["outside_layers"] = [fmt(s) for s in derived.outside_layers]
    return fields


def rule_entry(
    rule: Any,
    fmt_layer: Callable[[tuple[int, int] | None], str | None],
    layer_name: Callable[[tuple[int, int] | None], str | None],
    nominal_dbu_um: float,
) -> dict[str, Any]:
    """One ``rules[]`` entry of ``drc.list_deck_rules`` (issue #2768), moved
    here from :mod:`klayout_tools.drc` for its size ratchet (#11309): the
    rule's identity and operands, then every spec object it carries. Each
    spec's field function returns ``{}`` for a rule without one, so no other
    rule's entry changes when a spec is added. ``layer_selection`` appears
    only when set. The spec modules are imported here, locally: some import
    this module's constants, and ``drc_operand`` reads ``region_spec``.
    """
    from . import drc_operand
    from .drc_butted_diffusion import butted_fields
    from .drc_butted_enclosed import butted_enclosed_fields
    from .drc_edge_band import edge_band_fields
    from .drc_eol_overlap import eol_overlap_fields
    from .drc_via_side_overlap import via_side_overlap_fields

    entry: dict[str, Any] = {
        "id": rule.id,
        "description": rule.description,
        "check": rule.check,
        "layer": fmt_layer(rule.layer),
        "layer_name": layer_name(rule.layer),
        "other_layer": fmt_layer(rule.other_layer),
        "other_layer_name": layer_name(rule.other_layer),
        "derived_layer": derived_layer_fields(rule.derived_layer, fmt_layer),
        "other_derived_layer": derived_layer_fields(
            rule.other_derived_layer, fmt_layer
        ),
        "scope": rule.scope or None,
        **rule_threshold_fields(rule, nominal_dbu_um),
        **edge_band_fields(rule, nominal_dbu_um),
        **butted_fields(rule),
        **via_side_overlap_fields(rule, nominal_dbu_um),
        **eol_overlap_fields(rule, nominal_dbu_um),
        **butted_enclosed_fields(rule, fmt_layer),
        **drc_operand.operand_fields(rule, nominal_dbu_um),
    }
    if rule.layer_selection:
        entry["layer_selection"] = rule.layer_selection
    return entry
