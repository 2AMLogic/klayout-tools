"""Minimal-ladder landing-pad floors for ``klt gen-compose`` (#6058, #9526).

The per-pair deck floors a ``routing.minimal_ladder`` via-drop pad is sized
to, and the resolvers that map a request's ``via_drops`` onto them -- kept
out of ``gen_compose_layer_rules.py``, which stands at 430 lines after
the #6612 top-metal floor: all of this PR's additions there would pass its
500-line per-file size ratchet. The terminal-pad resolvers these are the
counterpart of (``_landing_pad_floor_um``, ``resolve_landing_pad_sizes``)
and the deck lookups they build on (width / area / plain and
two-adjacent-edges enclosure) stay in ``gen_compose_layer_rules``, which this
module imports at module scope; that module never imports this one.

Two landings of a ladder take a floor here instead of the contact-derived
baseline: every *intermediate* hop pad (#6058), and the *terminal* pad on
the endpoint's own port layer (#9526) -- the pad the pin itself sits under.
The terminal pad on the route layer keeps today's sizing.

The composition API re-exports ``_resolve_intermediate_landing_pad_sizes``.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_compose_base import _VIA_DROP_SIZE_UM, _VIA_LANDING_SIZE_UM
from .gen_compose_layer_rules import (
    _landing_pad_floor_um,
    _min_area_um2_for_layer,
    _min_enclosing_adjacent_margin_um_for_layer,
    _min_enclosing_margin_um_for_layer,
    min_width_um_for_layer,
)


def _intermediate_landing_pad_floor_um(
    variant: str,
    pad_layer: tuple[int, int],
    via_layer: tuple[int, int],
    via_side_um: float,
) -> tuple[float, list[tuple[str, float]]]:
    """The deck floor a *minimal-ladder* intermediate pad must clear (#6058).

    Returns ``(floor_side_um, floors)`` in :func:`_landing_pad_floor_um`'s
    own shape, but without the fixed contact-derived baseline: an
    intermediate hop pad is sized by what its own deck rules actually
    require -- the pad layer's minimum-area side, its minimum-width rule
    (a square's side is its width), the via side plus twice the pair's
    plain enclosure margin, and, new here, the via side plus twice the
    pair's two-adjacent-edges enclosure margin (a centered square's four
    margins are equal, so satisfying ``enclosing_adjacent`` takes
    ``via_side + 2 * threshold``, exactly the plain-enclosure shape; on
    sky130 that is what floors a met1 pad over via1 at 0.32um rather than
    ``met1.enclosing.via.1``'s 0.26um).

    When the resolved deck declares *neither* enclosure rule for the pair,
    the floor falls back to the fixed ``_VIA_LANDING_SIZE_UM`` baseline:
    the baseline exists precisely to guarantee contact-class enclosure, so
    a deck that says nothing about this pair gives no information that
    would justify shrinking below it (issue #6058's "keep a conservative
    existing size where the deck provides insufficient information to
    justify shrinking"). Same for an unresolvable family/deck -- the
    mode-off size is the conservative answer there too.
    """
    floor_side = 0.0
    floors: list[tuple[str, float]] = []
    area_floor = _min_area_um2_for_layer(variant, pad_layer)
    if area_floor is not None:
        needed = math.sqrt(area_floor[0])
        floors.append((area_floor[1], needed))
        floor_side = max(floor_side, needed)
    width_floor = min_width_um_for_layer(variant, pad_layer)
    if width_floor is not None:
        floors.append((width_floor[1], width_floor[0]))
        floor_side = max(floor_side, width_floor[0])
    enclosure = _min_enclosing_margin_um_for_layer(variant, pad_layer, via_layer)
    if enclosure is not None:
        needed = via_side_um + 2 * enclosure[0]
        floors.append((enclosure[1], needed))
        floor_side = max(floor_side, needed)
    adjacent = _min_enclosing_adjacent_margin_um_for_layer(
        variant, pad_layer, via_layer
    )
    if adjacent is not None:
        needed = via_side_um + 2 * adjacent[0]
        floors.append((adjacent[1], needed))
        floor_side = max(floor_side, needed)
    if enclosure is None and adjacent is None:
        floor_side = max(floor_side, _VIA_LANDING_SIZE_UM)
    return floor_side, floors


def _port_landing_pad_floor_um(
    variant: str,
    pad_layer: tuple[int, int],
    via_layer: tuple[int, int],
    via_side_um: float,
) -> tuple[float, list[tuple[str, float]]]:
    """The deck floor a *minimal-ladder* terminal pad on the endpoint's own
    port layer must clear (issue #9526).

    The counterpart of :func:`_intermediate_landing_pad_floor_um` for the
    one terminal pad the mode also sizes. By default that pad is the fixed
    ``_VIA_LANDING_SIZE_UM`` baseline whatever the deck requires on the port
    layer, so on a plane with no area or enclosure floor -- sky130 li1 over
    mcon -- a 0.42um pad on a 0.17um pin breaks ``li1.space.1`` against a
    minimum-pitch neighbour while the leg still reports ``routed: true``.

    Returns ``(floor_side_um, floors)`` in :func:`_landing_pad_floor_um`'s
    own shape, without the baseline: every floor the terminal path draws
    from -- the pad layer's minimum-area side, the via side plus twice the
    pair's plain enclosure margin, and the 5LM gf180mcu top metal's native
    ``MT.1``/``MT.4`` floors -- plus the two the intermediate floor adds,
    the pad layer's minimum-width rule and the via side plus twice the
    pair's two-adjacent-edges enclosure margin, all of it raised to the cut's
    own side (a pad smaller than its cut leaves the cut sticking out; a pair
    with an enclosure rule already implies it, one without does not). On
    sky130 that floors a li1 pad over mcon at 0.17um and a met1 pad over
    mcon at ``met1.enclosing_adjacent.mcon.1``'s 0.29um (m1.5, issue #10366;
    ``met1.area.1``'s 0.2881um before it, drawn as 0.29um on the grid either
    way), where the baseline drew 0.42um.

    The fallback differs from the intermediate floor's on purpose. An
    intermediate pad is the ladder's own invention, so a deck that declares
    no enclosure rule for the pair gives no information that would justify
    shrinking below the contact-derived baseline (#6058). The port layer is
    the plane the pin is already drawn on: whatever the deck declares for it
    is the size to draw, and only a deck that declares *no rule at all* for
    the pair -- or an unresolvable family/deck -- keeps the baseline, the
    same conservative answer.
    """
    floor_side, floors = _landing_pad_floor_um(
        variant, pad_layer, via_layer, via_side_um
    )
    width_floor = min_width_um_for_layer(variant, pad_layer)
    if width_floor is not None:
        floors.append((width_floor[1], width_floor[0]))
        floor_side = max(floor_side, width_floor[0])
    adjacent = _min_enclosing_adjacent_margin_um_for_layer(
        variant, pad_layer, via_layer
    )
    if adjacent is not None:
        needed = via_side_um + 2 * adjacent[0]
        floors.append((adjacent[1], needed))
        floor_side = max(floor_side, needed)
    if not floors:
        return _VIA_LANDING_SIZE_UM, floors
    return max(floor_side, via_side_um), floors


def _resolve_intermediate_landing_pad_sizes(
    routed_geometry: list[dict[str, Any]],
    variant: str,
    via_drop_size_um: dict[tuple[int, int], float],
) -> dict[tuple[tuple[int, int], tuple[int, int]], float]:
    """Landing-pad sides for **intermediate** hops only, keyed by pair (#6058).

    ``routing.minimal_ladder``'s drawing-side resolver: for every via_drops
    entry that carries the ``terminal_landing_layers`` marking
    (:func:`._gen_compose_routing._resolve_via_drops`), each of its
    ``landing_layers`` *not* in that marking is an intermediate plane of
    this endpoint's ladder, sized to :func:`_intermediate_landing_pad_floor_um`
    -- the per-pair enclosure/area/width floors, without the contact-derived
    baseline. The route-side terminal landing, and the port-layer terminal
    (:func:`_resolve_port_landing_pad_sizes`' own), are not this function's
    business -- nor are drops without the marking (a caller-built drop, or
    the whole ``klt route`` path): those keep
    :func:`resolve_landing_pad_sizes`'s own sizing, unchanged.

    A pair absent from the returned dict keeps its terminal size -- the
    conservative (never smaller) answer for any pair the marking did not
    cover. On a plane two hops share, each hop's own square is sized for
    its own cut; the concentric squares merge in the drawn GDS, and the
    union encloses both cuts.
    """
    sizes: dict[tuple[tuple[int, int], tuple[int, int]], float] = {}
    for route in routed_geometry:
        for drop in route.get("via_drops", []):
            terminal_layers = drop.get("terminal_landing_layers")
            if terminal_layers is None:
                continue  # unmarked (caller-built) drop -- no intermediate claim
            via_layer = drop["via_layer"]
            via_side = via_drop_size_um.get(via_layer, _VIA_DROP_SIZE_UM)
            for pad_layer in drop.get("landing_layers", ()):
                if pad_layer in terminal_layers:
                    continue  # terminal landing -- keeps today's sizing
                pair = (pad_layer, via_layer)
                if pair in sizes:
                    continue
                floor_side, _floors = _intermediate_landing_pad_floor_um(
                    variant, pad_layer, via_layer, via_side
                )
                sizes[pair] = floor_side
    return sizes


_PadPair = tuple[tuple[int, int], tuple[int, int]]


def _resolve_port_landing_pad_sizes(
    routed_geometry: list[dict[str, Any]],
    variant: str,
    via_drop_size_um: dict[tuple[int, int], float],
) -> dict[_PadPair, float]:
    """Landing-pad sides for the **port-layer** terminal pads, keyed by pair
    (issue #9526).

    ``routing.minimal_ladder``'s drawing-side resolver for the one terminal
    pad the mode sizes: for every via_drops entry that carries the
    ``port_layer`` marking (:func:`._gen_compose_landing_pads._marked_via_drop_entry`),
    the landing on that layer is sized to
    :func:`_port_landing_pad_floor_um`. The same drop's other landings are
    not this function's business: its intermediate planes are
    :func:`_resolve_intermediate_landing_pad_sizes`', and the route-side
    terminal keeps :func:`resolve_landing_pad_sizes`'s own sizing. A drop
    without the marking (caller-built, ``klt route``, or a well tap's
    diffusion tie) claims no pair.

    A dict of its own, beside the intermediate one, because one pair can
    take either role in a request -- (met1, mcon) is the port-layer terminal
    of a met1 pin and an intermediate plane of a li1 pin's ladder -- and the
    two floors need not agree: without an enclosure rule the intermediate
    floor keeps the baseline and the port floor does not. The writer picks
    the dict by the drop's own marking, never by the pair alone.
    """
    sizes: dict[_PadPair, float] = {}
    for route in routed_geometry:
        for drop in route.get("via_drops", []):
            port_layer = drop.get("port_layer")
            if port_layer is None:
                continue  # unmarked drop -- no port-layer claim
            via_layer = drop["via_layer"]
            pair = (port_layer, via_layer)
            if pair in sizes:
                continue
            via_side = via_drop_size_um.get(via_layer, _VIA_DROP_SIZE_UM)
            sizes[pair] = _port_landing_pad_floor_um(
                variant, port_layer, via_layer, via_side
            )[0]
    return sizes


def _resolve_minimal_ladder_pad_sizes(
    routed_geometry: list[dict[str, Any]],
    variant: str,
    via_drop_size_um: dict[tuple[int, int], float],
) -> tuple[dict[_PadPair, float], dict[_PadPair, float]]:
    """``(intermediate, port_layer)`` sides for drawing, resolved in one call
    so a ``routing.minimal_ladder`` request hands the writer both dicts and
    every other request neither (#6058, #9526)."""
    return (
        _resolve_intermediate_landing_pad_sizes(
            routed_geometry, variant, via_drop_size_um
        ),
        _resolve_port_landing_pad_sizes(routed_geometry, variant, via_drop_size_um),
    )
