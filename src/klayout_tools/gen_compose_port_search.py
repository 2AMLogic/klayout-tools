"""Landing-search internals for ``klt gen-compose`` label-derived ports
(``blocks[].cell.ports_from_labels``, issue #2927; moved verbatim out of
``gen_compose_port_access.py`` in #5608 to stay under that file's size
ratchet).

:func:`_search_landing` finds the nearest legal via-stack landing on a
port net's own shapes: candidates are ranked by distance to the label
(ties by ``x`` then ``y``) and checked per candidate by
:func:`_first_rejection` against every other net's metal, the macro's
existing cuts, caller-named keep-out layers, and the pad footprints
themselves. The ladder and every pad/cut size are exactly what the
router draws at a pin (the via-drop ladder of
:func:`~.gen_compose_routing._resolve_via_drop_layer` and its
#1501/#2072/#2074/#2585 sizing), so a caller drawing what the search
certified reproduces the checked geometry. :func:`_far_landing_warning`
flags a landing more than one ladder footprint from its label (#9528).

Dependency direction mirrors ``gen_compose_port_access.py``:
``gen_compose`` and ``gen_compose_port_access`` names are imported only
inside functions (or under ``TYPE_CHECKING``), never at module level.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from .decks import UnknownDeckError, get_deck, get_nominal_dbu
from .gen import GenError
from .gen_compose_base import GenComposeError, LayerRuleError
from .gen_compose_pad_notch import _pad_introduced_notches_dbu
from .gen_compose_routing import (
    _BACKBONE_OFF_METALS_REASON,
    _resolve_via_drop_layer,
    pdk_family,
    resolve_route_layer,
)
from .gen_compose_via_cuts import _array_extra_um, _stack_sizes, landing_pad_half_dbu
from .gen_layer_params import mfg_grid_um

if TYPE_CHECKING:
    from .gen_compose_port_access import MacroNets, _LayerPair

#: Hard bound on how many grid points one net's bounding box may enumerate
#: before the caller must coarsen ``access.grid_um``.
_MAX_ENUMERATED_POINTS = 4_000_000

#: Sample rejected candidates kept per category in a no-legal-point error.
_REJECTION_SAMPLES = 3

#: A landing this much beyond one ladder footprint still counts as at it: the
#: distance is a ``hypot`` of two DBU multiples, exact to far better than this.
_FOOTPRINT_TOL_UM = 1e-9


def _min_spacing_um(variant: str, layer: _LayerPair) -> float:
    """Tightest plain ``space`` rule (um) on ``layer``; ``0.0`` if none."""
    try:
        family = pdk_family(variant)
        rules = get_deck(family)
        dbu_um = get_nominal_dbu(family)
    except (GenError, UnknownDeckError):
        return 0.0
    best = 0.0
    for rule in rules:
        if (
            rule.check == "space"
            and rule.layer == layer
            and rule.other_layer is None
            and rule.derived_layer is None
        ):
            best = max(best, rule.threshold_dbu * dbu_um)
    return best


def _array_pitches_um(
    variant: str,
    cuts_um: dict[_LayerPair, float],
    array: tuple[int, int],
    dbu_um: float,
) -> dict[_LayerPair, float]:
    """Centre-to-centre pitch (um) of each via layer's cut array: cut side +
    the deck's via spacing, rounded up to a multiple of twice the
    manufacturing grid so every cut of an even-sized array stays on grid
    when the array is centred on the landing point. Empty for ``[1, 1]``."""
    if array == (1, 1):
        return {}
    pitches: dict[_LayerPair, float] = {}
    for via, side in cuts_um.items():
        unit = 2 * (mfg_grid_um(pdk_family(variant), via) or dbu_um)
        raw = side + _min_spacing_um(variant, via)
        pitches[via] = math.ceil(raw / unit - 1e-9) * unit
    return pitches


def _box(x: int, y: int, half: int, grow: int = 0) -> Any:
    import klayout.db as kdb

    h = half + grow
    return kdb.Region(kdb.Box(x - h, y - h, x + h, y + h))


def _pad_self_notch(
    x: int,
    y: int,
    half: int,
    spacing_dbu: int,
    layer_region: Any,
) -> bool:
    """Whether inserting the pad footprint at ``(x, y)`` into the layer's
    merged metal *introduces* a same-polygon notch narrower than
    ``spacing_dbu`` (#5608). A pad wider than the run it lands on protrudes
    past it, and the merged polygon's concave gap is a real ``klt drc``
    finding -- a deck ``space`` check is net-agnostic *and* intra-polygon --
    even though both facing edges are the port net's own metal. Overlap
    alone is never a violation: the pad is *meant* to merge with the net it
    lands on.

    The decision is :func:`~.gen_compose_routing._pad_introduced_notches_dbu`,
    shared with ``_pad_self_notch_violation_um`` (#6314): only the layer
    polygons the pad touches are tested, so the cost per candidate follows
    those rather than the whole layer, and a notch the layer already carries
    away from the pad no longer rejects every candidate. A pad that touches
    no metal on this layer introduces nothing. ``False`` when
    ``spacing_dbu <= 0`` (no ``space`` rule to test, mirroring
    ``_pad_self_notch_violation_um``)."""
    import klayout.db as kdb

    if spacing_dbu <= 0:
        return False
    pad = kdb.Box(x - half, y - half, x + half, y + half)
    return bool(_pad_introduced_notches_dbu(layer_region, pad, spacing_dbu))


def _pad_self_space(
    x: int,
    y: int,
    half: int,
    spacing_dbu: int,
    layer_region: Any,
) -> bool:
    """Whether the pad footprint at ``(x, y)`` sits closer than
    ``spacing_dbu`` to a *non-touching* polygon of ``layer_region`` (#6440).

    The inter-polygon half of the same-net legality test that
    :func:`_pad_self_notch` starts: a pad landing between two separate
    shapes of its own net can leave a sub-``space`` gap to each, which is a
    net-agnostic ``met*.space.*`` finding even though both facing edges are
    the port net's own metal. ``_pad_self_notch`` cannot see it (the pad
    never merges with either shape, so there is no notch to find) and
    ``clearance`` skips the port net's own metal.

    **Overlap is exempt.** A polygon the pad touches or overlaps is the metal
    it is *meant* to land on and merge with, so it is dropped before the
    check -- the same exemption :func:`_pad_self_notch` makes, and the same
    shape as ``gen_compose_via_cuts``'s own-cut test. A gap *inside* the merged
    polygon the pad joins is a notch, and stays ``_pad_self_notch``'s.

    **Windowed, pad-relative.** Only polygons within ``spacing_dbu`` of the pad
    can be closer than ``spacing_dbu`` to it, so the check runs against those
    alone. They are *selected* (``interacting``), never clipped (``&``): a
    clipped polygon grows a fake edge at the window boundary, whereas a whole
    selected one yields exactly the verdict a whole-layer check would. Because
    the gap measured is always pad-to-shape, a sub-spacing gap that already
    exists elsewhere on the layer (DRC-dirty input) cannot reject a candidate
    that does not come near it.

    Other nets' metal is in ``layer_region`` too, but ``clearance`` (checked
    first in :func:`_first_rejection`) has already kept the pad
    ``spacing_dbu`` clear of it in a stricter, Chebyshev, metric -- so this
    only ever fires for the port net's own metal. ``False`` when
    ``spacing_dbu <= 0`` (no ``space`` rule to test)."""
    import klayout.db as kdb

    if spacing_dbu <= 0:
        return False
    pad = kdb.Region(kdb.Box(x - half, y - half, x + half, y + half))
    nearby = layer_region.interacting(_box(x, y, half, spacing_dbu))
    return not nearby.not_interacting(pad).separation_check(pad, spacing_dbu).is_empty()


def _own_net_rejection(
    x: int,
    y: int,
    pad_half: dict[_LayerPair, int],
    space_dbu: dict[_LayerPair, int],
    self_region: dict[_LayerPair, Any],
) -> tuple[str, str] | None:
    """``(category, detail)`` for the first same-net legality test a pad
    breaks, or ``None``: every pad layer is notch-checked (#5608) and then
    space-checked (#6440) against the metal it lands in. Both run only after
    ``clearance`` has cleared the pad of every *other* net."""
    for pair, half in pad_half.items():
        if _pad_self_notch(x, y, half, space_dbu[pair], self_region[pair]):
            return (
                "self_notch",
                f"pad {pair[0]}/{pair[1]} notches the net's own metal",
            )
    for pair, half in pad_half.items():
        if _pad_self_space(x, y, half, space_dbu[pair], self_region[pair]):
            return (
                "self_space",
                f"pad {pair[0]}/{pair[1]} too close to a separate shape of the "
                "net's own metal",
            )
    return None


def _first_rejection(
    x: int,
    y: int,
    pad_half: dict[_LayerPair, int],
    cut_half: dict[_LayerPair, int],
    space_dbu: dict[_LayerPair, int],
    obstacles: dict[_LayerPair, Any],
    keepout: Any,
    self_region: dict[_LayerPair, Any],
) -> tuple[str, str] | None:
    """``(category, detail)`` for the first rule the candidate breaks, or
    ``None`` when the whole stack at ``(x, y)`` is legal."""
    if keepout is not None:
        for pair, half in {**pad_half, **cut_half}.items():
            if not (keepout & _box(x, y, half)).is_empty():
                return "keep_out", f"{pair[0]}/{pair[1]} footprint on a keep-out layer"
    for pair, half in cut_half.items():
        if not (obstacles[pair] & _box(x, y, half, space_dbu[pair])).is_empty():
            return (
                "via_spacing",
                f"cut {pair[0]}/{pair[1]} too close to an existing via",
            )
    for pair, half in pad_half.items():
        if not (obstacles[pair] & _box(x, y, half, space_dbu[pair])).is_empty():
            return "clearance", f"pad {pair[0]}/{pair[1]} too close to another net"
    return _own_net_rejection(x, y, pad_half, space_dbu, self_region)


def _grid_candidates(
    net_region: Any,
    label_xy: tuple[int, int],
    step: int,
    cap: int,
    mfg_dbu: int = 1,
) -> tuple[list[tuple[int, int]], bool]:
    """Grid points whose centre lies inside ``net_region``, nearest to the
    label first (ties: x then y), at most ``cap`` of them; plus a truncated
    flag. Enumeration is per merged polygon (its own bbox), so cost follows the
    net's shapes rather than its overall bbox; a polygon that no grid point
    lands in contributes one manufacturing-grid point near its centre. Candidate
    order is fully determined by geometry, never by dict/set iteration."""
    import klayout.db as kdb

    polygons = list(net_region.merged().each())
    total = 0
    for poly in polygons:
        box = poly.bbox()
        nx = len(range(-(-box.left // step) * step, box.right + 1, step))
        ny = len(range(-(-box.bottom // step) * step, box.top + 1, step))
        total += nx * ny
    if total > _MAX_ENUMERATED_POINTS:
        raise GenComposeError(
            "ports_from_labels: the port net spans too many grid points "
            f"({total}) -- raise access.grid_um to coarsen the search"
        )

    found: set[tuple[int, int]] = set()
    for poly in polygons:
        box = poly.bbox()
        region = kdb.Region(poly)
        local = [
            (x, y)
            for x in range(-(-box.left // step) * step, box.right + 1, step)
            for y in range(-(-box.bottom // step) * step, box.top + 1, step)
            if not region.interacting(
                kdb.Region(kdb.Box(x, y, x + 1, y + 1))
            ).is_empty()
        ]
        if not local:
            cx, cy = (box.left + box.right) // 2, (box.bottom + box.top) // 2
            for px, py in (
                (round(cx / mfg_dbu) * mfg_dbu, round(cy / mfg_dbu) * mfg_dbu),
                (cx, cy),
            ):
                probe = kdb.Region(kdb.Box(px, py, px + 1, py + 1))
                if not region.interacting(probe).is_empty():
                    local = [(px, py)]
                    break
        found.update(local)
    points = list(found)
    lx, ly = label_xy
    points.sort(key=lambda p: ((p[0] - lx) ** 2 + (p[1] - ly) ** 2, p[0], p[1]))
    return points[:cap], len(points) > cap


def _foreign_metal(nets: MacroNets, own: Iterable[Any], pair: _LayerPair) -> Any:
    """Metal on ``pair`` that is not electrically part of ``own``.

    ``own`` is the extracted net a landing belongs to (several, for a net
    with two pins on the block): the layer's merged region minus those nets'
    shapes, in the macro's own frame at its own dbu. The obstacle
    :func:`_stack_obstacles` subtracts for the access search, and the same
    answer the default landing's own-block pad check needs for the pads it
    draws without a search (#8716).
    """
    import klayout.db as kdb

    foreign = nets.flat.get(pair, kdb.Region())
    for net in own:
        foreign = foreign - nets.net_shapes(net, pair)
    return foreign


def _stack_obstacles(
    nets: MacroNets,
    net: Any,
    pad_half: dict[_LayerPair, int],
    cut_half: dict[_LayerPair, int],
) -> tuple[dict[_LayerPair, Any], dict[_LayerPair, Any]]:
    """``(obstacles, self_region)`` per layer: the regions the landing must
    stay clear of -- every *other* net's metal under a pad, and every
    existing cut under a new cut -- plus the *full* merged per-layer region
    each pad lands in (the self-notch and self-space tests need the port
    net's own metal, which the net-subtracted obstacle omits, #5608/#6440)."""
    import klayout.db as kdb

    obstacles: dict[_LayerPair, Any] = {}
    self_region: dict[_LayerPair, Any] = {}
    for pair in pad_half:
        obstacles[pair] = _foreign_metal(nets, (net,), pair)
        self_region[pair] = nets.flat.get(pair, kdb.Region())
    for pair in cut_half:
        obstacles[pair] = nets.flat.get(pair, kdb.Region())
    return obstacles, self_region


def _keepout_region(nets: MacroNets, layers: list[_LayerPair]) -> Any:
    """Merged region of the caller's keep-out layers, or ``None`` if unset."""
    import klayout.db as kdb

    if not layers:
        return None
    keepout = kdb.Region()
    for pair in layers:
        index = nets.layout.find_layer(pair[0], pair[1])
        if index is not None:
            keepout += kdb.Region(nets.cell.begin_shapes_rec(index))
    keepout.merge()
    return keepout


def _search_landing(
    nets: MacroNets,
    variant: str,
    name: str,
    net: Any,
    net_layer: _LayerPair,
    label_xy: tuple[int, int],
    access: dict[str, Any],
    pad_override_um: float | None = None,
    minimal_ladder: bool = False,
) -> dict[str, Any]:
    """Find the nearest legal via-stack landing on ``net``; raises a
    ``GenComposeError`` listing per-category rejections when none exists.

    ``minimal_ladder`` (``routing.minimal_ladder``, issues #6058/#9526) sizes
    the pads the way the router then draws them: the one on the label's own
    metal at the port-layer deck floor and the planes between it and
    ``access.up_to`` at their intermediate floors, so a pin those pads fit
    is not refused for the baseline's sake."""
    up_to_layer = resolve_route_layer(variant, access["up_to"])
    ladder, ladder_error = _resolve_via_drop_layer(nets.deck, up_to_layer, net_layer)
    if ladder_error == _BACKBONE_OFF_METALS_REASON:
        # That reason is worded for a routing leg; this search takes its layer
        # from access.up_to alone, so no routing field recovers it (#7957).
        ladder_error = (
            f"access.up_to '{access['up_to']}' resolves to {up_to_layer}, outside "
            f"the PDK's metals stack, with no contact to this label's metal "
            f"{net_layer}. Set ports_from_labels.access.up_to (or this name's "
            "ports_from_labels.names[].access.up_to) to a metal role (issue #7957)"
        )
    if ladder_error is not None:
        raise GenComposeError(f"ports_from_labels: port '{name}': {ladder_error}")
    dbu = nets.dbu
    ladder = ladder or ()
    try:
        hop_pads_um, cuts_um = _stack_sizes(
            variant, ladder, pad_override_um, minimal_ladder, (net_layer, up_to_layer)
        )
    except LayerRuleError as exc:
        # The block fixes its label-access ladder independently of every route.
        raise GenComposeError(str(exc)) from exc
    array = access["via_array"]
    pitches_um = _array_pitches_um(variant, cuts_um, array, dbu)
    pads_um: dict[_LayerPair, float] = {} if ladder else {net_layer: 0.0}
    pad_half: dict[_LayerPair, int] = {}
    cut_half: dict[_LayerPair, int] = {}  # Round outward with a DBU tolerance.
    for via, lower, upper in ladder:
        extra = _array_extra_um(array, pitches_um[via]) if pitches_um else 0.0
        for metal in (lower, upper):
            side = hop_pads_um[metal, via] + extra
            pads_um[metal] = max(pads_um.get(metal, 0.0), side)
            half = landing_pad_half_dbu(side, cuts_um[via], dbu)
            pad_half[metal] = max(pad_half.get(metal, 0), half)
        cut_half[via] = max(1, math.ceil((cuts_um[via] + extra) / (2 * dbu) - 1e-9))
    space_dbu = {
        pair: int(round(_min_spacing_um(variant, pair) / dbu))
        for pair in {**pad_half, **cut_half}
    }

    obstacles, self_region = _stack_obstacles(nets, net, pad_half, cut_half)
    keepout = _keepout_region(nets, access["keepout_layers"])

    mfg = mfg_grid_um(pdk_family(variant), net_layer) or dbu
    mfg_dbu = max(1, int(round(mfg / dbu)))
    wanted_dbu = int(
        round((access["grid_um"] or pads_um.get(net_layer, 0.0) / 4.0) / dbu)
    )
    step = max(mfg_dbu, (wanted_dbu // mfg_dbu) * mfg_dbu)

    net_region = nets.net_shapes(net, net_layer)
    candidates, truncated = _grid_candidates(
        net_region, label_xy, step, access["max_candidates"], mfg_dbu
    )
    counts: dict[str, int] = {
        "keep_out": 0,
        "via_spacing": 0,
        "clearance": 0,
        "self_notch": 0,
        "self_space": 0,
    }
    samples: dict[str, list[str]] = {key: [] for key in counts}
    for x, y in candidates:
        rejection = _first_rejection(
            x, y, pad_half, cut_half, space_dbu, obstacles, keepout, self_region
        )
        if rejection is None:
            return {
                "x_um": x * dbu,
                "y_um": y * dbu,
                "distance_from_label_um": math.hypot(
                    x * dbu - label_xy[0] * dbu, y * dbu - label_xy[1] * dbu
                ),
                "layer": {"layer": net_layer[0], "datatype": net_layer[1]},
                "up_to": access["up_to"],
                "via_count": len(ladder) * array[0] * array[1],
                "via_array": list(array),
                "via_pitch_um": {
                    f"{via[0]}/{via[1]}": pitch for via, pitch in pitches_um.items()
                },
                "pad_sides_um": {
                    f"{pair[0]}/{pair[1]}": side for pair, side in pads_um.items()
                },
                "pad_side_um": pads_um.get(net_layer, 0.0),
                "candidates_evaluated": candidates.index((x, y)) + 1,
                "truncated": truncated,
            }
        category, detail = rejection
        counts[category] += 1
        if len(samples[category]) < _REJECTION_SAMPLES:
            samples[category].append(f"({x * dbu:g}, {y * dbu:g}) um: {detail}")
    if not candidates:
        raise GenComposeError(
            f"ports_from_labels: no candidate landing point for port '{name}' on "
            f"layer {net_layer[0]}/{net_layer[1]}: no grid point at "
            f"grid_um={step * dbu:g} falls inside the net shapes and the net has "
            "no shape to place a fallback point in -- lower access.grid_um or "
            "check the net's geometry"
        )
    summary = ", ".join(f"{k}: {v}" for k, v in counts.items())
    detail_lines = "; ".join(s for key in counts for s in samples[key])
    raise GenComposeError(
        f"ports_from_labels: no legal landing for port '{name}' on layer "
        f"{net_layer[0]}/{net_layer[1]} up to '{access['up_to']}' -- "
        f"{len(candidates)} candidate(s) rejected ({summary})"
        + (" [candidate cap reached]" if truncated else "")
        + (f". e.g. {detail_lines}" if detail_lines else "")
    )


def _far_landing_warning(
    block_id: str, name: str, landing: dict[str, Any]
) -> str | None:
    """The ``warnings[]`` entry for a landing more than one ladder footprint
    (the largest ``pad_sides_um`` entry) from its label: ``None`` at or within
    it, and with no ladder (#9528).

    The port net is extracted over the deck's ``metals``/``vias`` only, with
    no devices, so it can include a conductor ``klt extract`` keeps separate
    and the nearest legal point can stand on that other conductor, reported
    as a success. This only makes it visible; which point is chosen is
    :func:`_search_landing`'s alone. With no ladder (``up_to`` the label's own
    metal) every candidate is legal and the landing is the label's nearest
    grid point: there is no footprint to be off.
    """
    distance_um = landing["distance_from_label_um"]
    footprint_um = max(landing["pad_sides_um"].values(), default=0.0)
    if footprint_um <= 0.0 or distance_um <= footprint_um + _FOOTPRINT_TOL_UM:
        return None
    return (
        f"block '{block_id}' port '{name}': landing is {distance_um:.3g} um from "
        f"its label (more than one ladder footprint, {footprint_um:.3g} um) -- a "
        "derived landing is expected on the label's own pad, but the "
        "metals/vias-only net has no devices, so where a device (a capacitor, "
        "say) joins it the conductor it landed on may be a different net in "
        "`klt extract`; prove the landing's net with `klt extract --probe`"
    )
