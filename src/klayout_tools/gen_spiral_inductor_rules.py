"""Deck-derived rules for the ``spiral_inductor`` generator (issue #10068).

Every constant a spiral is drawn with is read from the resolved family's own
curated decks rather than restated here, so the generator and ``klt drc``
cannot disagree: the metal and via layers come from the extraction deck's
``metals``/``vias`` ladder (``vias[i]`` joins ``metals[i]`` to
``metals[i + 1]``), the minima from the DRC deck's own ``width``/``space``/
``enclosing`` rules, and the manufacturing grid from its ``ongrid`` rules.
Pure lookups: no ``klayout`` import.
"""

from __future__ import annotations

from typing import Any

from .gen_spiral_inductor import SpiralRules, on_grid

Metals = tuple[tuple[int, int], ...]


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
) -> tuple[str, float] | None:
    """``(rule id, um)`` of the largest-threshold plain ``check`` rule in
    ``family``'s DRC deck on ``layer`` against ``other`` (``None`` for a
    same-layer rule), or ``None`` when the deck declares none."""
    from .decks import get_deck, get_nominal_dbu

    dbu = get_nominal_dbu(family)
    matches = [
        (rule.id, rule.threshold_dbu * dbu)
        for rule in get_deck(family)
        if rule.check == check
        and rule.layer == layer
        and rule.other_layer == other
        and rule.derived_layer is None
        and rule.threshold_dbu is not None
        and rule.threshold_dbu > 0
    ]
    return max(matches, key=lambda match: match[1]) if matches else None


def _rule_text(family: str, rule: tuple[str, float] | None) -> str:
    if rule is None:
        return "no curated rule"
    return f"rule {rule[0]}: {rule[1]:g} um"


def spiral_rules(family: str, winding: int, underpass: int) -> SpiralRules:
    """Layers and via constants of a spiral winding on metal level
    ``winding`` whose underpass is the level directly below it. The via
    landing's enclosure is the tighter of the two metals' own rules plus one
    grid step, so a cut edge snapped to grid never dips under the rule."""
    from .decks import get_nominal_dbu
    from .gen_layer_params import cut_fixed_size_um, mfg_grid_um

    metals, vias = metal_ladder(family)
    via = vias[underpass - 1]
    winding_layer, underpass_layer = metals[winding - 1], metals[underpass - 1]
    cut = (
        cut_fixed_size_um(family, via)
        or (deck_rule(family, "width", via) or ("", 0.0))[1]
    )
    grid = max(
        mfg_grid_um(family, layer) for layer in (winding_layer, underpass_layer, via)
    ) or get_nominal_dbu(family)
    enclosure = max(
        (deck_rule(family, "enclosing", layer, via) or ("", 0.0))[1]
        for layer in (winding_layer, underpass_layer)
    )
    return SpiralRules(
        winding=winding_layer,
        underpass=underpass_layer,
        via=via,
        via_cut_um=cut,
        via_space_um=(deck_rule(family, "space", via) or ("", 0.0))[1],
        via_enclosure_um=enclosure + grid,
        grid_um=grid,
    )


def check_request(family: str, params: dict[str, Any]) -> tuple[SpiralRules, int, int]:
    """Validate ``params`` against ``family``'s decks and return the
    :class:`SpiralRules` to draw with and the resolved metal levels."""
    from .gen_base import GenError

    metals, _ = metal_ladder(family)
    winding, underpass = levels(params, metals)
    if winding - underpass != 1 or underpass < 1 or winding > len(metals):
        raise GenError(
            "generator 'spiral_inductor': winding_metal and underpass_metal must "
            f"name two adjacent metal levels of {family} (1..{len(metals)}), the "
            "winding directly above the underpass; resolved winding "
            f"{winding}, underpass {underpass}"
        )
    width, spacing = params["width_um"], params["spacing_um"]
    for name, value, check, level in (
        ("width_um", width, "width", winding),
        ("width_um", width, "width", underpass),
        ("spacing_um", spacing, "space", winding),
    ):
        layer = metals[level - 1]
        rule = deck_rule(family, check, layer)
        if rule is not None and value < rule[1]:
            raise GenError(
                f"generator 'spiral_inductor': params.{name} {value:g} um is "
                f"below the {family} minimum for metal level {level} "
                f"({layer[0]}/{layer[1]}, {_rule_text(family, rule)})"
            )
    rules = spiral_rules(family, winding, underpass)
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
    return rules, winding, underpass
