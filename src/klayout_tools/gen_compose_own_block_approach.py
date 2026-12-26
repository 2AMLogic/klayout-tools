"""A leg's approach into a block's own drawn metal on its route layer.

``compose()``'s ``_leg_conflict`` runs :func:`own_block_approach_conflict`
once per checked block, after every route-vs-route and pad-sized check has
accepted the candidate. Two questions, both read against the block's own
drawn geometry on the route layer and the resolved deck's own rules -- never
a private threshold:

* **spacing** (issue #1904): does the leg's whole drawn footprint come
  within the layer's ``"space"`` rule of the block's metal *without touching
  it*? :func:`~.gen_compose_routing._leg_block_spacing_violation_um` decides;
* **width** (issue #11063): does the metal the leg *merges* with leave the
  merged conductor narrower than the layer's ``"width"`` rule at the
  junction? :func:`~.gen_compose_same_net.own_block_neck_conflict` decides.

Everything in ``_leg_conflict`` before this point is either a route-vs-route
comparison or a *pad*-sized one: nothing else holds the leg's own backbone to
the resolved deck's rules against the blocks its own pins sit on. The only
own-block model :func:`~.gen_compose_routing.route_two_pin` has for that is
check 5's bbox crossing measured against ``_port_edge_margin_um`` -- a flat
per-block *margin* allowance ("this is how deep inside my own block my port
sits"), not a rule lookup -- so an approach that threads a gap in the block's
own drawn geometry narrower than the deck's minimum spacing, or one that
merges with that geometry into a neck, was modelled as legal and composed
``routed: true`` with no warning. #1904's reproduction is the first:
``diff_pair``'s ``Q1_1_G`` gate pad sits sandwiched between two interleaved
rows' own S/D metal columns, so an external leg dropping onto it runs down a
generator-drawn channel with ~0.01um of clearance on each side against
gf180mcu's own 0.23um ``metal1.space.1``. #11063's is the second: a leg that
rises off the flat end of a same-net rail.

The per-block body -- #1904's loop body and its rejection wording -- moved
here verbatim when #11063 added the second question: ``gen_compose.py`` sits
at its per-file size-ratchet ceiling, so ``compose()`` only calls in. This is
the same generalisation #1386 made for the route-vs-route half of that
function (overlap-only -> spacing-rule aware), applied to the
route-vs-own-block case, and it reuses the same deck lookups.

Scope, chosen by the caller: ordinary legs check their endpoint blocks; an
automatic climb checks every block on the candidate plane. Deliberately *not*
restricted to ``blocks[].cell`` blocks the way #1527's own-block escape check
is. That scoping exists because an *overlap* with a ``generator_report``
block's unreported-but-legitimate geometry (``mos_array``'s dummy matching
columns) is not a real short, and the spacing half excludes every overlapped
shape for exactly that reason -- what is left is a near miss, which is a real
`klt drc` finding against dummy metal the same as against any other drawn
shape, since a rule-deck ``"space"`` check is net-agnostic. The width half
reads only metal the leg merges with, so it does not re-litigate that overlap
decision either: a merge that leaves a sub-rule neck is a finding whoever
drew the metal.
"""

from __future__ import annotations

from typing import Any

from .gen_compose_plane_change import RouteConflict
from .gen_compose_routing import _leg_block_spacing_violation_um
from .gen_compose_same_net import own_block_neck_conflict


def own_block_approach_conflict(
    block_id: str,
    geometry: dict[str, Any] | None,
    *,
    layer: tuple[int, int],
    leg: tuple[Any, float, list[dict[str, Any]], list[dict[str, Any]]],
    footprint: Any,
    spacing: tuple[float, str],
    width_rule: tuple[float, str] | None,
) -> RouteConflict | None:
    """The ``RouteConflict`` one candidate earns against ``block_id``'s own
    drawn metal on ``layer`` -- #1904's near miss, else #11063's neck -- or
    ``None``.

    ``geometry`` is ``_own_block_layer_geometry``'s read of the block on
    ``layer`` in the composed frame (``None``: the block draws nothing there,
    so no conflict). ``leg`` is the candidate's own ``(points_um, width_um,
    via_drops, stub_widen)`` and ``footprint`` its ``_leg_regions`` entry for
    ``layer`` -- the region the writer draws -- so neither half can disagree
    with the composed output about what the leg draws. ``spacing`` and
    ``width_rule`` are the deck lookups' ``(um, rule_id)``; a ``None``
    ``width_rule`` (a layer with no ``"width"`` rule) leaves the spacing half
    alone, as for spacing itself.
    """
    if geometry is None:
        return None
    points_um, width_um, via_drops, stub_widen = leg
    violation_um = _leg_block_spacing_violation_um(
        points_um, width_um, via_drops, stub_widen, layer, geometry, spacing[0]
    )
    if violation_um is not None:
        return RouteConflict(
            f"this leg's drawn {width_um:.4g}um metal "
            f"comes within {violation_um:.4g}um of block "
            f"'{block_id}''s own drawn geometry on layer "
            f"{layer} -- closer than the resolved deck's own "
            f"'{spacing[1]}' minimum same-layer spacing rule "
            "(no overlap, so no short, but a real `klt drc` "
            "violation on the composed layout, issue #1904). "
            "The approach threads a gap in that block's own "
            "drawn metal too narrow for this route: reach the "
            "net at a port that is not recessed between the "
            "block's own drawn geometry, route this net on "
            "another plane (connectivity[].layer_role, or "
            "routing.cross_block_layer_role), or supply "
            "waypoints_um that approach from a clear side"
        )
    # The shape the check above skips on purpose -- the footprint
    # *overlapping* the block's metal -- can still be a rule-deck finding, of
    # the one family no spacing check reads: a leg leaving the flat end of the
    # block's wire merges with it into a conductor narrower than the deck's
    # own `"width"` rule at the junction.
    return own_block_neck_conflict(
        footprint, geometry, layer, width_rule, block_id, points_um
    )
