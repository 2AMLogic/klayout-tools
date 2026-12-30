"""Cross-layer lateral (side-by-side) coupling capacitance for ``klt extract
--parasitics --critical-net`` (issue #11237) and the gate-sidewall pass
(issue #11529): net-to-net coupling passes of ``_compute_parasitics``
(:mod:`klayout_tools.extract_parasitics`), in their own module because
:mod:`klayout_tools.extract_parasitics_coupling` sits at the size ratchet.

The two passes there are blind to two conductors on *different* layers that
run side by side without overlapping -- a gate poly line beside a
local-interconnect line in a transistor-level cell. The vertical pass charges
overlap area only, and the same-layer pass compares nets within one metal
level. ``PARASITICS.cross_layer_sidewalls`` curates that term as one
:class:`~klayout_tools.decks.CrossLayerRC` row per role pair; where a row is
set, the facing-edge length between two distinct nets' shapes on the two
roles, within the row's lookback, becomes coupling capacitance between them.

Like the same-layer pass this one runs only for a net pair with at least one
side in the caller's ``critical_nets``, and it adds its charge without
deducting from either net's ground term. Poly geometry is the
gate-subtracted region the ground pass measures (issue #226): only field
poly faces a neighbour, never a gate edge over diffusion. Overlapping shapes
contribute nothing -- ``Region.separation_check`` reports edge pairs only
where the two regions do not overlap.

The gate-sidewall pass (issue #11529) is the same measurement from a
transistor's **gate edge**, the physical poly boundary of an extracted MOS
gate in the region the poly role subtracts, to the conductor a
``gate_sidewalls`` row names: a ``metals`` index, a ``sub_metals`` level or
the deck's ``contact`` cut layer. It runs for every net pair whatever
``critical_nets`` says. Only nets with a shape within the row's lookback of a
gate are paired (a box-tree query), so the work follows the gates' local
neighbourhoods, not the net count squared. A pair
it fed lists ``["gate", <role>]`` in ``cross_layer_pairs``, beside the
``["poly", <role>]`` entries of the critical-net-scoped rows, so the report
says which declaration charged it.

A leaf by design, like the coupling module: it imports ``klayout.db``, the
deck types, ``spice_safe_net_name`` and the lateral pass's own two geometry
helpers, never ``extract_parasitics`` or ``extract``. A **private
implementation module, not part of the public API**.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from math import ceil, hypot, sqrt
from operator import itemgetter
from typing import TYPE_CHECKING, Any

from .decks.parasitics import (
    GATE_ROLE,
    POLY_ROLE,
    cross_layer_role_sort_key,
)
from .extract_base import spice_safe_net_name
from .extract_parasitics_coupling import _lateral_facing_length_um, _net_pair_key
from .extract_progress_phases import phase

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    import klayout.db as kdb

    from .decks import ParasiticsDeck
    from .decks.parasitics import CrossLayerRC, CrossLayerRole

    RolePair = tuple[CrossLayerRole, CrossLayerRole]
    RoleRegions = Mapping[CrossLayerRole, Mapping[kdb.Net, kdb.Region]]


def _role_pair_sort_key(roles: RolePair) -> tuple[Any, Any]:
    """Order role pairs by their canonical role order, so ``"poly"`` and
    ``"gate"`` sort against metal indices instead of raising on mixed types."""
    return cross_layer_role_sort_key(roles[0]), cross_layer_role_sort_key(roles[1])


def _coefficient_table(parasitics_deck: ParasiticsDeck) -> dict[RolePair, CrossLayerRC]:
    """``{(role, role): row}`` for the deck's cross-layer and gate-sidewall
    rows, each pair in canonical order. Two rows naming the same pair cannot
    both apply; the later one wins."""
    return {
        row.roles: row
        for row in (
            *parasitics_deck.cross_layer_sidewalls,
            *parasitics_deck.gate_sidewalls,
        )
    }


def _neighbour_index(
    regions: list[kdb.Region],
) -> Callable[[kdb.Region, int], list[int]]:
    """A box-tree query over ``regions``: ``near(region, lookback_dbu)`` gives,
    ascending, the positions of those with a polygon whose bounding box comes
    within ``lookback_dbu`` of one of ``region``'s -- a superset of every
    region that can have a facing edge."""
    import klayout.db as kdb

    layout = kdb.Layout()
    shapes = layout.create_cell("near").shapes(layout.layer(1, 0))
    for position, region in enumerate(regions):
        tag = layout.properties_id([[0, position]])
        for polygon in region.each():
            shapes.insert(polygon.bbox(), tag)

    def near(region: kdb.Region, lookback_dbu: int) -> list[int]:
        found: set[int] = set()
        for polygon in region.each():
            window = polygon.bbox().enlarged(lookback_dbu)
            found.update(
                shape.property(0)
                for shape in shapes.each_touching(kdb.Shapes.SAll, window)
            )
        # The closure must hold `layout`, which owns `shapes`. Not an
        # `assert`: `python -O` would compile the reference away.
        _ = layout
        return sorted(found)

    return near


def _accumulate_role_pair(
    row: CrossLayerRC,
    regions_a: Mapping[kdb.Net, kdb.Region],
    regions_b: Mapping[kdb.Net, kdb.Region],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    critical_nets: frozenset[str] | None,
    dbu: float,
    cross_ff: dict[tuple[int, int], float],
    contributing: dict[tuple[int, int], set[RolePair]],
    *,
    gate_edges: Mapping[kdb.Net, kdb.Edges] | None = None,
) -> None:
    """Fold every qualifying net pair of one curated cross-layer role pair
    (``row`` its :class:`CrossLayerRC`) into the two accumulators
    :func:`compute_cross_layer_coupling` owns. ``critical_nets`` ``None``
    (a gate-sidewall row) admits every pair; an empty selection none."""
    roles = row.roles
    # Files using only the original poly/indexed-metal roles retain their
    # minimum one-DBU search and report geometrical pairs at zero coefficient.
    legacy_grid = all(role == POLY_ROLE or isinstance(role, int) for role in roles)
    grid_limit = max(1, round(row.lookback_um / dbu))
    if not legacy_grid and (row.cap_ff_um == 0 or row.lookback_um == 0):
        return
    lookback = float(Decimal(str(row.lookback_um)) / Decimal(str(dbu)))
    radius = grid_limit if legacy_grid else ceil(lookback)
    # Two ``sub_metals`` names sort by spelling, which says nothing physical,
    # so neither side may be the one the length is measured on.
    named_pair = all(
        isinstance(r, str) and r not in (POLY_ROLE, GATE_ROLE) for r in roles
    )
    nets_b = list(regions_b.items())
    near = _neighbour_index([region for _net, region in nets_b])
    for net_a, region_a in regions_a.items():
        a_is_critical = critical_nets is None or (
            spice_safe_net_name(net_names[net_a]) in critical_nets
        )
        source = region_a if gate_edges is None else gate_edges.get(net_a)
        if source is None:
            continue
        halo_bbox = region_a.bbox().enlarged(radius)
        for position in near(region_a, radius):
            net_b, region_b = nets_b[position]
            b_is_critical = critical_nets is None or (
                spice_safe_net_name(net_names[net_b]) in critical_nets
            )
            if net_a is net_b or not (a_is_critical or b_is_critical):
                continue
            if legacy_grid:
                facing_length_um = _lateral_facing_length_um(
                    net_a, region_a, net_b, region_b, halo_bbox, grid_limit, dbu
                )
            else:
                facing_length_um = _facing_length_um(source, region_b, lookback, dbu)
                if named_pair:
                    reverse = _facing_length_um(region_b, region_a, lookback, dbu)
                    facing_length_um = (facing_length_um + reverse) / 2
            if facing_length_um is None:
                continue
            charge = facing_length_um * row.cap_ff_um
            if not legacy_grid and charge == 0.0:
                continue
            key = _net_pair_key(net_ids[net_a], net_ids[net_b])
            cross_ff[key] = cross_ff.get(key, 0.0) + charge
            contributing.setdefault(key, set()).add(roles)


def _edge_coordinates(edge: kdb.Edge, point: kdb.Point) -> tuple[float, float]:
    """Distance along the directed edge and signed distance to its line, in DBU."""
    dx, dy = edge.dx(), edge.dy()
    x, y = point.x - edge.x1, point.y - edge.y1
    length = hypot(dx, dy)
    return (dx * x + dy * y) / length, (dx * y - dy * x) / length


def _facing_interval(
    source: kdb.Edge, target: kdb.Edge, radius: float
) -> tuple[float, float] | None:
    """The interval along source within the open radius on target's outer side.

    In target coordinates the Euclidean neighbourhood is a rectangle with
    round ends. Keep sub-DBU interval endpoints until lengths have been summed.
    """
    import klayout.db as kdb

    start = _edge_coordinates(target, source.p1)
    stop = _edge_coordinates(target, source.p2)
    if min(start[1], stop[1]) >= radius:
        return None
    line = kdb.DEdge(*start, *stop)
    length = hypot(target.dx(), target.dy())
    # Clip to the exterior half-plane as well as the finite source edge.
    window = line.clipped(kdb.DBox(-radius, 0, length + radius, radius))
    if window is None:
        return None
    origin = line.p1
    bounds: list[float] = []
    middle = line.clipped(kdb.DBox(0, 0, length, radius))
    if middle is not None:
        bounds.extend((origin.distance(middle.p1), origin.distance(middle.p2)))
    for endpoint in (target.p1, target.p2):
        along, height = _edge_coordinates(source, endpoint)
        if abs(height) < radius:
            half = sqrt((radius - abs(height)) * (radius + abs(height)))
            bounds.extend((along - half, along + half))
    if not bounds:
        return None
    lo = max(origin.distance(window.p1), min(bounds))
    hi = min(origin.distance(window.p2), max(bounds))
    return (lo, hi) if hi > lo else None


def _facing_length_um(
    source: kdb.Edges | kdb.Region,
    target: kdb.Region,
    lookback_dbu: float,
    dbu: float,
) -> float:
    """Union the qualifying spans on each physical edge facing this target."""
    import klayout.db as kdb

    spans: dict[kdb.Edge, list[tuple[float, float]]] = defaultdict(list)
    # An integer check finds candidates. Request the original edges because
    # the endpoints of a partial oblique marker are rounded to the DBU grid.
    search_radius = ceil(lookback_dbu) + 1
    if isinstance(source, kdb.Edges):
        candidates = source.separation_check(target.edges(), search_radius, True)
    else:
        candidates = source.separation_check(target, search_radius, True)
    for pair in candidates.each():
        span = _facing_interval(pair.first, pair.second, lookback_dbu)
        if span is not None:
            spans[pair.first].append(span)
    length = 0.0
    for intervals in spans.values():
        end = 0.0
        for lo, hi in sorted(intervals):
            length += max(0.0, hi - max(lo, end))
            end = max(end, hi)
    return length * dbu


def compute_cross_layer_coupling(
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    poly_regions: Mapping[kdb.Net, kdb.Region],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    critical_nets: frozenset[str] | None,
    role_regions: Mapping[str, Mapping[kdb.Net, kdb.Region]] | None = None,
    *,
    gate_edges: Mapping[kdb.Net, kdb.Edges] | None = None,
    reference_regions: RoleRegions | None = None,
) -> tuple[
    dict[tuple[int, int], float], dict[tuple[int, int], list[list[CrossLayerRole]]]
]:
    """The cross-layer lateral coupling pass (issue #11237) and the
    gate-sidewall pass (issue #11529): for each
    ``parasitics_deck.cross_layer_sidewalls`` row whose two roles the ground
    pass measured, and each pair of *distinct* nets with geometry on those
    two roles where at least one side is in ``critical_nets``,
    ``net_a``'s region and ``net_b``'s region are checked with
    ``Region.separation_check`` at the row's lookback distance, exactly as
    the same-layer pass does within one level. The summed facing-edge length
    becomes ``facing_length_um * row.cap_ff_um`` between the two nets -- not
    deducted from either net's ground term, the same known simplification as
    the same-layer pass. Same-net pairs are skipped (ordinary connectivity,
    not coupling); two distinct nets sharing one label are a genuine pair
    (issue #9516); neither net critical, a separation at or beyond the
    lookback, and any overlap between the shapes all contribute nothing.

    ``metal_regions[i]`` is a measured net's raw region on metal level ``i``
    and ``poly_regions`` its gate-subtracted poly region; ``role_regions``
    adds the other roles a gate row may name, by role token (``"gate"``,
    ``"contact"``, a ``sub_metals`` name). A role with no measured geometry
    makes its rows inert. ``net_ids``/``net_names`` are the ground pass's
    per-net cluster id and identity name. Gate rows ignore
    ``critical_nets`` and also see ``reference_regions``; only the physical
    poly boundary carried in ``gate_edges`` contributes facing length.

    Returns ``(cross_ff, cross_pairs)``: each unordered net pair's
    capacitance (keyed by ``net_id``, like the other passes) and the sorted
    list of ``[role, role]`` pairs that contributed to it. Both are empty
    when no coefficient row contributes."""
    cross_ff: dict[tuple[int, int], float] = {}
    if not critical_nets and not parasitics_deck.gate_sidewalls:
        return cross_ff, {}
    if not (parasitics_deck.cross_layer_sidewalls or parasitics_deck.gate_sidewalls):
        return cross_ff, {}
    # Every measured non-metal role by its token (``sub_metals`` names, the
    # gate and contact-cut regions), under the metal levels and poly.
    all_regions: dict[CrossLayerRole, Mapping[kdb.Net, kdb.Region]] = {
        **dict(enumerate(metal_regions)),
        POLY_ROLE: poly_regions,
    }
    for token, regions in (role_regions or {}).items():
        all_regions[token] = regions
    contributing: dict[tuple[int, int], set[RolePair]] = {}
    for roles, row in _coefficient_table(parasitics_deck).items():
        regions_a = all_regions.get(roles[0])
        regions_b = all_regions.get(roles[1])
        is_gate = roles[0] == GATE_ROLE
        if is_gate and reference_regions and roles[1] in reference_regions:
            regions_b = {**(regions_b or {}), **reference_regions[roles[1]]}
        if not regions_a or not regions_b:
            continue
        _accumulate_role_pair(
            row,
            regions_a,
            regions_b,
            net_ids,
            net_names,
            # A gate row admits every pair (``None``); the others keep the
            # critical-net restriction, an empty selection admitting none.
            None if is_gate else (critical_nets or frozenset()),
            dbu,
            cross_ff,
            contributing,
            gate_edges=(gate_edges or {}) if is_gate else None,
        )
    cross_pairs = {
        key: [list(roles) for roles in sorted(pairs, key=_role_pair_sort_key)]
        for key, pairs in contributing.items()
    }
    return cross_ff, cross_pairs


def _merge_cross_layer_pairs(
    coupled_pairs: list[dict[str, Any]],
    cross_ff: Mapping[tuple[int, int], float],
    cross_pairs: Mapping[tuple[int, int], list[list[CrossLayerRole]]],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
) -> list[dict[str, Any]]:
    """``coupled_pairs`` with the cross-layer pass folded in: a new list,
    still one entry per net pair, so ``_inject_parasitics``'s "one
    two-terminal ``C`` card per pair" invariant holds for a pair that
    couples across layers *and* vertically or on one layer -- the entry's
    ``capacitance_ff`` becomes the sum. The additive ``cross_layer_pairs``
    key is written only on the pairs this pass contributed to, so every
    other entry is unchanged. Sorted by ``(net_a, net_b, net_a_id,
    net_b_id)``, the order :func:`merge_coupled_pairs` uses."""
    if not cross_ff:
        return coupled_pairs
    names_by_id = {net_ids[net]: name for net, name in net_names.items()}
    merged = [dict(pair) for pair in coupled_pairs]
    by_ids = {frozenset((pair["net_a_id"], pair["net_b_id"])): pair for pair in merged}
    for key, cross in cross_ff.items():
        id_a, id_b = key
        name_a, name_b = names_by_id[id_a], names_by_id[id_b]
        if name_a > name_b:
            id_a, id_b, name_a, name_b = id_b, id_a, name_b, name_a
        pair = by_ids.get(frozenset(key))
        if pair is None:
            pair = {
                "net_a": name_a,
                "net_b": name_b,
                "net_a_id": id_a,
                "net_b_id": id_b,
                "capacitance_ff": 0.0,
                "levels": [],
                "lateral_levels": [],
            }
            merged.append(pair)
        pair["capacitance_ff"] = round(pair["capacitance_ff"] + cross, 6)
        pair["cross_layer_pairs"] = cross_pairs[key]
    merged.sort(key=itemgetter("net_a", "net_b", "net_a_id", "net_b_id"))
    return merged


def add_cross_layer_coupling(
    coupled_pairs: list[dict[str, Any]],
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    poly_regions: Mapping[kdb.Net, kdb.Region],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    critical_nets: frozenset[str] | None,
    role_regions: Mapping[str, Mapping[kdb.Net, kdb.Region]] | None = None,
    *,
    gate_edges: Mapping[kdb.Net, kdb.Edges] | None = None,
    reference_regions: RoleRegions | None = None,
) -> list[dict[str, Any]]:
    """:func:`compute_cross_layer_coupling` over the ground pass's per-net
    geometry, folded into the ``coupled_pairs`` list
    :func:`~klayout_tools.extract_parasitics_coupling.compute_coupling`
    returned -- the call ``_compute_parasitics`` makes after it."""
    phase("cross_layer_coupling")
    cross_ff, cross_pairs = compute_cross_layer_coupling(
        metal_regions,
        poly_regions,
        net_ids,
        net_names,
        parasitics_deck,
        dbu,
        critical_nets,
        role_regions,
        gate_edges=gate_edges,
        reference_regions=reference_regions,
    )
    return _merge_cross_layer_pairs(
        coupled_pairs, cross_ff, cross_pairs, net_ids, net_names
    )
