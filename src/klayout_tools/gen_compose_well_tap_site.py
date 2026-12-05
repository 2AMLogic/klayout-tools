"""The deck-derived well tie and the site it needs (#8879).

Companion of :mod:`.gen_compose_well_tap`, the compose() integration. This
module holds what is read off the decks and measured on geometry:

* :class:`WellTapStack`/:func:`stack_for` -- one family's well tie, read off
  its extraction deck (``tap``/``contact``/``metals[0]``) with the implant
  and margins its curated DRC deck gives it, or, on a family with a
  dedicated tap mask, the implant ``klt gen`` draws around a well-tie ring;
* :func:`tap_floor` -- the side the tap diffusion must clear;
* :func:`site_constraint` -- why a tie cannot legally be drawn at an endpoint
  (outside the well, on device diffusion or a gate, or with an implant that
  would cover other geometry), or ``None`` for a clear site;
* :func:`enclosure_margin` -- the deck's own ``enclosing``/``enclosed`` rule
  between two layers, derived-region rules included.

Nothing here is a second private rule table: every threshold is a rule in
``decks.get_deck`` for the resolved family, and every box is the box the
compose writer draws.
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

import klayout.db as kdb

from .decks import ExtractionDeck, UnknownDeckError, get_deck, get_nominal_dbu
from .decks.plain_rules import largest_plain_rule_um
from .gen import PDK_ROLE_LAYERS, GenError, pdk_family
from .gen_base import WELL_ENCLOSURE_MARGIN_UM
from .gen_compose_layer_rules import min_width_um_for_layer
from .gen_compose_via_cuts import drawn_landing_box
from .gen_ring_implant import well_tie_implant


class WellTapStack(NamedTuple):
    """One family's well tie, as ``(layer, datatype)`` pairs from its decks.

    ``tap`` is the diffusion the deck recognizes as the tie (``deck.tap``, or
    ``deck.active`` on a family that derives the tie from an implant);
    ``implant`` is the implant drawn over it, ``None`` on a family whose tie
    needs none; ``implant_margin_um`` is how far the implant extends past the
    tap.
    """

    well: tuple[int, int]
    tap: tuple[int, int]
    implant: tuple[int, int] | None
    contact: tuple[int, int]
    conductor: tuple[int, int]
    implant_margin_um: float


def stack_for(deck: ExtractionDeck, variant: str) -> WellTapStack | None:
    """The family's well tie, or ``None`` when its deck defines none.

    ``tap`` is ``deck.tap`` where the family draws one and ``deck.active``
    where extraction derives the tie from ``tap_nplus``-covered diffusion
    inside the well (``extract.py``'s derived tap); ``_tie_implant`` reads
    what is drawn over it.
    """
    if deck.tap is None and deck.tap_nplus is None:
        return None
    implant, margin = _tie_implant(deck, variant)
    return WellTapStack(
        deck.nwell,
        deck.tap or deck.active,
        implant,
        deck.contact,
        deck.metals[0],
        margin,
    )


def _tie_implant(
    deck: ExtractionDeck, variant: str
) -> tuple[tuple[int, int] | None, float]:
    """``(implant, margin_um)`` drawn over the family's tie.

    A family that derives the tie from ``tap_nplus``-covered diffusion draws
    the extraction deck's own implant, by the margin of the curated DRC
    deck's implant-enclosing-diffusion rule; where that deck transcribes none
    (sg13g2's nSD), the margin the generators hold a well around a tie
    (:data:`.gen_base.WELL_ENCLOSURE_MARGIN_UM`). A family with a dedicated
    tap mask draws what ``klt gen`` puts around a well-tie ring
    (:func:`_ring_tie_implant`).
    """
    if deck.tap is not None:
        return _ring_tie_implant(variant)
    implant = deck.tap_nplus
    if implant is None:
        return None, 0.0
    rule = enclosure_margin(variant, implant, deck.active)
    return implant, rule[0] if rule is not None else WELL_ENCLOSURE_MARGIN_UM


def _ring_tie_implant(variant: str) -> tuple[tuple[int, int] | None, float]:
    """The implant ``klt gen`` draws around a well-tie ring on the family
    ``variant`` resolves to, at the ring's margin -- sky130's ``nsdm`` over
    ``tap`` (issue #9037) -- or ``(None, 0.0)`` where the tie needs none."""
    try:
        ring = well_tie_implant(pdk_family(variant))
    except GenError:
        return None, 0.0
    if ring is None:
        return None, 0.0
    implant, margin = ring
    return (implant.layer, implant.datatype), margin


def site_constraint(
    stack: WellTapStack,
    deck: ExtractionDeck,
    variant: str,
    pos: tuple[float, float],
    block_id: str,
    geometry: Any,
    dbu: float,
    sizes: Any,
) -> str | None:
    """Why a well tie cannot be drawn at ``pos`` (composed frame, µm) on
    ``block_id``, or ``None`` when the site is clear.

    ``geometry`` is compose's own per-(block, layer) reader of drawn shapes
    in the composed frame and ``sizes`` its landing-pad resolver, so the box
    checked here is the box the writer draws.
    """
    box = _tap_box(pos, stack, sizes, dbu)

    def drawn(layer: tuple[int, int]) -> Any:
        found = geometry(block_id, layer, dbu)
        return None if found is None else found["region"]

    return (
        _well_constraint(stack, variant, pos, box, drawn, dbu)
        or _diffusion_constraint(deck, variant, stack, box, drawn, dbu)
        or _implant_constraint(deck, variant, stack, box, drawn, dbu)
    )


def tap_floor(variant: str, stack: WellTapStack, sizes: Any) -> tuple[float, str]:
    """``(side_um, rule_id)`` the tap diffusion must clear: its layer's
    minimum width, or the contact plus twice the deck's enclosure margin,
    whichever is larger."""
    width = min_width_um_for_layer(variant, stack.tap) or (0.0, "")
    enclosure = enclosure_margin(variant, stack.tap, stack.contact) or (0.0, "")
    needed = sizes.via_side_um(stack.contact) + 2 * enclosure[0]
    return (needed, enclosure[1]) if needed > width[0] else width


def enclosure_margin(
    variant: str,
    enclosing: tuple[int, int],
    enclosed: tuple[int, int],
    scope: tuple[int, int] | None = None,
) -> tuple[float, str] | None:
    """The curated DRC deck's smallest ``enclosing``/``enclosed`` threshold
    by which ``enclosing`` must surround ``enclosed``, as ``(um, rule_id)``;
    ``None`` when the deck transcribes no such rule.

    A derived rule selects its region by a second layer -- sg13g2 scopes
    ``nwell.enclosing.nactiv.1`` to n+ Activ by intersecting nSD -- so
    ``scope`` names the implant the region is drawn with, and a rule scoped
    to another doping (the p+ or thick-oxide variants) is skipped.
    """
    try:
        rules = get_deck(pdk_family(variant))
        unit = get_nominal_dbu(pdk_family(variant))
    except (GenError, UnknownDeckError):
        return None
    matches = [
        (rule.threshold_dbu * unit, rule.id)
        for rule in rules
        if _is_enclosing(rule, enclosing, enclosed)
        or _is_enclosed(rule, enclosing, enclosed, scope)
    ]
    return min(matches) if matches else None


# --- the tap box and the three site checks -----------------------------------


def _tap_box(
    pos: tuple[float, float], stack: WellTapStack, sizes: Any, dbu: float
) -> Any:
    """The tap diffusion exactly as the writer draws it: the contact hop's
    landing pad on the tie's diffusion layer, on the output grid."""
    return drawn_landing_box(
        {"x_um": pos[0], "y_um": pos[1]},
        sizes.drawn_side(stack.tap, stack.contact, None),
        sizes.via_side_um(stack.contact),
        dbu,
    )


def _well_constraint(
    stack: WellTapStack,
    variant: str,
    pos: tuple[float, float],
    box: Any,
    drawn: Any,
    dbu: float,
) -> str | None:
    """The tap, with the deck's well enclosure, must lie inside the well
    under the pin: a tie poking out is a substrate tie on the same net."""
    well = drawn(stack.well)
    if well is None:
        return (
            f"the block draws nothing on the well layer {stack.well}, so "
            "there is no well to tie"
        )
    px, py = (round(value / dbu) for value in pos)
    under = well.interacting(kdb.Region(kdb.Box(px - 1, py - 1, px + 1, py + 1)))
    if under.is_empty():
        return f"the pin does not lie on the block's well layer {stack.well}"
    margin = enclosure_margin(variant, stack.well, stack.tap, stack.implant) or (
        0.0,
        "",
    )
    grow = _dbu(margin[0], dbu)
    need = kdb.Region(box.enlarged(grow, grow))
    if not (need - under).is_empty():
        return _short_well(need, under, stack, box, margin, dbu)
    return None


def _short_well(
    need: Any,
    under: Any,
    stack: WellTapStack,
    box: Any,
    margin: tuple[float, str],
    dbu: float,
) -> str:
    """The message for a tap the well under the pin cannot enclose."""
    rule = (
        f"{stack.well} must enclose it by {margin[0]:g}um ({margin[1]})"
        if margin[1]
        else f"it must lie inside {stack.well}"
    )
    shortfall = _shortfall_um(need, under, box, margin, dbu)
    return (
        f"the {box.width() * dbu:g}um tap does not fit in the well under the pin "
        f"-- {rule}, and the well falls {shortfall:g}um short"
    )


def _shortfall_um(
    need: Any, under: Any, box: Any, margin: tuple[float, str], dbu: float
) -> float:
    """How far (um) the well ``under`` must grow to cover ``need`` -- a
    bisection on whole database units, bounded by the grown tap's diagonal."""
    lo, hi = 0, box.width() + box.height() + 2 * _dbu(margin[0], dbu)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if (need - under.sized(mid)).is_empty():
            hi = mid
        else:
            lo = mid
    return hi * dbu


def _diffusion_constraint(
    deck: ExtractionDeck,
    variant: str,
    stack: WellTapStack,
    box: Any,
    drawn: Any,
    dbu: float,
) -> str | None:
    """The tap must sit on bare well: clear of the block's own diffusion and
    gates by the deck's same-layer spacing (an overlapped source or drain
    would be tied to the well)."""
    for layer in dict.fromkeys((stack.tap, deck.active, deck.poly)):
        region = drawn(layer)
        spacing = _layer_floor(variant, layer, "space")
        if region is None or spacing is None:
            continue
        if _too_close(region, kdb.Region(box), spacing[0], dbu):
            return (
                f"the tap on layer {stack.tap} would overlap or come within "
                f"{spacing[0]:g}um of the block's own drawn {layer} "
                f"('{spacing[1]}') -- a well tie must sit on bare well, "
                "clear of device diffusion and gates"
            )
    return None


def _implant_constraint(
    deck: ExtractionDeck,
    variant: str,
    stack: WellTapStack,
    box: Any,
    drawn: Any,
    dbu: float,
) -> str | None:
    """The implant may cover only its own tap: not the opposite implant and
    not any other diffusion (which would re-dope a device terminal). It also
    keeps the deck's same-implant spacing from the block's own implant where
    the two do not touch -- touching merges two shapes of one doping, which
    is legal. That spacing is a ``space`` rule, or else an ``isolated`` one
    (sky130's ``nsdm.space.1``), which measures exactly the non-touching
    case."""
    if stack.implant is None:
        return None
    grow = _dbu(stack.implant_margin_um, dbu)
    implant = kdb.Region(box.enlarged(grow, grow))  # the square draw_implant draws
    excess = implant - kdb.Region(box)
    opposite = _opposite_implant(deck, variant)
    for layer, probe in ((opposite, implant), (stack.tap, excess)):
        region = drawn(layer) if layer is not None else None
        if region is not None and not region.interacting(probe).is_empty():
            return (
                f"the {stack.implant} implant a tie on layer {stack.tap} "
                f"needs would cover the block's own {layer} geometry -- a "
                "well tie must sit on bare well"
            )
    spacing = _layer_floor(variant, stack.implant, "space") or _layer_floor(
        variant, stack.implant, "isolated"
    )
    if spacing is not None and _near_miss(
        drawn(stack.implant), implant, spacing[0], dbu
    ):
        return (
            f"the {stack.implant} implant a tie on layer {stack.tap} needs "
            f"would come within {spacing[0]:g}um of the block's own "
            f"{stack.implant} ('{spacing[1]}') -- the site has no room for "
            "the implant"
        )
    return None


def _opposite_implant(deck: ExtractionDeck, variant: str) -> tuple[int, int] | None:
    """The implant of the doping opposite the tie's: the extraction deck's
    own ``tap_pplus``, else -- a family whose deck declares none, as
    sky130's -- its ``pplus`` role, the implant ``klt gen`` draws around a
    substrate-tie ring."""
    if deck.tap_pplus is not None:
        return deck.tap_pplus
    try:
        return PDK_ROLE_LAYERS[pdk_family(variant)].get("pplus")
    except (GenError, KeyError):
        return None


def _too_close(region: Any, probe: Any, spacing_um: float, dbu: float) -> bool:
    """Whether ``probe`` touches ``region`` or comes within ``spacing_um``."""
    if not region.interacting(probe).is_empty():
        return True
    clearance = _dbu(spacing_um, dbu)
    return spacing_um > 0 and not region.separation_check(probe, clearance).is_empty()


def _near_miss(region: Any, probe: Any, spacing_um: float, dbu: float) -> bool:
    """Whether ``probe`` comes within ``spacing_um`` of ``region`` without
    touching it (``None`` region: nothing is drawn there)."""
    if region is None or spacing_um <= 0:
        return False
    others = region.not_interacting(probe)
    return (
        not others.is_empty()
        and not others.separation_check(probe, _dbu(spacing_um, dbu)).is_empty()
    )


# --- deck lookups ------------------------------------------------------------


def _layer_floor(
    variant: str, layer: tuple[int, int] | None, check: str
) -> tuple[float, str] | None:
    """A layer's minimum ``check`` (``width``/``space``) threshold: its
    plain rule, else the smallest derived one on that layer (gf180mcu scopes
    every Comp rule by voltage or marker, so none is plain)."""
    plain = largest_plain_rule_um(pdk_family(variant), layer, check)
    if plain is not None:
        return plain
    try:
        rules = get_deck(pdk_family(variant))
        unit = get_nominal_dbu(pdk_family(variant))
    except (GenError, UnknownDeckError):
        return None
    derived = [
        (rule.threshold_dbu * unit, rule.id)
        for rule in rules
        if rule.check == check
        and rule.layer == layer
        and rule.derived_layer is not None
        and rule.derived_layer.base == layer
    ]
    return min(derived) if derived else None


def _is_enclosing(
    rule: Any, enclosing: tuple[int, int], enclosed: tuple[int, int]
) -> bool:
    return (
        rule.check == "enclosing"
        and rule.layer == enclosing
        and rule.other_layer == enclosed
    )


def _is_enclosed(
    rule: Any,
    enclosing: tuple[int, int],
    enclosed: tuple[int, int],
    scope: tuple[int, int] | None,
) -> bool:
    """An ``enclosed`` rule names its enclosing layer in ``other_layer`` and
    its region through ``derived_layer`` (``base`` intersected with
    ``intersect_with``)."""
    derived = rule.derived_layer
    if rule.check != "enclosed" or rule.other_layer != enclosing or derived is None:
        return False
    region = {derived.base, derived.intersect_with} - {None}
    if enclosed not in region:
        return False
    return scope is None or scope in region or len(region) == 1


def _dbu(value_um: float, dbu: float) -> int:
    """A distance in whole database units, rounded away from zero."""
    return math.ceil(value_um / dbu - 1e-9)
