"""Deck-derived rules for the ``spiral_inductor`` generator (issue #10068).

The spiral's metal and via layers come from the resolved family's extraction deck's
``metals``/``vias`` ladder (``vias[i]`` joins ``metals[i]`` to
``metals[i + 1]``), the ordinary minima from the curated DRC deck's ``width``/``space``/
``enclosing``/``enclosing_adjacent`` rules, and the manufacturing grid from
its ``ongrid`` rules. Symmetric GF180 routing also checks the native
``MT.2a`` spacing floor and the large via-array rule ``Vn.2b``.
"""

from __future__ import annotations

from typing import Any

from .gen_spiral_inductor import SpiralRules, on_grid, snap_up, via_array_extent
from .gen_spiral_inductor_shield import ShieldPattern
from .pdk_top_metal_floors import (
    TOP_METAL_LANDING_SPACE_FLOOR_RULE_ID,
    TOP_METAL_LANDING_SPACE_FLOOR_UM,
)

Metals = tuple[tuple[int, int], ...]

#: Every check kind that bounds how far a metal must enclose a via cut. The
#: landing is a centred square array, so its four margins are equal and an
#: ``enclosing_adjacent`` rule (sky130's ``via.5a``/``m2.5``/``via2.5``/
#: ``via3.5``: two adjacent edges both under the threshold) binds exactly
#: like a plain ``enclosing`` rule of the same threshold.
ENCLOSURE_CHECKS = ("enclosing", "enclosing_adjacent")

#: GF180MCU DRM V1.2b through V4.2b (native ``rule_decks/via.rb``).
_GF180_LARGE_VIA_SPACE_UM = 0.36

# Both pinned IHP geometry/3_1_offgrid.drc runsets apply the 5 nm
# drawing grid to metal1_drw. The curated decks omit that Metal1 check.
_IHP_METAL1_GRID_UM = 0.005


def metal_ladder(family: str) -> tuple[Metals, Metals]:
    """``(metals, vias)`` GDS layers of ``family``'s extraction deck."""
    from .decks import get_extraction_deck

    deck = get_extraction_deck(family)
    return tuple(deck.metals), tuple(deck.vias)


def levels(params: dict[str, Any], metals: Metals) -> tuple[int, int]:
    """``(winding, underpass)`` metal levels (1 = bottom) of a request, a
    zero level defaulting to the top metal and the level below it."""
    winding = int(params.get("winding_metal") or 0) or len(metals)
    return winding, int(params.get("underpass_metal") or 0) or winding - 1


def deck_rule(
    family: str,
    check: str,
    layer: tuple[int, int],
    other: tuple[int, int] | None = None,
) -> tuple[str, int] | None:
    """``(rule id, DBU)`` of the largest-threshold plain ``check`` rule in
    ``family``'s DRC deck on ``layer`` against ``other`` (``None`` for a
    same-layer rule), or ``None`` when the deck declares none."""
    from .decks import get_deck

    matches = [
        (rule.id, rule.threshold_dbu)
        for rule in get_deck(family)
        if rule.check == check
        and rule.layer == layer
        and rule.other_layer == other
        and rule.derived_layer is None
        and rule.threshold_dbu is not None
        and rule.threshold_dbu > 0
    ]
    return max(matches, key=lambda match: match[1]) if matches else None


def landing_enclosure(
    family: str, layers: tuple[tuple[int, int], ...], via: tuple[int, int]
) -> tuple[str, float]:
    """``(rule id, um)`` of the largest enclosure any :data:`ENCLOSURE_CHECKS`
    rule of ``family``'s DRC deck demands of ``via`` on any of ``layers``;
    ``("", 0.0)`` when the deck declares none."""
    from .decks import get_nominal_dbu

    dbu = get_nominal_dbu(family)
    found = [
        rule
        for layer in layers
        for check in ENCLOSURE_CHECKS
        if (rule := deck_rule(family, check, layer, via)) is not None
    ]
    rule_id, threshold = max(found, key=lambda rule: rule[1], default=("", 0))
    return rule_id, threshold * dbu


def shield_pattern(
    family: str, diameter_um: float
) -> tuple[tuple[int, int], ShieldPattern]:
    """Resolve the bottom conductor and its plain width, space and grid rules."""
    from .decks import get_nominal_dbu
    from .gen_base import GenError
    from .gen_layer_params import mfg_grid_um

    layer = metal_ladder(family)[0][0]
    width = deck_rule(family, "width", layer)
    space = deck_rule(family, "space", layer)
    if width is None or space is None:
        raise GenError(
            f"generator 'spiral_inductor': shield requires width and space "
            f"rules for the bottom metal of {family}"
        )
    dbu = get_nominal_dbu(family)
    grid = mfg_grid_um(family, layer) or dbu
    if family in ("sg13g2", "sg13cmos5l"):
        grid = max(grid, _IHP_METAL1_GRID_UM)
    return layer, ShieldPattern.sized(diameter_um, grid, width[1] * dbu, space[1] * dbu)


def spiral_rules(
    family: str, winding: int, underpass: int, *, symmetric: bool = False
) -> SpiralRules:
    """Layers and via constants of a spiral winding on metal level
    ``winding`` whose underpass is the level directly below it. The via
    landing's enclosure is the largest of both metals' enclosure rules
    (:func:`landing_enclosure`) plus one grid step, so a cut edge snapped to
    grid never dips under the rule."""
    from .decks import get_nominal_dbu
    from .gen_layer_params import cut_fixed_size_um, mfg_grid_um

    metals, vias = metal_ladder(family)
    via = vias[underpass - 1]
    winding_layer, underpass_layer = metals[winding - 1], metals[underpass - 1]
    dbu = get_nominal_dbu(family)
    cut = (
        cut_fixed_size_um(family, via)
        or (deck_rule(family, "width", via) or ("", 0))[1] * dbu
    )
    grid = (
        max(
            mfg_grid_um(family, layer)
            for layer in (winding_layer, underpass_layer, via)
        )
        or dbu
    )
    _, enclosure = landing_enclosure(family, (winding_layer, underpass_layer), via)
    return SpiralRules(
        winding=winding_layer,
        underpass=underpass_layer,
        via=via,
        via_cut_um=cut,
        via_space_um=(deck_rule(family, "space", via) or ("", 0))[1] * dbu,
        via_enclosure_um=enclosure + grid,
        grid_um=grid,
        via_large_array_space_um=(
            _GF180_LARGE_VIA_SPACE_UM if symmetric and family == "gf180mcu" else 0.0
        ),
    )


def check_request(variant: str, params: dict[str, Any]) -> tuple[SpiralRules, int, int]:
    """Validate ``params`` against ``variant``'s rules and return the
    :class:`SpiralRules` to draw with and the resolved metal levels."""
    from .decks import get_nominal_dbu
    from .gen_base import GenError
    from .gen_layer_params import pdk_family

    family = pdk_family(variant)
    metals, _ = metal_ladder(family)
    winding, underpass = levels(params, metals)
    if winding - underpass != 1 or underpass < 1 or winding > len(metals):
        raise GenError(
            "generator 'spiral_inductor': winding_metal and underpass_metal must "
            f"name two adjacent metal levels of {family} (1..{len(metals)}), the "
            "winding directly above the underpass; resolved winding "
            f"{winding}, underpass {underpass}"
        )
    if params.get("shield") and underpass == 1:
        raise GenError(
            "generator 'spiral_inductor': shield occupies metal level 1; "
            "choose an underpass_metal of level 2 or higher"
        )
    dbu = get_nominal_dbu(family)
    width, spacing = params["width_um"], params["spacing_um"]
    symmetric = params.get("topology") in ("symmetric_ct", "differential")
    # A symmetric winding's outer leads and its bridge share the underpass
    # metal at spacing_um; the single-ended underpass meets no other shape.
    underpass_spacing = (
        (("spacing_um", spacing, "space", underpass),) if symmetric else ()
    )
    for name, value, check, level in (
        ("width_um", width, "width", winding),
        ("width_um", width, "width", underpass),
        ("spacing_um", spacing, "space", winding),
        *underpass_spacing,
    ):
        layer = metals[level - 1]
        rule = deck_rule(family, check, layer)
        if rule is not None and round(value / dbu) < rule[1]:
            raise GenError(
                f"generator 'spiral_inductor': params.{name} {value:g} um is "
                f"below the {family} minimum for metal level {level} "
                f"({layer[0]}/{layer[1]}, rule {rule[0]}: {rule[1] * dbu:g} um)"
            )
    rules = spiral_rules(family, winding, underpass, symmetric=symmetric)
    if symmetric:
        _check_top_metal_spacing(variant, spacing, (rules.winding, rules.underpass))
    if not rules.via_cut_um:
        raise GenError(
            "generator 'spiral_inductor': the "
            f"{family} deck declares no width rule for via layer "
            f"{rules.via[0]}/{rules.via[1]}, so no underpass via can be sized"
        )
    grid = rules.grid_um
    if not on_grid(width, 2 * grid):
        raise GenError(
            f"generator 'spiral_inductor': params.width_um {width:g} um must be "
            f"a multiple of {2 * grid:g} um (twice the {family} manufacturing "
            "grid) so both winding edges land on grid"
        )
    for name, value in (
        ("spacing_um", spacing),
        ("outer_diameter_um", params["outer_diameter_um"]),
    ):
        if not on_grid(value, grid):
            raise GenError(
                f"generator 'spiral_inductor': params.{name} {value:g} um must be "
                f"a multiple of the {family} manufacturing grid, {grid:g} um"
            )
    _check_landing_width(family, rules, width)
    return rules, winding, underpass


def _check_top_metal_spacing(variant: str, spacing: float, layers: Metals) -> None:
    """Both routing layers carry separate traces in a symmetric winding."""
    from .gen_base import GenError

    for layer in layers:
        floor = TOP_METAL_LANDING_SPACE_FLOOR_UM.get((variant, layer), 0.0)
        if spacing < floor:
            raise GenError(
                f"generator 'spiral_inductor': params.spacing_um {spacing:g} um is "
                f"below the {variant} minimum on layer {layer[0]}/{layer[1]} "
                f"(rule {TOP_METAL_LANDING_SPACE_FLOOR_RULE_ID}: {floor:g} um)"
            )


def _check_landing_width(family: str, rules: SpiralRules, width: float) -> None:
    """Refuse a ``width_um`` too narrow to enclose a 2x2 underpass via by the
    binding enclosure rule on both metals, naming that rule."""
    from .gen_base import GenError

    rule_id, enclosure = landing_enclosure(
        family, (rules.winding, rules.underpass), rules.via
    )
    needed = 2 * (via_array_extent(2, rules) + rules.via_enclosure_um)
    if width + 1e-9 < needed:
        binding = f", rule {rule_id}: {enclosure:g} um" if rule_id else ""
        raise GenError(
            f"generator 'spiral_inductor': params.width_um {width:g} cannot "
            "enclose a 2x2 underpass via on both metals (cut "
            f"{rules.via_cut_um:g} um, space {rules.via_space_um:g} um, "
            f"enclosure {rules.via_enclosure_um:g} um including one grid step"
            f"{binding}); use a width of at least "
            f"{snap_up(needed, 2 * rules.grid_um):g} um"
        )
