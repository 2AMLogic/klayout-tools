"""Own-block via-cut clearance checks for ``klt gen-compose`` (#5398, #9658).

Via drawing and clearance checks use the same cut dimensions and landing geometry.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, NamedTuple

from .decks import (
    UnknownDeckError,
    UnknownExtractionDeckError,
    get_deck,
    get_extraction_deck,
    get_nominal_dbu,
)
from .gen import GenError, cut_fixed_size_um, fixed_cut_side_um
from .gen_compose_base import _VIA_DROP_SIZE_UM, _drop_array_extra_um
from .gen_compose_ladder_floors import (
    _intermediate_landing_pad_floor_um,
    _port_landing_pad_floor_um,
)
from .gen_compose_layer_rules import (
    _landing_pad_side_um_for_pair,
    min_width_um_for_layer,
    pdk_family,
)
from .gen_compose_plane_change import RouteConflict

_LayerPair = tuple[int, int]


def _via_fixed_size_um(variant: str, via_layer: tuple[int, int]) -> float:
    """The fixed drawn side (um) of a via-drop cut on ``via_layer`` for the
    resolved PDK ``variant`` (issue #2585, see
    :func:`klayout_tools.gen_layer_params.cut_fixed_size_um`), or ``0.0``
    when the layer has no upper size bound or the family cannot be resolved
    at all -- an unresolvable family degrades to the unclamped via size,
    exactly like :func:`min_width_um_for_layer`'s own floor lookup."""
    try:
        family = pdk_family(variant)
    except GenError:
        return 0.0
    return cut_fixed_size_um(family, via_layer)


def _array_extra_um(array: tuple[int, int], pitch_um: float) -> float:
    """How much wider than one cut the (square-bounded) array footprint is."""
    return (max(array) - 1) * pitch_um


def _stack_sizes(
    variant: str,
    ladder: tuple[tuple[_LayerPair, _LayerPair, _LayerPair], ...],
    pad_override_um: float | None = None,
    minimal_ladder: bool = False,
    terminals: tuple[_LayerPair, _LayerPair] | None = None,
) -> tuple[dict[tuple[_LayerPair, _LayerPair], float], dict[_LayerPair, float]]:
    """``(pad side per (metal, via) hop, cut side per via)`` in um, sized exactly
    as ``compose()`` sizes the drawn via-drop ladder (#1501/#2072/#2074/#2585).

    ``minimal_ladder`` with ``terminals`` -- ``(port_layer, route_layer)``,
    the two planes the ladder ends on -- sizes the stack as a
    ``routing.minimal_ladder`` compose draws it: the pad on the port's own
    layer at the port-layer deck floor (#9526), every plane between the two
    terminals at the intermediate floor (#6058), and the route-side terminal
    pad at today's size. Without them -- the default, and ``klt route`` --
    every pad keeps today's terminal sizing, whatever the request asks.
    """
    cuts = {via: via_drop_cut_side_um(variant, via) for via, _, _ in ladder}
    pads: dict[tuple[_LayerPair, _LayerPair], float] = {}
    for via, lower, upper in ladder:
        for metal in (lower, upper):
            pads[metal, via] = _stack_pad_side_um(
                variant,
                metal,
                via,
                cuts[via],
                pad_override_um,
                minimal_ladder,
                terminals,
            )
    return pads, cuts


def _stack_pad_side_um(
    variant: str,
    metal: _LayerPair,
    via: _LayerPair,
    cut_um: float,
    pad_override_um: float | None,
    minimal_ladder: bool,
    terminals: tuple[_LayerPair, _LayerPair] | None,
) -> float:
    """One ``(metal, via)`` pad of a landing-search stack, by the plane's
    role in the ladder (:func:`_stack_sizes`). The same two floor lookups the
    router's own resolver answers from, so the footprint the search tests
    is the footprint compose emits."""
    if minimal_ladder and terminals is not None:
        if metal == terminals[0]:
            return _port_landing_pad_floor_um(variant, metal, via, cut_um)[0]
        if metal != terminals[1]:
            return _intermediate_landing_pad_floor_um(variant, metal, via, cut_um)[0]
    return _landing_pad_side_um_for_pair(variant, metal, via, cut_um, pad_override_um)


def _insert_via_cuts(
    shapes: Any, drop: dict[str, Any], cx: int, cy: int, half: int, dbu: float
) -> None:
    """Draw a via-drop's cut(s) centred on ``(cx, cy)`` (dbu): one square, or
    -- when ``drop["array"]`` is set by a label-derived port's
    ``access.via_array`` (#2927) -- the rows x cols array at its deck pitch."""
    import klayout.db as kdb

    array = drop.get("array")
    if not array:
        shapes.insert(kdb.Box(cx - half, cy - half, cx + half, cy + half))
        return
    pitch = int(round(array["pitch_um"] / dbu))

    def axis(count: int) -> list[int]:
        return [int(round((i - (count - 1) / 2.0) * pitch)) for i in range(count)]

    for dy in axis(array["rows"]):
        for dx in axis(array["cols"]):
            x, y = cx + dx, cy + dy
            shapes.insert(kdb.Box(x - half, y - half, x + half, y + half))


def landing_pad_half_dbu(landing_size_um: float, via_size_um: float, dbu: float) -> int:
    """Half-side (DBU) of the landing-pad square drawn for one via hop (#6572).

    The one definition shared by ``_draw_routed_entry`` (which draws the pad)
    and the ``ports_from_labels`` access search (which clears it), so the
    footprint the search tests is the footprint compose emits. A minimum size
    rounds *outward* to whole DBU while keeping the margin against the
    *rounded* via. The epsilon only strips floating-point noise at an integer
    DBU coordinate: a computed ``0.42000000000000004`` um side is 210 DBU, not
    211, so the search cannot reject a pad compose draws one DBU smaller.
    """
    via_half_dbu = int(round((via_size_um / 2.0) / dbu))
    return math.ceil(
        max(
            landing_size_um / (2.0 * dbu),
            via_half_dbu + (landing_size_um - via_size_um) / (2.0 * dbu),
        )
        - 1e-9
    )


def drawn_landing_box(
    drop: dict[str, Any], side_um: float, via_size_um: float, dbu: float
) -> Any:
    """Landing box on the output grid, including the full cut-array span."""
    import klayout.db as kdb

    cx, cy = round(drop["x_um"] / dbu), round(drop["y_um"] / dbu)
    half = landing_pad_half_dbu(side_um + _drop_array_extra_um(drop), via_size_um, dbu)
    return kdb.Box(cx - half, cy - half, cx + half, cy + half)


def via_cut_block_spacing_violation_um(
    drop: dict[str, Any],
    cut_side_um: float,
    geometry: dict[str, Any],
    spacing_um: float,
    insert_cuts: Any,
) -> float | None:
    """Whether one via-drop's drawn cut(s) come within ``spacing_um`` of a
    block's own cuts on the same via layer without touching them (#5398).

    ``geometry`` is ``read_block_layer_geometry`` on the *cut* layer, in the
    composed frame. ``insert_cuts`` is ``gen_compose_via_cuts._insert_via_cuts``.
    It draws into a ``kdb.Region`` so the compared footprint is exactly what
    ``_write_composed_gds`` draws, array included. Cuts the new cuts overlap
    are exempt (they merge), mirroring
    ``_leg_block_spacing_violation_um``; only a near miss is reported.

    Returns the closest offending distance (um), or ``None``.
    """
    import klayout.db as kdb

    dbu = geometry["dbu"]
    spacing_dbu = int(round(spacing_um / dbu))
    if spacing_dbu <= 0:
        return None
    drawn = kdb.Region()
    insert_cuts(
        drawn,
        drop,
        int(round(drop["x_um"] / dbu)),
        int(round(drop["y_um"] / dbu)),
        int(round((cut_side_um / 2.0) / dbu)),
        dbu,
    )
    obstacles = geometry["region"].not_interacting(drawn)
    if obstacles.is_empty():
        return None
    violations = obstacles.separation_check(drawn, spacing_dbu)
    if violations.is_empty():
        return None
    return min(edge_pair.distance() for edge_pair in violations) * dbu


def own_via_cut_clearance_reason(
    via_drops: list[dict[str, Any]],
    pdk_variant: str,
    min_spacing_for_layer: Any,
    own_block_layer_geometry: Any,
) -> RouteConflict | None:
    """Own-block via-cut clearance check (#5398): every other route-time
    check compares *metal*. A via-drop's cut lands on its own pin, and when
    that pin sits inside a PDK-authored cell with its own cut array (sg13g2's
    `npn13G2` emitter/base via1 arrays) the new cut can land a few nm from --
    without overlapping -- the cell's own cuts: a `via1.space.1` finding per
    neighbouring cut, plus the metal pads that enclose it. Cuts the new cut
    overlaps merge with it and are exempt (same convention as #1904), so only
    a genuine near miss rejects. Returns the rejection reason -- a
    blocker-less :class:`RouteConflict` since #6961 (this check names a
    block's own geometry, never an already-routed net) -- or ``None``.

    The cut is then held to the block's own *plate* layers too, when the deck
    has a rule that names one (:func:`own_via_cut_plate_reason`, #9658): the
    one compose-time entry point for what a drop's cut may not crowd.
    """
    for drop in via_drops:
        drop_block = drop.get("block_id")
        cut_layer = drop.get("via_layer")
        if drop_block is None or cut_layer is None:
            continue
        cut_spacing = min_spacing_for_layer(cut_layer)
        if cut_spacing is None:
            continue
        cut_geometry = own_block_layer_geometry(drop_block, cut_layer)
        if cut_geometry is None:
            continue
        cut_spacing_um, cut_rule_id = cut_spacing
        cut_violation_um = via_cut_block_spacing_violation_um(
            drop,
            via_drop_cut_side_um(pdk_variant, cut_layer),
            cut_geometry,
            cut_spacing_um,
            _insert_via_cuts,
        )
        if cut_violation_um is not None:
            return RouteConflict(
                f"draws a via cut on layer {cut_layer} at "
                f"({drop['x_um']:.4g}, {drop['y_um']:.4g}) that comes "
                f"within {cut_violation_um:.4g}um of block "
                f"'{drop_block}''s own via cuts on that layer -- closer "
                f"than the resolved deck's own '{cut_rule_id}' minimum "
                "same-layer spacing rule (no overlap, but a real "
                "`klt drc` violation on the composed layout, issue "
                "#5398: the pin sits inside a cell that already draws "
                "its own via array). Reach the net at a port outside "
                "that array, or route this net on the block's own "
                "metal plane (routing.layer_role) so no via is needed"
            )
    return own_via_cut_plate_reason(via_drops, pdk_variant, own_block_layer_geometry)


class CutPlateRule(NamedTuple):
    """One deck rule holding a via cut to a plate layer (#9658): ``rule_id``,
    its ``check`` (``"enclosing"`` or ``"separation"``), the ``plate`` layer
    the cut is measured against, the threshold in um, and the two flags
    ``klt drc`` reads off the rule when it also flags a cut that escapes the
    plate (``report_escapes``, ``require_containment``)."""

    rule_id: str
    check: str
    plate: tuple[int, int]
    threshold_um: float
    report_escapes: bool
    require_containment: bool


#: The two-layer checks ``klt drc`` runs between a plate layer and a cut layer.
_CUT_PLATE_CHECKS = ("enclosing", "separation")


@lru_cache(maxsize=256)
def cut_plate_rules_for_layer(
    variant: str, cut_layer: tuple[int, int] | None
) -> tuple[CutPlateRule, ...]:
    """The resolved deck's rules that hold a cut on ``cut_layer`` to a plate:
    plain ``enclosing`` / ``separation`` rules whose ``other_layer`` is the
    cut and whose ``layer`` is a **non-conductor** (sky130's ``capm`` and
    ``capm2`` MiM top plates, sg13g2's ``MIM``).

    A layer the extraction deck connects through -- the routing metals, poly,
    active, tap -- is excluded: a rule naming one of those is the conductor's
    own enclosure of the cut (``met3.enclosing.via3``), which the landing-pad
    floors already satisfy
    (:func:`.gen_compose_layer_rules._min_enclosing_margin_um_for_layer`) and
    which a block's own bare metal under the cut would fail by construction.
    A plate, by contrast, is geometry the router never sizes a pad for, so
    nothing at compose time holds a cut to it unless this lookup does.

    Read from the same deck ``klt drc`` judges the composed stream with, never
    a literal: ``()`` for a deck that holds no cut to a plate, for a rule with
    a ``derived_layer`` (the checked region is not the drawn layer), for
    ``cut_layer=None`` and for an unresolvable family or deck, so each of
    those composes exactly as before.
    """
    if cut_layer is None:
        return ()
    try:
        family = pdk_family(variant)
        deck_rules = get_deck(family)
        nominal_dbu_um = get_nominal_dbu(family)
        extraction = get_extraction_deck(family)
    except (GenError, UnknownDeckError, UnknownExtractionDeckError):
        return ()
    conductors = {
        *extraction.metals,
        extraction.active,
        extraction.poly,
        extraction.tap,
        extraction.poly_interconnect,
    }
    return tuple(
        CutPlateRule(
            rule.id,
            rule.check,
            rule.layer,
            rule.threshold_dbu * nominal_dbu_um,
            rule.report_escapes,
            rule.require_containment,
        )
        for rule in deck_rules
        if rule.check in _CUT_PLATE_CHECKS
        and rule.other_layer == cut_layer
        and rule.derived_layer is None
        and rule.layer not in conductors
    )


def via_cut_plate_violation_um(
    drop: dict[str, Any],
    cut_side_um: float,
    geometry: dict[str, Any],
    rule: CutPlateRule,
    insert_cuts: Any,
) -> float | None:
    """Whether one via-drop's drawn cut(s) break ``rule`` against a block's own
    plate geometry (#9658).

    ``geometry`` is ``read_block_layer_geometry`` on the rule's *plate* layer,
    in the composed frame; ``insert_cuts`` is
    ``gen_compose_via_cuts._insert_via_cuts``, which draws into a
    ``kdb.Region`` so the compared footprint is exactly what
    ``_write_composed_gds`` draws, array included.

    The same two measurements ``klt drc`` makes of such a rule
    (``drc._run_check``): the ``Region.<check>_check`` edge pairs at the
    rule's threshold, and -- for ``"enclosing"`` -- whatever part of a cut that
    interacts with the plate escapes it. Only the cut this drop draws is
    measured, against only the plate the block itself draws.

    Returns the closest offending distance (um), ``0.0`` for a cut that
    escapes the plate, or ``None``.
    """
    import klayout.db as kdb

    dbu = geometry["dbu"]
    drawn = kdb.Region()
    insert_cuts(
        drawn,
        drop,
        int(round(drop["x_um"] / dbu)),
        int(round(drop["y_um"] / dbu)),
        int(round((cut_side_um / 2.0) / dbu)),
        dbu,
    )
    drawn.merge()
    plate = geometry["region"]
    if rule.check == "enclosing" and rule.report_escapes:
        escaped = (
            drawn - plate
            if rule.require_containment
            else drawn.interacting(plate) - plate
        )
        if not escaped.is_empty():
            return 0.0
    threshold_dbu = int(round(rule.threshold_um / dbu))
    if threshold_dbu <= 0:
        return None
    edge_pairs = getattr(plate, f"{rule.check}_check")(drawn, threshold_dbu)
    if edge_pairs.is_empty():
        return None
    return min(edge_pair.distance() for edge_pair in edge_pairs) * dbu


def own_via_cut_plate_reason(
    via_drops: list[dict[str, Any]],
    pdk_variant: str,
    own_block_layer_geometry: Any,
) -> RouteConflict | None:
    """Own-block cut-vs-plate check (#9658): every other landing check compares
    *metal* against metal or a same-layer spacing rule, so none consults a deck
    rule that relates a via cut to a plate layer. A met3-met4 cut landed on the
    strip of a MiM capacitor's bottom plate beside its ``capm`` top plate draws
    the cut ``capm.enclosing.via3.1`` / ``capm.separation.via3.1`` forbid, and
    the leg used to compose ``routed: true`` with an empty ``warnings[]`` --
    ``klt drc`` on the output was the first thing to say so.

    For each via-drop, every rule of :func:`cut_plate_rules_for_layer` is
    evaluated against the drop's own block's drawn plate geometry. Returns the
    rejection reason -- a blocker-less :class:`RouteConflict`, since this names
    a block's own geometry, never an already-routed net -- or ``None``. Blocks
    other than the drop's own (and nets already routed) are out of scope, as
    for :func:`own_via_cut_clearance_reason`.
    """
    for drop in via_drops:
        drop_block = drop.get("block_id")
        cut_layer = drop.get("via_layer")
        if drop_block is None or cut_layer is None:
            continue
        for rule in cut_plate_rules_for_layer(pdk_variant, cut_layer):
            plate_geometry = own_block_layer_geometry(drop_block, rule.plate)
            if plate_geometry is None:
                continue
            violation_um = via_cut_plate_violation_um(
                drop,
                via_drop_cut_side_um(pdk_variant, cut_layer),
                plate_geometry,
                rule,
                _insert_via_cuts,
            )
            if violation_um is None:
                continue
            reach = (
                f"comes within {violation_um:.4g}um of"
                if violation_um > 0
                else "overlaps or straddles an edge of"
            )
            return RouteConflict(
                f"draws a via cut on layer {cut_layer} at "
                f"({drop['x_um']:.4g}, {drop['y_um']:.4g}) that {reach} "
                f"block '{drop_block}''s own {rule.plate} plate -- closer than "
                f"the resolved deck's own '{rule.rule_id}' minimum "
                f"{rule.check} rule ({rule.threshold_um:.4g}um), a real "
                "`klt drc` violation on the composed layout (issue #9658: "
                "no landing pad is sized against a plate, so no other "
                "check sees it). Land this net from below -- route it on a "
                "lower plane (connectivity[].layer_role) so the ladder "
                "draws no cut on that layer here -- or reach it at a port "
                "outside the plate"
            )
    return None


def via_drop_cut_side_um(variant: str, via_pair: tuple[int, int]) -> float:
    """The drawn side (um) of a via-drop cut on ``via_pair``: the generic
    ``_VIA_DROP_SIZE_UM`` floored up to the deck's ``width`` rule (#1501),
    then clamped *down* to the layer's fixed size where the foundry rule is a
    maximum too (sky130's ``via``, 0.15um; sg13g2's ``Via1``-``Via4``,
    0.19um, #2585) -- the generic 0.22um square is over that maximum. The one
    definition shared by the drawing side and the route-time own-block
    cut-clearance check (#5398), so the two cannot disagree."""
    floor = min_width_um_for_layer(variant, via_pair)
    return fixed_cut_side_um(
        max(_VIA_DROP_SIZE_UM, floor[0] if floor is not None else 0.0),
        _via_fixed_size_um(variant, via_pair),
    )
