"""Same-net leg spacing -- and merged width -- for ``klt gen-compose``
routing (issues #9156, #11063).

``compose()``'s route-vs-route check -- the ``leg_conflict`` hook
:func:`~.gen_compose_routing.route_bundle` calls for every candidate leg --
compares the candidate against every *other* net's already-accepted metal and
never against the current net's own earlier legs: two legs of one net are one
conductor, so their overlap is the intended merge, not a short. A *near
miss* between them is still a rule-deck finding -- a layer's ``"space"`` rule
is net-agnostic, and reads a notch carved into one conductor exactly as it
reads a gap between two nets -- and nothing checked that.

#9156's reproduction: the group body-tie binding (#5546) lets one net's pins
include two adjacent groups' ``TAP_PAD0`` pads. The leg between them is a
backbone jogged below the row, finished at each pad with a stub-widen box
(#496) at the pad's own width that ends at the jog's centreline. A later leg
of the same net -- a long feed from a pin far down the row -- takes the
under-row detour lane one route width below that jog, and the first leg's
stub overhang then hangs over the lane's top edge: on gf180mcu a 0.42um stub
over a 0.23um backbone leaves a 0.095 x 0.115um notch, which ``metal1.space.1``
(0.23um) reports on the composed stream while every leg reports
``routed: true``.

#11063 is the same failure one rule family over: a leg that starts where a
same-net wire *ends* -- a block's own rail, or an earlier leg of the same
request -- and leaves perpendicular to it. Both ends are flat, so the merged
metal lacks the outer corner square and its two reentrant corners sit
``width * sqrt(2) / 2`` apart: 0.120um on sky130 met1 at 0.17um, under
``met1.width.1``'s 0.14um. That is a *width* finding, which no ``"space"``
check reads, so the spacing ledger above passed it.

* :func:`leg_part_regions` / :func:`_drawn_leg_parts` -- which regions one
  accepted leg draws on each layer, so the ledger and the route-vs-route
  registration can never compare different metal;
* :func:`introduced_gap_um` -- the decision: the narrowest sub-rule gap a
  candidate *adds* next to metal already accepted, ``None`` when it adds none;
* :func:`introduced_neck` / :func:`neck_conflict` -- the same decision and
  its rejection for *width*: the narrowest sub-rule neck the candidate's
  merge with same-net metal adds, and the ``RouteConflict`` naming the rule
  and the junction (#11063);
* :func:`own_block_neck_conflict` -- that rejection against a placed block's
  own drawn metal, for :mod:`.gen_compose_own_block_approach` to call once
  per checked block;
* :class:`SameNetLegLedger` -- one net's accepted metal, and the
  ``RouteConflict`` a candidate earns against it: ``verdict`` for a gap,
  ``neck_verdict`` for a neck.

Lives in its own module for the same reason ``gen_compose_pad_notch`` does:
``gen_compose.py`` sits at its per-file size-ratchet ceiling and only calls
in. Depends on ``klayout.db`` and :class:`RouteConflict` -- no other
``gen_compose`` names.
"""

from __future__ import annotations

from typing import Any

from .gen_compose_plane_change import RouteConflict, _segments_field


def _routed_leg_record(
    pins: list[dict[str, Any]],
    i: int,
    j: int,
    result: dict[str, Any],
    width_um: float,
    *,
    explicit: bool = False,
) -> dict[str, Any]:
    """The shared ``legs[]`` record shape for an accepted ``route_bundle()`` leg."""
    return {
        "pins": [pins[i], pins[j]],
        "pin_indices": (i, j),
        **({"explicit": True} if explicit else {}),
        "routed": True,
        "route_length_um": result["route_length_um"],
        "reason": None,
        "points_um": result["points_um"],
        "via_drops": result.get("via_drops", []),
        "stub_widen": result.get("stub_widen", []),
        "route_layer": result.get("route_layer"),
        "width_um": result.get("width_um", width_um),
        "channel_track": result.get("channel_track", 0),
        **(_segments_field(result) if explicit else {}),
    }


def _drawn_leg_parts(legs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drawing payloads of a net's routed legs, one per plane drawn (#2930).

    A leg that changes plane at a plane-bearing waypoint carries one payload
    per plane in ``segments``; each is drawn, recorded for the route-vs-route
    comparison and labelled exactly as an ordinary leg is.
    """
    return [
        part for leg in legs if leg["routed"] for part in (leg.get("segments") or [leg])
    ]


def leg_part_regions(
    leg: dict[str, Any],
    regions_for: Any,
    fallback_layer: tuple[int, int] | None,
    fallback_width_um: float,
) -> dict[tuple[int, int] | None, Any]:
    """Every layer's drawn region of one accepted leg part (:func:`_drawn_leg_parts`).

    ``regions_for`` is ``compose()``'s own ``_leg_regions(points_um, width_um,
    via_drops, stub_widen, layer)``: the leg's full footprint on its own
    layer plus each further layer its via ladder lands a pad on. Calling the
    one builder for every consumer is what keeps the metal the same-net
    ledger compares identical to the metal ``accepted_route_regions`` later
    holds for the other nets. ``fallback_layer`` / ``fallback_width_um`` are
    the net's own plane and width, for a part carrying neither the per-leg
    ``route_layer`` (#1168) nor ``width_um`` (#1620).
    """
    return regions_for(
        leg["points_um"],
        leg.get("width_um", fallback_width_um),
        leg["via_drops"],
        leg["stub_widen"],
        leg.get("route_layer") or fallback_layer,
    )


def _edge_key(edge: Any) -> tuple[tuple[int, int], tuple[int, int]]:
    a, b = (edge.p1.x, edge.p1.y), (edge.p2.x, edge.p2.y)
    return (a, b) if a <= b else (b, a)


def _sub_rule_edge_pairs(region: Any, spacing_dbu: int) -> dict[frozenset, int]:
    """Every gap of ``region`` narrower than ``spacing_dbu``, keyed by its pair
    of facing edges and valued with the gap in dbu.

    ``space_check`` is the primitive ``klt drc`` runs for a ``"space"`` rule,
    with the same default options, so it reports both halves of such a rule:
    a notch inside one polygon and the gap between two islands. The key
    normalises each edge to sorted endpoints and the pair to an unordered
    set, so it does not depend on polygon orientation or on which edge
    KLayout reports first -- the same key ``gen_compose_pad_notch``'s own
    notch decision uses.
    """
    return {
        frozenset((_edge_key(pair.first), _edge_key(pair.second))): pair.distance()
        for pair in region.merged().space_check(spacing_dbu)
    }


def introduced_gap_um(
    accepted: Any, candidate: Any, spacing_dbu: int, dbu: float
) -> float | None:
    """Width (um) of the narrowest sub-rule gap that drawing ``candidate``
    next to the same net's already-accepted metal ``accepted`` *adds*, or
    ``None`` when it adds none.

    Only whole accepted polygons within ``spacing_dbu`` of the candidate can
    take part in a new gap, so only those are merged with it and handed to
    ``space_check``; and only edge pairs present after that merge and absent
    from either metal alone count. Both halves matter for attribution -- a
    gap the candidate carried by itself is ``leg_pad_notch_conflict``'s to
    name, and one the accepted metal carried was reported when *it* was the
    candidate -- but neither widens the verdict: the candidate reaching this
    function already passed those checks, so in practice every surviving
    pair spans the two metals. Clipping the accepted metal to a window
    instead of selecting whole polygons would be cheaper and wrong, for the
    reason ``gen_compose_pad_notch`` records: a polygon cut at the window
    edge can turn one notch into two or none.
    """
    touched = accepted.interacting(candidate.sized(spacing_dbu))
    before = _sub_rule_edge_pairs(touched, spacing_dbu)
    before.update(_sub_rule_edge_pairs(candidate, spacing_dbu))
    after = _sub_rule_edge_pairs((touched + candidate).merged(), spacing_dbu)
    widths = [width for key, width in after.items() if key not in before]
    return min(widths) * dbu if widths else None


def _neck_edge_pairs(region: Any, width_dbu: int) -> dict[frozenset, Any]:
    """Every neck of ``region`` narrower than ``width_dbu``, keyed like
    :func:`_sub_rule_edge_pairs` and valued with the edge pair itself.

    ``width_check`` is the primitive ``klt drc`` runs for a ``"width"`` rule,
    on the region merged first, exactly as here.
    """
    return {
        frozenset((_edge_key(pair.first), _edge_key(pair.second))): pair
        for pair in region.merged().width_check(width_dbu)
    }


def introduced_neck(accepted: Any, candidate: Any, width_dbu: int) -> Any | None:
    """The narrowest sub-``width_dbu`` neck that drawing ``candidate`` merged
    with the same net's already-accepted metal ``accepted`` *adds* -- a
    ``kdb.EdgePair``, or ``None`` when it adds none (#11063).

    A ``"width"`` rule reads one merged conductor, so only metal that merges
    can grow a neck: the same whole-polygon selection and before/after
    attribution :func:`introduced_gap_um` makes decide it, with
    ``width_check`` in place of ``space_check``. #11063's shape is a wire
    ending flat where a perpendicular same-net leg begins; merged, the two
    reentrant corners face each other across the missing corner square. A
    straight continuation, a T, a corner drawn as one leg, and either wire
    run half a width past the other all merge without one.
    """
    touched = accepted.interacting(candidate)
    if touched.is_empty():
        return None
    before = _neck_edge_pairs(touched, width_dbu)
    before.update(_neck_edge_pairs(candidate, width_dbu))
    after = _neck_edge_pairs((touched + candidate).merged(), width_dbu)
    added = [pair for key, pair in after.items() if key not in before]
    return min(added, key=lambda pair: pair.distance()) if added else None


def _neck_site_um(
    pair: Any, points_um: list[tuple[float, float]], dbu: float
) -> tuple[float, float]:
    """Where to name a neck: the leg's own point inside it when there is one
    -- the junction the caller chose, exactly as ``points_um`` reports it --
    else the neck's own centre."""
    box = pair.bbox()
    grown = box.enlarged(2, 2)
    centre = box.center()
    inside = [
        (x_um, y_um)
        for x_um, y_um in points_um
        if grown.contains(int(round(x_um / dbu)), int(round(y_um / dbu)))
    ]
    if inside:
        return min(
            inside,
            key=lambda point: (
                (point[0] - centre.x * dbu) ** 2 + (point[1] - centre.y * dbu) ** 2
            ),
        )
    return (centre.x * dbu, centre.y * dbu)


def neck_conflict(
    pair: Any,
    layer: tuple[int, int] | None,
    rule_id: str,
    meets: str,
    points_um: list[tuple[float, float]],
    dbu: float,
) -> RouteConflict:
    """The rejection a neck ``pair`` earns: the measured width, the rule and
    the junction, in the wording both #11063 callers share."""
    x_um, y_um = _neck_site_um(pair, points_um, dbu)
    return RouteConflict(
        f"leaves a {pair.distance() * dbu:.4g}um-wide neck at "
        f"({x_um:.4g}, {y_um:.4g}) where it meets {meets} on layer {layer} "
        f"-- narrower than the resolved deck's own '{rule_id}' minimum width "
        "rule (the metal is one conductor, so no short, but a real `klt drc` "
        "finding on the composed layout, issue #11063). The two wires meet "
        "end-to-end with no corner between them: run one of them half a route "
        "width past the point where the other begins (legs[].waypoints_um, or "
        "the block's own wire), or route this net on another plane "
        "(connectivity[].layer_role)",
        climbable=True,
    )


def own_block_neck_conflict(
    candidate: Any,
    geometry: dict[str, Any] | None,
    layer: tuple[int, int] | None,
    width: tuple[float, str] | None,
    block_id: str,
    points_um: list[tuple[float, float]],
) -> RouteConflict | None:
    """``neck_conflict`` for a candidate merged with a placed block's own
    drawn metal on ``layer`` (#11063): the block's rail a leg starts on is
    the same-net metal the route-vs-route and same-net checks never see.

    ``candidate`` is the leg's whole drawn footprint on ``layer`` (the region
    ``_leg_conflict`` already built) and ``geometry`` is
    ``_own_block_layer_geometry``'s read of the block on that layer, on the
    same grid; ``width`` is the deck's ``(um, rule_id)`` ``"width"`` lookup,
    ``None`` for a layer without one (no check, as for spacing).
    """
    if geometry is None or width is None or layer is None:
        return None
    width_um, rule_id = width
    width_dbu = round(width_um / geometry["dbu"])
    if width_dbu <= 0:
        return None
    pair = introduced_neck(geometry["region"], candidate, width_dbu)
    if pair is None:
        return None
    return neck_conflict(
        pair,
        layer,
        rule_id,
        f"block '{block_id}''s own drawn geometry",
        points_um,
        geometry["dbu"],
    )


class SameNetLegLedger:
    """One net's accepted legs, for the same-net spacing and width checks
    (#9156, #11063).

    ``verdict`` is the last check ``compose()``'s ``_leg_conflict`` runs,
    after every other check has accepted a candidate: it compares the
    candidate's per-layer regions against the metal this ledger holds for the
    net's already-accepted legs and returns the ``RouteConflict`` or ``None``,
    without mutating the ledger. Keeping ``verdict`` pure is required because
    ``_leg_conflict`` also probes multi-segment plane-change attempts and
    plane-climb candidates that a later segment or landing-pad check can still
    reject. Accepted legs are committed separately via :meth:`record_leg`
    (wired to ``route_bundle(..., on_leg_accepted=...)`` through
    :meth:`leg_recorder`), using :func:`_drawn_leg_parts` and
    :func:`leg_part_regions` so the ledger holds the exact metal
    ``accepted_route_regions`` later records.
    """

    def __init__(
        self,
        spacing_for: Any,
        dbu: float,
        width_for: Any = None,
    ) -> None:
        """``spacing_for(layer)`` is ``compose()``'s deck lookup -- ``(um,
        rule_id)`` for the layer's own same-layer ``"space"`` rule, or
        ``None`` when the layer has none (a layer without a rule keeps the
        overlap-only checks, as it does across nets, #6961). ``dbu`` is the
        output grid the regions are drawn on. ``width_for(layer)`` is the
        same lookup for the layer's ``"width"`` rule (#11063); ``None`` (the
        default) keeps the spacing-only ledger every earlier caller built."""
        self._spacing_for = spacing_for
        self._width_for = width_for
        self._dbu = dbu
        self._accepted: dict[tuple[int, int] | None, Any] = {}

    def _layer_verdict(
        self, layer: tuple[int, int] | None, region: Any
    ) -> RouteConflict | None:
        spacing = self._spacing_for(layer)
        if spacing is None or region.is_empty():
            return None
        spacing_um, rule_id = spacing
        spacing_dbu = round(spacing_um / self._dbu)
        if spacing_dbu <= 0:
            return None
        accepted = self._accepted.get(layer)
        if accepted is None:
            return None
        # The cheap proximity test first: the exact one is a merge plus a
        # check, and only a pair already within the rule can add a gap.
        if (region.sized(spacing_dbu) & accepted).is_empty():
            return None
        gap_um = introduced_gap_um(accepted, region, spacing_dbu, self._dbu)
        if gap_um is None:
            return None
        return RouteConflict(
            f"leaves a {gap_um:.4g}um gap against an earlier leg of this "
            f"same net on layer {layer} -- closer than the resolved deck's "
            f"own '{rule_id}' minimum same-layer spacing rule (the legs are "
            "one conductor, so no short, but a real `klt drc` finding on "
            "the composed layout, issue #9156). Keep this leg clear of that "
            "metal (legs[].waypoints_um) or route this net on another "
            "plane (connectivity[].layer_role)",
            climbable=True,
        )

    def _neck_verdict(
        self,
        layer: tuple[int, int] | None,
        region: Any,
        points_um: list[tuple[float, float]],
    ) -> RouteConflict | None:
        if self._width_for is None or region is None or region.is_empty():
            return None
        width = self._width_for(layer)
        if width is None:
            return None
        width_um, rule_id = width
        width_dbu = round(width_um / self._dbu)
        if width_dbu <= 0:
            return None
        accepted = self._accepted.get(layer)
        if accepted is None:
            return None
        pair = introduced_neck(accepted, region, width_dbu)
        if pair is None:
            return None
        return neck_conflict(
            pair,
            layer,
            rule_id,
            "an earlier leg of this same net",
            points_um,
            self._dbu,
        )

    def verdict(
        self, layer_regions: dict[tuple[int, int] | None, Any]
    ) -> RouteConflict | None:
        """Pure same-net spacing check on an otherwise-accepted candidate: its
        ``RouteConflict``, or ``None`` if it introduces no sub-rule gap."""
        for layer, region in layer_regions.items():
            conflict = self._layer_verdict(layer, region)
            if conflict is not None:
                return conflict
        return None

    def neck_verdict(
        self,
        layer_regions: dict[tuple[int, int] | None, Any],
        points_um: list[tuple[float, float]],
    ) -> RouteConflict | None:
        """The same check for *width* (#11063): the ``RouteConflict`` for a
        sub-rule neck the candidate's merge with this net's earlier legs adds,
        or ``None``. A method of its own, beside ``verdict`` rather than
        inside it, so the spacing ledger's contract is unchanged for every
        caller that reads it. ``points_um`` is the candidate's own polyline,
        read only to name the junction a neck sits at."""
        for layer, region in layer_regions.items():
            conflict = self._neck_verdict(layer, region, points_um)
            if conflict is not None:
                return conflict
        return None

    def record(self, layer_regions: dict[tuple[int, int] | None, Any]) -> None:
        """Commit an accepted leg part's per-layer regions into the ledger."""
        for layer, region in layer_regions.items():
            if region.is_empty():
                continue
            accepted = self._accepted.get(layer)
            self._accepted[layer] = (
                region.dup() if accepted is None else (accepted + region).merged()
            )

    def record_leg(
        self,
        leg: dict[str, Any],
        regions_for: Any,
        fallback_layer: tuple[int, int] | None,
        fallback_width_um: float,
    ) -> None:
        """Commit every drawn part of an accepted ``route_bundle()`` leg."""
        for part in _drawn_leg_parts([leg]):
            self.record(
                leg_part_regions(part, regions_for, fallback_layer, fallback_width_um)
            )

    def leg_recorder(
        self,
        regions_for: Any,
        fallback_layer: tuple[int, int] | None,
        fallback_width_um: float,
    ) -> Any:
        """Return an ``on_leg_accepted`` callback bound to ``compose()``'s
        region builder and net fallback plane/width."""
        return lambda leg: self.record_leg(
            leg, regions_for, fallback_layer, fallback_width_um
        )
