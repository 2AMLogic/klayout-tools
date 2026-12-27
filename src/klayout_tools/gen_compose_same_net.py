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
* :class:`SameNetLegLedger` -- one net's accepted metal, and the
  ``RouteConflict`` a candidate earns against it: ``verdict`` for a gap,
  ``neck_verdict`` for a neck, the *width* decision of
  :mod:`.gen_compose_neck` (#11063).

A gap is judged between the legs of one ``connectivity[]`` entry. A neck is a
property of the merged conductor, so it is judged against all of it at once:
the legs of this entry, those of earlier entries sharing its ``net`` label,
and the drawn metal of the net's blocks. Any of them can make a neck, and any
of them can fill the corner that would otherwise be one.

Lives in its own module for the same reason ``gen_compose_pad_notch`` does:
``gen_compose.py`` sits at its per-file size-ratchet ceiling and only calls
in. Depends on ``klayout.db``, :class:`RouteConflict` and
:mod:`.gen_compose_neck` -- no other ``gen_compose`` names.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from .gen_compose_neck import introduced_neck, neck_conflict, neck_meets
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
        *,
        net_label: str | None = None,
        routed: Sequence[tuple[Any, ...]] = (),
        block_geometry: Any = None,
        block_ids: Iterable[str] = (),
    ) -> None:
        """``spacing_for(layer)`` is ``compose()``'s deck lookup -- ``(um,
        rule_id)`` for the layer's own same-layer ``"space"`` rule, or
        ``None`` when the layer has none (a layer without a rule keeps the
        overlap-only checks, as it does across nets, #6961). ``dbu`` is the
        output grid the regions are drawn on. ``width_for(layer)`` is the
        same lookup for the layer's ``"width"`` rule (#11063); ``None`` (the
        default) keeps the spacing-only ledger every earlier caller built.

        The rest is the conductor beyond this ledger's own legs, read by
        ``neck_verdict`` alone. ``routed`` is ``compose()``'s live
        ``accepted_route_regions`` (``(net, pins, layer, region)``), whose
        ``net_label`` rows are earlier entries of this same net.
        ``block_geometry(block_id, layer, dbu)`` reads a block's drawn metal
        and ``block_ids`` names the blocks the net's pins sit on."""
        self._spacing_for = spacing_for
        self._width_for = width_for
        self._dbu = dbu
        self._net_label = net_label
        self._routed = routed
        self._block_geometry = block_geometry
        self._block_ids = tuple(block_ids)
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

    def _wires(self, layer: tuple[int, int]) -> Any:
        """This net's routed metal on ``layer``: this entry's accepted legs and
        those of earlier entries sharing its label."""
        import klayout.db as kdb

        wires = kdb.Region()
        if layer in self._accepted:
            wires += self._accepted[layer]
        for net, _pins, other_layer, other_region in self._routed:
            if net == self._net_label and other_layer == layer:
                wires += other_region
        return wires

    def _block_metal(
        self, layer: tuple[int, int], block_ids: Iterable[str]
    ) -> dict[str, Any]:
        """``{block_id: Region}`` for each of ``block_ids`` drawing on ``layer``."""
        if self._block_geometry is None:
            return {}
        read = {
            block_id: self._block_geometry(block_id, layer, self._dbu)
            for block_id in sorted(block_ids)
        }
        return {
            block_id: geometry["region"]
            for block_id, geometry in read.items()
            if geometry is not None
        }

    def _neck_verdict(
        self,
        layer: tuple[int, int] | None,
        region: Any,
        points_um: list[tuple[float, float]],
        route_layer: tuple[int, int] | None,
        block_ids: Iterable[str],
    ) -> RouteConflict | None:
        if self._width_for is None or layer is None or region.is_empty():
            return None
        width = self._width_for(layer)
        if width is None:
            return None
        width_um, rule_id = width
        width_dbu = round(width_um / self._dbu)
        if width_dbu <= 0:
            return None

        wires = self._wires(layer)
        # Off the route layer the leg draws only via-ladder pads: with no wire
        # of this net there, they meet nothing but the pin they land on.
        if wires.is_empty() and layer != route_layer:
            return None
        blocks = self._block_metal(layer, block_ids)
        conductor = wires.dup()
        for drawn in blocks.values():
            conductor += drawn
        pair = introduced_neck(conductor, region, width_dbu)
        if pair is None:
            return None
        meets = neck_meets(pair, wires, blocks)
        return neck_conflict(pair, layer, rule_id, meets, points_um, self._dbu)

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
        *,
        route_layer: tuple[int, int] | None = None,
        block_ids: Iterable[str] | None = None,
    ) -> RouteConflict | None:
        """The same kind of check for *width* (#11063): the ``RouteConflict``
        for a sub-rule neck the candidate adds to this net's whole conductor,
        or ``None``. A method of its own, beside ``verdict`` rather than
        inside it, so the spacing ledger's contract is unchanged for every
        caller that reads it. ``points_um`` is the candidate's own polyline,
        read only to name the junction a neck sits at. Block metal is checked
        on ``route_layer``, and elsewhere only beside a wire of this net;
        ``block_ids`` widens it past the net's own blocks, for a climb."""
        checked = self._block_ids if block_ids is None else tuple(block_ids)
        for layer, region in layer_regions.items():
            conflict = self._neck_verdict(
                layer, region, points_um, route_layer, checked
            )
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
