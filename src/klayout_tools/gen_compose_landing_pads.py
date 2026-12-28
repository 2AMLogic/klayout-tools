"""Via-drop landing-pad geometry helpers for ``klt gen-compose`` (issue #5803).

Landing-pad sizing lives in :mod:`.gen_compose_layer_rules` (the deck-floor
lookups and ``resolve_landing_pad_sizes``); this module holds everything
those sizes feed on the *check* side of the router:

* ``_make_landing_pad_side_um`` -- the per-request resolver for terminal
  and intermediate landing sizes. Compose uses its ``drawn_side`` and
  cached cut sizes for route collision checks on the output grid;
* ``_landing_and_widen_pad_boxes`` -- every pad box one leg draws (via-drop
  landing pads plus stub-widen boxes), extracted verbatim from
  ``compose()``'s ``_leg_conflict`` (#1520's own-block self-notch loop) so
  the pad-vs-pitch rejection can reuse the same boxes;
* ``_drawn_leg_intermediate_pad_regions`` -- relocated verbatim from
  ``gen_compose_routing.py``, which sat exactly at its per-file size
  ratchet ceiling (the same move ``gen_compose_layer_rules.py`` made in
  #5426, and ``gen_compose_via_cuts.py`` before that). ``gen_compose_routing``
  re-imports the name at module scope, so every pre-existing import path
  keeps resolving unchanged.

The *message* cluster that turned a pad conflict into the named
pad-vs-pitch rejection (``_leg_conflict_message``,
``_landing_pad_conflict_reason``, ``_terminal_pitch_um``,
``_pad_conflict_escape_note``, ``_pad_is_intermediate``,
``_pad_is_port_terminal``) moved to
:mod:`.gen_compose_pad_conflicts` when #6058 grew it past this file's own
size-ratchet ceiling; the still-referenced names are re-imported at module
scope below so pre-existing ``gen_compose_landing_pads.<name>`` import paths
keep resolving unchanged.

Landing-pad calculations share dimensions and array geometry with the drawing code.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_number
from .gen_compose_base import (
    _VIA_LANDING_SIZE_UM,
    GenComposeError,
    _drop_array_extra_um,
)
from .gen_compose_pad_conflicts import (  # noqa: F401 -- re-export (see above)
    _landing_pad_conflict_reason,
    _leg_conflict_message,
    _pad_is_intermediate,
    _pad_is_port_terminal,
    _pad_other_block_contact_reason,
)

#: One pad box a leg draws: ``(pad_layer, block_id, (x0, y0, x1, y1)_um,
#: drop)``. ``drop`` is the via_drops entry the pad came from (its
#: ``via_layer`` and position name the pair and terminal the message
#: path reports) -- ``None`` for a stub-widen box, which is not a
#: landing pad.
_LegPadBox = tuple[
    tuple[int, int],
    str,
    tuple[float, float, float, float],
    dict[str, Any] | None,
]


def _parse_landing_pad_override(raw: Any, where: str) -> float | None:
    """Type-check an optional ``routing.landing_pad_size_um`` (issue #5803).

    ``None``/absent means "keep the default pads" (``_VIA_LANDING_SIZE_UM``
    plus the per-pair area/enclosure floors, unchanged). Any other value
    must be a positive number of um. The *deck floor* is not checked here --
    the resolved PDK variant (and the actually-drawn ``(landing, via)``
    pairs) are not in scope at request-parse time; the floor rejection
    naming the binding rule lives in :func:`resolve_landing_pad_sizes`,
    which raises once the router has resolved which pairs this request
    really draws.
    """
    if raw is None:
        return None
    if not is_number(raw) or raw <= 0:
        raise GenComposeError(f"{where} must be a positive number when given")
    return float(raw)


def _parse_pad_policy(
    routing: dict[str, Any], routed: bool
) -> tuple[float | None, bool]:
    """``(landing_pad_size_um, minimal_ladder)`` -- the request's pad-sizing
    policy (issues #5803/#6058), lifted out of ``compose()`` (issue #9526
    needed the room): both errors fire in the same order as before, and the
    exclusion names the pad the mode sizes since #9526. ``(None, False)`` for
    a request that routes nothing.

    The two fields are competing policies for the same pads -- the override
    replaces the fixed baseline for *every* pad, the mode drops it from the
    *intermediate* pads and from each port-layer terminal pad (issue #9526)
    -- so honouring both would silently pick one per hop: name both fields
    and let the caller choose. Resolved before any label-derived landing is
    searched, since that search sizes its pads by the same policy (#7600).
    """
    if not routed or not routing:
        return None, False
    override_um = _parse_landing_pad_override(
        routing.get("landing_pad_size_um"), "request.routing.landing_pad_size_um"
    )
    raw_minimal_ladder = routing.get("minimal_ladder")
    if raw_minimal_ladder is None:
        return override_um, False
    if not isinstance(raw_minimal_ladder, bool):
        raise GenComposeError(
            "request.routing.minimal_ladder must be a boolean when given"
        )
    if raw_minimal_ladder and override_um is not None:
        raise GenComposeError(
            "request.routing.minimal_ladder and "
            "request.routing.landing_pad_size_um select two different "
            "pad-sizing policies and cannot be combined -- "
            "minimal_ladder sizes a ladder's intermediate hop pads and the "
            "port-layer terminal pads at their own per-pair deck floors "
            "while keeping the route-layer terminal pads, "
            "landing_pad_size_um replaces the fixed baseline for every pad; "
            "set one or the other"
        )
    return override_um, raw_minimal_ladder


class _LandingPadSideResolver:
    """Memoized ``((pad_layer, via_layer[, drop])) -> side_um`` resolver --
    what :func:`_make_landing_pad_side_um` returns.

    ``compose()`` builds one per request and threads it into every
    collision-check footprint builder (``drawn_leg_footprint_region``,
    :func:`_drawn_leg_intermediate_pad_regions`, ``_leg_conflict``'s #1520
    pad-box loop through ``drawn_side``, and its own-block escape checks).
    The self-notch check uses the side that drawing inserts for the pair.

    Without an override (the default) the resolver answers the fixed
    ``_VIA_LANDING_SIZE_UM`` baseline for every pair -- the exact footprint
    those builders assumed before #5803, byte-for-byte unchanged. With
    ``routing.landing_pad_size_um`` set it answers the drawn side,
    ``max(override, deck floor)``: the floor growth mirrors drawing
    (:func:`.gen_compose_layer_rules.resolve_landing_pad_sizes` rejects the
    request outright before drawing when the override is below the floor,
    so the grown value only ever reaches the checks for pairs whose floor
    is legal), keeping the two from disagreeing mid-flight.

    ``minimal_ladder`` (issue #6058) adds the optional third call argument,
    ``drop``: a landing that drop's own ``terminal_landing_layers`` marking
    (:func:`.gen_compose_routing._resolve_via_drops`) classifies as
    *intermediate* answers that hop's per-pair enclosure/area floor
    (:func:`.gen_compose_ladder_floors._intermediate_landing_pad_floor_um`)
    -- the drawn side without the contact-derived baseline -- instead of
    the baseline. Since issue #9526 the mode sizes one terminal landing the
    same way: the pad on the endpoint's own port layer, named by the drop's
    ``port_layer`` marking, answers
    :func:`.gen_compose_ladder_floors._port_landing_pad_floor_um`. The
    route-side terminal pad, a two-argument call (every pre-#6058 caller,
    and any drop without the marking), and the whole mode-off resolver still
    answer the baseline, so the mode-off footprints are byte-for-byte
    unchanged. The mode itself rides along as the ``minimal_ladder``
    attribute so message paths can name the escape hatch that matches the
    pad's own policy.

    Via sides come from the same ``via_drop_cut_side_um`` deck lookup
    ``compose()`` resolves its ``via_drop_size_um`` dict from -- never a
    second, private threshold.
    """

    def __init__(
        self,
        variant: str,
        override_um: float | None = None,
        minimal_ladder: bool = False,
    ) -> None:
        from .gen_compose_via_cuts import via_drop_cut_side_um

        self.minimal_ladder = minimal_ladder
        self._variant = variant
        self._override_um = override_um
        self._pair_cache: dict[
            tuple[tuple[int, int], tuple[int, int], str | None], float
        ] = {}
        self._via_cache: dict[tuple[int, int], float] = {}
        self._via_side_lookup = via_drop_cut_side_um

    def via_side_um(self, via_layer: tuple[int, int]) -> float:
        if via_layer not in self._via_cache:
            self._via_cache[via_layer] = self._via_side_lookup(self._variant, via_layer)
        return self._via_cache[via_layer]

    def __call__(
        self,
        pad_layer: tuple[int, int],
        via_layer: tuple[int, int],
        drop: dict[str, Any] | None = None,
    ) -> float:

        if self._override_um is None and not (
            self.minimal_ladder and self._deck_floor_role(drop, pad_layer)
        ):
            return _VIA_LANDING_SIZE_UM
        return self.drawn_side(pad_layer, via_layer, drop)

    def _deck_floor_role(
        self, drop: dict[str, Any] | None, pad_layer: tuple[int, int]
    ) -> str | None:
        """The landing's minimal-ladder role: ``"port"`` for the terminal
        pad on the endpoint's own port layer (#9526), ``"intermediate"``
        for a hop pad the ladder merely passes through (#6058), ``None``
        for every other landing -- the route-side terminal, a drop without
        the marking -- and for all of them whenever the mode is off."""
        if not self.minimal_ladder:
            return None
        if _pad_is_port_terminal(drop, pad_layer):
            return "port"
        if _pad_is_intermediate(drop, pad_layer):
            return "intermediate"
        return None

    def drawn_side(
        self,
        pad_layer: tuple[int, int],
        via_layer: tuple[int, int],
        drop: dict[str, Any] | None = None,
    ) -> float:
        """Landing size used by drawing and the own-block self-notch check."""
        role = self._deck_floor_role(drop, pad_layer)
        key = (pad_layer, via_layer, role)
        if key not in self._pair_cache:
            if role == "port":
                from .gen_compose_ladder_floors import _port_landing_pad_floor_um

                self._pair_cache[key] = _port_landing_pad_floor_um(
                    self._variant, pad_layer, via_layer, self.via_side_um(via_layer)
                )[0]
            elif role == "intermediate":
                from .gen_compose_ladder_floors import (
                    _intermediate_landing_pad_floor_um,
                )

                floor_side, _floors = _intermediate_landing_pad_floor_um(
                    self._variant, pad_layer, via_layer, self.via_side_um(via_layer)
                )
                self._pair_cache[key] = floor_side
            elif self._override_um is None:
                from .gen_compose_layer_rules import _landing_pad_side_um_for_pair

                self._pair_cache[key] = _landing_pad_side_um_for_pair(
                    self._variant, pad_layer, via_layer, self.via_side_um(via_layer)
                )
            else:
                from .gen_compose_layer_rules import _landing_pad_floor_um

                floor_side, _floors = _landing_pad_floor_um(
                    self._variant, pad_layer, via_layer, self.via_side_um(via_layer)
                )
                self._pair_cache[key] = max(self._override_um, floor_side)
        return self._pair_cache[key]


def _make_landing_pad_side_um(
    variant: str,
    override_um: float | None = None,
    minimal_ladder: bool = False,
) -> _LandingPadSideResolver:
    """Build the per-request landing-pad side resolver (issues #5803/#6058).

    See :class:`_LandingPadSideResolver` for the resolution contract; the
    factory keeps the pre-#6058 call shape (and every
    ``side_for_pair(pad, via)`` call site) unchanged.
    """
    return _LandingPadSideResolver(variant, override_um, minimal_ladder)


def _marked_via_drop_entry(
    pos: tuple[float, float],
    terminal_layers: tuple[tuple[int, int], tuple[int, int]],
    hop: tuple[tuple[int, int], tuple[int, int], tuple[int, int]],
    drop_array: dict[str, Any] | None,
    block_id: str,
    port_layer: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """One hop's via_drops entry (``hop`` is :data:`._ViaDropHop`), with the
    #6058 terminal-landing marking.

    The two planes an endpoint's own ladder terminates on -- its port's own
    layer and the leg's effective route layer, passed as
    ``terminal_layers`` -- are *terminal* landings; every other level the
    ladder passes through is *intermediate*. Recorded per hop in
    ``terminal_landing_layers`` (a ``landing_layers`` entry can be terminal
    at this endpoint and intermediate at another -- a second net's ladder
    can pass through this net's own terminal plane) so pad sizing, the
    collision-check footprints and drawing all classify one landing the
    same way. ``routing.minimal_ladder`` is the only consumer that
    shrinks a pad below today's size, and it reads exactly this marking --
    absent (a caller-built drop), the pad keeps today's terminal sizing,
    unchanged.

    ``port_layer`` (issue #9526) says which of the two terminal planes is
    the endpoint's own port layer, recorded as ``port_layer`` so the mode
    can size that terminal pad at the port-layer deck floor too. ``None``
    when the caller does not say, and for a well tap -- its diffusion tie
    is the ladder's first terminal landing and keeps the full pad -- in
    which case no landing of the entry is a port-layer one.

    Everything else is the pre-#6058 entry
    (:func:`.gen_compose_routing._resolve_via_drops`) verbatim, including
    the #1520 ``block_id``: which endpoint's own block this drop's landing
    pad lands on -- lets a caller-side conflict check (compose()'s own
    ``_leg_conflict``) test the pad against *that* block's own drawn
    geometry, not just against other already-accepted nets.
    """
    via_layer, metal_a, metal_b = hop
    terminal = frozenset(terminal_layers)
    return {
        "x_um": pos[0],
        "y_um": pos[1],
        "via_layer": via_layer,
        "landing_layers": (metal_a, metal_b),
        "terminal_landing_layers": tuple(
            layer for layer in (metal_a, metal_b) if layer in terminal
        ),
        "port_layer": port_layer,
        **({"array": drop_array} if drop_array else {}),
        "block_id": block_id,
    }


def _landing_and_widen_pad_boxes(
    via_drops: list[dict[str, Any]],
    stub_widen: list[dict[str, Any]],
    layer: tuple[int, int] | None,
    sizes: _LandingPadSideResolver,
    dbu: float,
) -> list[_LegPadBox]:
    """Own-block landing and stub-widen boxes in the composed frame (µm).

    Landings use the writer's integer box on the composed grid. Stub-widen
    boxes retain their own width and length. Drops without an owning block
    predate this check and are skipped.
    """
    from .gen_compose_via_cuts import drawn_landing_box

    boxes: list[_LegPadBox] = []
    for drop in via_drops:
        block_id = drop.get("block_id")
        if block_id is None:
            continue
        via_layer = drop["via_layer"]
        for pad_layer in dict.fromkeys(drop.get("landing_layers", ())):
            side = sizes.drawn_side(pad_layer, via_layer, drop)
            box = drawn_landing_box(drop, side, sizes.via_side_um(via_layer), dbu)
            bounds = (box.left * dbu, box.bottom * dbu, box.right * dbu, box.top * dbu)
            boxes.append((pad_layer, block_id, bounds, drop))
    for widen in stub_widen:
        block_id = widen.get("block_id")
        if block_id is None or layer is None:
            continue  # pre-#1520 caller-built stub_widen -- skip
        cx, cy = widen["x_um"], widen["y_um"]
        half_um = widen["width_um"] / 2.0
        length_um = widen["length_um"]
        if widen["direction_deg"] == 90:
            box = (cx - half_um, cy, cx + half_um, cy + length_um)
        else:  # 270
            box = (cx - half_um, cy - length_um, cx + half_um, cy)
        boxes.append((layer, block_id, box, None))
    return boxes


def _landing_pad_box(
    drop: dict[str, Any],
    layer: tuple[int, int] | None,
    dbu: float,
    side_for_pair: Any,
    cut_side_um: Any,
) -> Any:
    """One landing on the output grid, including via-array growth and cut rounding."""
    import klayout.db as kdb

    from .gen_compose_via_cuts import drawn_landing_box

    side = (
        side_for_pair(layer, drop["via_layer"], drop)
        if side_for_pair is not None and layer is not None
        else _VIA_LANDING_SIZE_UM
    )
    if cut_side_um is not None:
        return drawn_landing_box(drop, side, cut_side_um(drop["via_layer"]), dbu)
    # A caller without a PDK uses the original nominal footprint.
    half = round((side + _drop_array_extra_um(drop)) / (2 * dbu))
    cx, cy = (round(drop[key] / dbu) for key in ("x_um", "y_um"))
    return kdb.Box(cx - half, cy - half, cx + half, cy + half)


def _pad_spacing_allows_climb(
    drops: list[dict[str, Any]],
    layer: tuple[int, int] | None,
    sizes: _LandingPadSideResolver,
    dbu: float,
    other_region: Any,
    spacing_dbu: int,
) -> bool:
    """Preserve the router's nominal-pad spacing boundary (#8819).

    Before diagnostics used the writer's outward-rounded box, a spacing miss
    could climb if the nominal pads all cleared the neighbour (a backbone
    miss), or if any nominal pad overlapped it. Only the gap between those
    cases kept the leg on its plane. Use the original nearest-grid boxes for
    that decision, including its default floor on non-minimal landings --
    every landing ``routing.minimal_ladder`` leaves at today's size; the
    ones it sizes at a deck floor, intermediate (#6058) and port-layer
    (#9526) alike, are nominal at that floor.
    """
    import klayout.db as kdb

    def nominal_side(pad_layer, via, drop):
        side = sizes.drawn_side(pad_layer, via, drop)
        if getattr(sizes, "minimal_ladder", False) and (
            _pad_is_intermediate(drop, pad_layer)
            or _pad_is_port_terminal(drop, pad_layer)
        ):
            return side
        return max(_VIA_LANDING_SIZE_UM, side)

    pads = kdb.Region()
    for drop in drops:
        if layer in (drop.get("landing_layers") or ()):
            pads.insert(_landing_pad_box(drop, layer, dbu, nominal_side, None))
    if not (pads & other_region).is_empty():
        return True
    return (pads.sized(spacing_dbu) & other_region).is_empty()


def _drawn_leg_intermediate_pad_regions(
    via_drops: list[dict[str, Any]],
    dbu: float,
    route_layer: tuple[int, int] | None,
    side_for_pair: Any = None,
    cut_side_um: Any = None,
) -> dict[tuple[int, int], Any]:
    """Every via-drop landing-pad box this leg draws on a physical layer
    *other than* its own primary ``route_layer``, grouped by that pad's own
    layer (issue #1913).

    :func:`~.gen_compose_routing.drawn_leg_footprint_region` deliberately
    excludes a multi-hop via-drop ladder's intermediate/far landing pads --
    they are not part of the leg's footprint *on route_layer* -- and the
    module docstring for that function pointed at `klt drc` as the backstop
    for a cross-net short that lives entirely on one of those excluded
    planes. That pointer is wrong: two shapes that overlap on one layer
    *merge* into a single polygon in the composed GDS, which is a short,
    not a spacing violation, so no rule deck has anything to flag.

    This is the complement of
    :func:`~.gen_compose_routing.drawn_leg_footprint_region`: the
    landing-pad geometry it leaves out, keyed by the pad's own layer so the
    route-vs-route collision check in :func:`compose` can compare it against
    another already-accepted net's footprint on that *same* plane -- even
    though neither net's own primary routing layer names it.

    ``side_for_pair`` (issue #5803) sizes each pad for its own
    ``(landing, via)`` pair -- the drawn side -- instead of the fixed
    ``_VIA_LANDING_SIZE_UM`` baseline every pad assumed before #5803; the
    default (``None``) keeps that baseline, unchanged. Since #6058 the
    resolver accepts the drop itself as a third argument, so a
    ``routing.minimal_ladder`` request's intermediate pads are measured at
    their shrunk, per-pair floor side (checks match drawing); a two-
    argument call or an unmarked drop keeps the pre-#6058 answer.

    Returns ``{}`` when ``route_layer`` is ``None`` -- a caller that
    genuinely does not know its own leg's layer already gets every via-drop
    pad folded into the single conservative region
    :func:`~.gen_compose_routing.drawn_leg_footprint_region` returns for
    that case, so there is nothing left here to separate out.
    """
    import klayout.db as kdb

    regions: dict[tuple[int, int], Any] = {}
    if route_layer is None:
        return regions

    for drop in via_drops:
        landing_layers = drop.get("landing_layers")
        if not landing_layers:
            continue
        # dict.fromkeys dedupes the common case where both layers of a hop
        # happen to be identical (mirrors the same idiom in
        # `_leg_conflict`'s own-block pad self-notch loop).
        for pad_layer in dict.fromkeys(landing_layers):
            if pad_layer == route_layer:
                continue  # already part of drawn_leg_footprint_region
            box = _landing_pad_box(drop, pad_layer, dbu, side_for_pair, cut_side_um)
            region = regions.get(pad_layer)
            if region is None:
                region = kdb.Region()
                regions[pad_layer] = region
            region.insert(box)

    return regions
