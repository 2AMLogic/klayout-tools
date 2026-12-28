"""Pad-vs-pitch conflict messaging for ``klt gen-compose`` (issues #5803/#6058).

The check side of the landing-pad work splits in two: sizes and boxes live
in :mod:`.gen_compose_landing_pads` (the memoized ``side_for_pair``
resolver, the #1520 pad-box loop, the #1913 intermediate-pad regions);
this module holds the *message* cluster that turns a route-vs-route
conflict whose geometry is a landing pad into the named pad-vs-pitch
rejection -- the pad's drawn side (deck floors, and the #6058
minimal-ladder intermediate floor, included), the terminal pitch, the
deck's spacing rule, and the escape hatch that matches the pad's own
sizing policy:

* ``_pad_is_intermediate`` -- whether a drop's own ``terminal_landing_layers``
  marking classifies one of its landings as a minimal-ladder intermediate
  (issue #6058);
* ``_pad_is_port_terminal`` -- whether a landing is the terminal pad on the
  endpoint's own port layer, the other landing the mode sizes (issue #9526);
* ``_pad_conflict_escape_note`` -- the named fix, per the pad's policy;
* ``_conductive_contact_message`` -- the #7024/#7221 shared-edge or
  shared-corner short between a candidate and an accepted net;
* ``_leg_conflict_message`` -- the #1057 overlap, #7024/#7221 contact and
  #1386 spacing verdicts, upgraded to consult the pad rejection first;
* ``_landing_pad_conflict_reason`` -- the rejection itself;
* ``_terminal_pitch_um`` -- centre-to-centre pitch of a pad vs a region;
* ``_pad_other_block_contact_reason`` -- the #7325 pad-vs-other-block
  electrical-contact rejection.

``gen_compose_landing_pads`` re-imports ``_pad_is_intermediate`` (its
resolver needs it) and re-exports the still-referenced message entry points
(``_leg_conflict_message``, ``_landing_pad_conflict_reason``,
``_pad_other_block_contact_reason``), so pre-existing
``from klayout_tools.gen_compose_landing_pads import <name>`` paths keep
resolving unchanged.

The resolver and conflict checks share the landing-pad and via-cut geometry.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .gen_compose_pad_ports import EndpointBlocks, contacted_port
from .gen_compose_plane_change import RouteConflict


def leg_pad_notch_conflict(
    region: Any,
    layer: tuple[int, int] | None,
    spacing: tuple[float, str] | None,
    dbu: float,
) -> RouteConflict | None:
    """Check the primary layer's drawn pad and backbone on the output grid."""
    if spacing is None:
        return None
    required_um, rule = spacing
    spacing_dbu = round(required_um / dbu)
    if spacing_dbu <= 0:
        return None
    gaps = region.merged().notch_check(spacing_dbu)
    if gaps.is_empty():
        return None
    closest_um = min(pair.distance() for pair in gaps) * dbu
    return RouteConflict(
        f"this leg's landing pad and backbone form a {closest_um:.4g}um notch "
        f"on layer {layer}. '{rule}' requires at least {required_um:.4g}um "
        "of spacing. Move the turn farther from the landing pad."
    )


def _pad_is_intermediate(
    drop: dict[str, Any] | None, pad_layer: tuple[int, int]
) -> bool:
    """Whether ``drop`` draws ``pad_layer`` as a minimal-ladder intermediate.

    ``True`` only when the drop carries the ``terminal_landing_layers``
    marking (issue #6058: :func:`.gen_compose_routing._resolve_via_drops`
    records which of a hop's two ``landing_layers`` are this endpoint's own
    terminal planes) and ``pad_layer`` is not one of them. A drop without
    the marking (a caller-built drop, the ``klt route`` path, or any
    pre-#6058 entry) is never intermediate -- it keeps today's sizing.
    """
    terminal_layers = (drop or {}).get("terminal_landing_layers")
    return terminal_layers is not None and pad_layer not in terminal_layers


def _pad_is_port_terminal(
    drop: dict[str, Any] | None, pad_layer: tuple[int, int]
) -> bool:
    """Whether ``drop`` draws ``pad_layer`` as the terminal pad on its own
    endpoint's port layer (issue #9526).

    ``True`` only when the drop carries the ``port_layer`` marking
    (:func:`.gen_compose_landing_pads._marked_via_drop_entry` records which
    of an endpoint's two terminal planes is the port's own layer) and
    ``pad_layer`` is it. A drop without the marking (a caller-built drop,
    or a well tap's diffusion tie) never matches -- that pad keeps today's
    terminal sizing. Mutually exclusive with
    :func:`_pad_is_intermediate` for any drop the router built: the port
    layer is one of the ladder's terminal planes.
    """
    port_layer = (drop or {}).get("port_layer")
    return port_layer is not None and port_layer == pad_layer


def _conductive_contact_message(
    cand_region: Any, other_region: Any, other_net: str
) -> str | None:
    """The short verdict for a shared edge or corner (#7024, #7221), or ``None``.

    A shared edge -- or a single shared corner point -- conducts even when
    the polygon intersection has no area. ``kdb.Region.interacting`` is
    "shares at least one point": the rule ``kdb.LayoutToNetlist`` connects
    on, so `klt extract` would read the two nets as one node. A positive
    gap never interacts, and neither does a pair whose *bounding boxes*
    merely meet. The caller has already ruled out a positive-area overlap.
    """
    if cand_region.interacting(other_region).is_empty():
        return None
    if (cand_region.edges() & other_region.edges()).is_empty():
        return f"shares a conductive corner with already-routed net '{other_net}'"
    return f"shares a conductive edge with already-routed net '{other_net}'"


def _leg_conflict_message(*args: Any, **kwargs: Any) -> str | None:
    """Return the diagnostic for callers that only consume the wording."""
    conflict = _leg_route_conflict(*args, **kwargs)
    return conflict.reason if conflict is not None else None


def _leg_route_conflict(
    variant: str,
    via_drops: list[dict[str, Any]],
    cand_layer: tuple[int, int] | None,
    other_net: str,
    cand_region: Any,
    other_region: Any,
    dbu: float,
    side_for_pair: Any,
    spacing_lookup: Any,
    check_spacing: bool,
) -> RouteConflict | None:
    """The overlap-or-spacing verdict for one (candidate, accepted) pair.

    Relocated verbatim from ``compose()``'s ``_leg_conflict`` loop body
    (issue #5803, beside the pad-vs-pitch rejection it now folds in): the
    #1057 overlap test; the electrical-contact test (#7024, #7221) -- a
    shared edge or corner, on the primary entry and the #1913
    intermediate/far pad entries alike, whatever the deck's space rules
    say; then the #1386 spacing test wherever the caller enables
    ``check_spacing``. The overlap and spacing tests consult
    :func:`_landing_pad_conflict_reason` first so a conflict at a landing
    pad names pad-vs-pitch instead of a generic backbone crossing. Returns
    ``None`` when no test fires -- the caller keeps looping.

    The #1386 spacing test grows the candidate by the deck's own same-layer
    ``"space"`` threshold (``kdb.Region.sized`` -- the standard "distance < d"
    Minkowski-sum test, symmetric regardless of which side grows) and
    intersects that with the other region. A layer with no known ``"space"``
    rule keeps the overlap and contact tests only (#6961).

    The overlap and spacing messages (and their thresholds) are
    byte-identical to the pre-#5803 wording. What they say changes only
    for a pad-involving conflict and -- #7221 -- for a touching pair on
    the primary entry, which now reports the contact rather than the
    spacing miss it used to be caught as.
    """
    if not (cand_region & other_region).is_empty():
        pad_reason = _landing_pad_conflict_reason(
            variant,
            via_drops,
            cand_layer,
            other_net,
            other_region,
            dbu,
            side_for_pair,
            spacing_lookup,
        )
        return RouteConflict(
            pad_reason or f"crosses already-routed net '{other_net}'", other_net
        )
    # The contact test runs on both entries and ahead of the spacing branch:
    # an electrical contact is a short whether or not the deck has a space
    # rule for the layer.
    contact = _conductive_contact_message(cand_region, other_region, other_net)
    if contact is not None:
        return RouteConflict(contact, other_net)
    if not check_spacing:
        return None
    cand_spacing = spacing_lookup(cand_layer)
    if cand_spacing is None:
        return None
    cand_spacing_um, cand_rule_id = cand_spacing
    cand_spacing_dbu = int(round(cand_spacing_um / dbu))
    if cand_spacing_dbu <= 0:
        return None
    if (cand_region.sized(cand_spacing_dbu) & other_region).is_empty():
        return None

    from .gen_compose_landing_pads import _pad_spacing_allows_climb

    reason = _landing_pad_conflict_reason(
        variant,
        via_drops,
        cand_layer,
        other_net,
        other_region,
        dbu,
        side_for_pair,
        spacing_lookup,
        spacing_um=cand_spacing_um,
    ) or (
        f"comes within {cand_spacing_um:.4g}um of "
        f"already-routed net '{other_net}' -- closer "
        "than the resolved deck's own "
        f"'{cand_rule_id}' minimum same-layer spacing "
        "rule (no literal overlap, but still a real "
        "`klt drc` violation on the composed layout)"
    )
    climbable = _pad_spacing_allows_climb(
        via_drops, cand_layer, side_for_pair, dbu, other_region, cand_spacing_dbu
    )
    return RouteConflict(reason, other_net, climbable)


def _landing_pad_conflict_reason(
    variant: str,
    via_drops: list[dict[str, Any]],
    pad_layer: tuple[int, int] | None,
    other_net: str,
    other_region: Any,
    dbu: float,
    side_for_pair: Any,
    spacing_lookup: Any,
    spacing_um: float | None = None,
) -> str | None:
    """The named pad-vs-pitch rejection (issue #5803), or ``None``.

    A landing pad on any routing layer can overlap an already-accepted
    net. The primary layer's candidate region also includes the backbone,
    so check each drawn pad before attributing the conflict to it.

    ``spacing_um`` selects the mode: ``None`` (overlap) requires the pad
    itself to literally intersect ``other_region``; a spacing threshold
    requires the pad grown by that threshold to -- the same test the
    caller just fired on its whole-footprint region, restricted to the
    pad so a backbone-only conflict keeps the generic (accurate) message.

    Returns ``None`` (caller falls back to the generic message unchanged)
    when no via_drops entry contributes a pad on ``pad_layer``, or the
    conflict does not involve one -- i.e. when it is genuinely
    backbone-only.

    The message names the three things the caller needs to reconcile the
    conflict: the pad footprint (the side of the writer's own box for this
    ``(landing, via)`` pair on the output grid), the terminal pitch
    (centre-to-centre, see :func:`_terminal_pitch_um`; 0 for an outright
    overlap), and the resolved deck's own spacing rule when the layer
    carries one -- plus the ``routing.landing_pad_size_um`` override as the
    escape hatch where the deck's floors allow a smaller pad.

    The pad is the writer's own :func:`.gen_compose_via_cuts.drawn_landing_box`
    built from the resolver's ``drawn_side`` and via side -- the box the #1520
    own-block check tests -- and the reported side is read back off that box
    (issue #8819). A second size calculation here re-applied the
    ``_VIA_LANDING_SIZE_UM`` default over a smaller override, so a legal pad
    was blamed for a backbone-only conflict and the escape hatch named the
    override already in use. The cut-array growth is in the box once.
    """
    import klayout.db as kdb

    from .gen_compose_via_cuts import drawn_landing_box

    if pad_layer is None:
        return None  # unknown candidate layer -- no pair-keyed pad to name
    spacing_dbu = 0
    if spacing_um is not None:
        spacing_dbu = round(spacing_um / dbu)
        if spacing_dbu <= 0:
            return None

    for drop in via_drops:
        if pad_layer not in (drop.get("landing_layers") or ()):
            continue
        box = drawn_landing_box(
            drop,
            side_for_pair.drawn_side(pad_layer, drop["via_layer"], drop),
            side_for_pair.via_side_um(drop["via_layer"]),
            dbu,
        )
        if not (kdb.Region(box.enlarged(spacing_dbu)) & other_region).is_empty():
            break
    else:
        return None  # no pad on this layer accounts for the conflict

    side_um = box.width() * dbu
    px, py = float(drop["x_um"]), float(drop["y_um"])
    pitch_um = _terminal_pitch_um(kdb.Region(box), other_region, px, py, side_um, dbu)
    spacing = spacing_lookup(pad_layer)
    spacing_note = ""
    if spacing is not None:
        spacing_um_rule, rule_id = spacing
        spacing_note = (
            f"; '{rule_id}' additionally requires >= {spacing_um_rule:.4g}um "
            "same-layer edge-to-edge clearance to a neighbouring shape"
        )
    need_um = side_um + (spacing[0] if spacing is not None else 0.0)
    if pitch_um <= 1e-9:
        conflict = (
            f"overlaps already-routed net '{other_net}' on that plane (pitch 0um)"
        )
    else:
        conflict = (
            f"sits {pitch_um:.4g}um (terminal pitch, centre-to-centre) "
            f"from already-routed net '{other_net}' on that plane"
        )
    # Issue #6058: the escape hatch named here must match the pad's own
    # sizing policy (already-minimal, mode-off intermediate, or terminal).
    escape = _pad_conflict_escape_note(side_for_pair, drop, pad_layer)
    return (
        f"via-drop landing pad ({side_um:.4g}um square at ({px:.4g}, {py:.4g}) "
        f"on layer {pad_layer}) {conflict} -- a {side_um:.4g}um landing-pad "
        f"footprint needs >= {need_um:.4g}um of terminal pitch to clear a "
        f"neighbouring terminal{spacing_note} -- a generator whose terminal "
        f"pitch is below the landing-pad footprint cannot be landed on "
        f"independently: {escape}"
    )


def _pad_conflict_escape_note(side_for_pair: Any, drop: dict[str, Any], pad_layer):
    """The named fix for a pad-vs-pitch rejection, per the pad's own policy.

    Issue #6058: the escape hatch named here must match the pad's own
    sizing policy. A minimal-ladder intermediate pad is already at its
    per-pair floor, and ``routing.landing_pad_size_um`` is rejected
    together with the mode -- so for that pad the only fixes left are a
    wider pitch or another plane. A mode-off intermediate pad, conversely,
    can gain clearance just by enabling the mode.

    Issue #9526: the mode sizes the terminal pad on the endpoint's own port
    layer too, so under the mode that pad is likewise already at its floor.
    With the mode off it keeps the generic note below, unchanged.
    """
    minimal_mode = getattr(side_for_pair, "minimal_ladder", False)
    if minimal_mode and _pad_is_port_terminal(drop, pad_layer):
        return (
            "this pad on the port's own layer is already at its "
            "routing.minimal_ladder (issue #9526) deck floor -- widen the "
            "pitch, or land one of the two nets on another plane"
        )
    if minimal_mode and _pad_is_intermediate(drop, pad_layer):
        return (
            "this pad is already at its routing.minimal_ladder (issue #6058) "
            "per-pair enclosure floor -- widen the pitch, or land one of "
            "the two nets on another plane"
        )
    if not minimal_mode and _pad_is_intermediate(drop, pad_layer):
        return (
            "request routing.minimal_ladder (issue #6058) to size this "
            "intermediate ladder pad at its own per-pair enclosure floor, "
            "or routing.landing_pad_size_um (issue #5803) where the deck's "
            "floors allow a smaller pad, or land one of the two nets on "
            "another plane"
        )
    return (
        "request routing.landing_pad_size_um (issue #5803) "
        "where the deck's floors allow a smaller pad, or land one of "
        "the two nets on another plane"
    )


def _terminal_pitch_um(
    pad_region: Any, other_region: Any, px: float, py: float, side_um: float, dbu: float
) -> float:
    """Centre-to-centre terminal pitch of a pad vs ``other_region``, in um.

    0 on an outright overlap; otherwise the pad centre's distance to the
    nearest point of ``other_region`` plus half the pad side -- exact for a
    like-sized square neighbour, and commensurable with the ``side +
    spacing`` requirement. ``Edge.distance(point)`` is the *signed* distance
    to the edge's infinite line, so some edge of any region the point sits
    outside always scores <= 0 and a ``min`` over ``max(0, ...)`` would
    report 0 here -- use the true point-to-segment distance instead.
    """
    import klayout.db as kdb

    if not (pad_region & other_region).is_empty():
        return 0.0
    centre = kdb.Point(int(round(px / dbu)), int(round(py / dbu)))
    nearest = min(
        (edge.euclidian_distance(centre) for edge in other_region.edges()), default=0
    )
    return (int(nearest) + int(round(side_um / 2.0 / dbu))) * dbu


def _pad_other_block_contact_reason(
    pad_boxes: list[Any],
    net_label: str,
    block_ids: list[str],
    endpoints: EndpointBlocks,
    geometry_for: Callable[[str, tuple[int, int], float | None], dict[str, Any] | None],
    drawing_dbu: float,
) -> str | None:
    """The pad-vs-other-block electrical-contact rejection (issue #7325).

    Called from ``compose()``'s ``_leg_conflict`` after the #1520 own-block
    notch loop: every pad a candidate leg draws
    (:func:`.gen_compose_landing_pads._landing_and_widen_pad_boxes` -- a
    via-drop's landings on *every* plane of its ladder, intermediate and
    terminal alike, plus stub-widen boxes) is tested against every placed
    block hosting **no** pin of the net being routed, on the pad's own
    layer. A pad touching such a block's own drawn geometry merges with it
    electrically, so both nets can compose ``routed: true`` while `klt
    extract` reads one node -- the silent short #7325 records, invisible
    to `klt drc` (two touching shapes on one layer are one polygon, never
    a spacing violation) and to the route-vs-route half of the check
    (block geometry never enters ``accepted_route_regions``).

    The predicate is ``kdb.Region.interacting`` -- shares at least one
    point: overlap, shared edge *or* shared corner -- the same rule
    extraction resolves layer connectivity with, so a corner-only touch is
    rejected exactly like the edge share of #7325's reproducer (#7024
    applied the same predicate to already-routed *route* geometry).
    Contact-only by design: a mere near miss against another block's metal
    stays a plain `klt drc` finding on the composed GDS, the same honest
    backstop the #1913 intermediate entries leave in place.

    On an endpoint block, a pad is allowed to join its own terminal. Reject
    contact with a different component when another logical net has a declared
    port on that same-layer polygon. At a label-derived landing the block's
    extracted connectivity also identifies foreign components, including
    unlabelled metal (#8716). Bystanders retain the whole-block contact check.
    The separate #1520 self-notch check still checks spacing on the same wire.

    Returns the rejection wording naming the pad, the block and the net --
    carrying a ``_CLIMBABLE_REASON_MARKERS`` fragment so the #6920 plane
    climb can lift the leg to a plane that clears the block -- or ``None``
    when every pad keeps clear of every other block.
    """
    import klayout.db as kdb

    for pad_layer, _own_block_id, box, drop in pad_boxes:
        scale = drawing_dbu if drop is not None else None
        for other_block in block_ids:
            endpoint = endpoints.ports.get(other_block)
            fetch = endpoints.label_metal.get(other_block)
            if endpoint is not None and pad_layer not in endpoint and fetch is None:
                continue
            geometry = geometry_for(
                other_block, pad_layer, drawing_dbu if fetch else scale
            )
            if geometry is None:
                continue
            dbu = geometry["dbu"]
            pad_region = kdb.Region(
                kdb.Box(
                    int(round(box[0] / dbu)),
                    int(round(box[1] / dbu)),
                    int(round(box[2] / dbu)),
                    int(round(box[3] / dbu)),
                )
            )
            if endpoint is not None:
                hit = geometry["region"].interacting(pad_region)
                port = contacted_port(hit, dbu, endpoint.get(pad_layer, []))
                if port is None and fetch is not None:
                    reason = fetch(pad_layer, dbu, pad_region, drop)
                    if reason is not None:
                        return reason
                if port is None:
                    continue
                return (
                    f"pad on layer {pad_layer} of net '{net_label}' "
                    f"touches foreign port '{other_block}.{port}' on its endpoint "
                    "block. Move the pad or route on a different plane."
                )
            if pad_region.interacting(geometry["region"]).is_empty():
                continue
            return (
                f"draws a pad ({box[0]:.4g}, {box[1]:.4g}) - "
                f"({box[2]:.4g}, {box[3]:.4g}) on layer {pad_layer} that "
                f"touches block '{other_block}'s own drawn geometry on "
                "that layer -- a pad touches a block hosting no pin of "
                f"its net, so `klt extract` reads net '{net_label}' and "
                "that block's metal as one node: a silent short the "
                "'routed' verdict would otherwise hide (issue #7325). "
                "Separate the blocks (placement.origins_um), reach this "
                "net's pin from a clear side (waypoints_um), or route "
                "this net on another plane (connectivity[].layer_role, "
                "or routing.cross_block_layer_role)"
            )
    return None
