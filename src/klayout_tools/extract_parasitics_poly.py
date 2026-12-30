"""Poly coupling capacitance for ``klt extract --parasitics`` on a deck with a
``poly_capacitance`` model (issue #12312, SG13G2's GatPoly): the same-layer
sidewall pass between two nets' field poly and the plate-overlap pass between
poly and each metal level, wrapped around the metal passes of
:mod:`klayout_tools.extract_parasitics_coupling`. The poly-to-substrate term
is not here -- the ground pass measures it like any other conductor role.

A deck without ``poly_capacitance`` gets the metal passes' result unchanged.
:func:`describe_conductor_capacitance_gaps` is the report's list of conductors
with no capacitance model at all.

The pairs these passes feed carry an additive ``poly_pairs`` list:
``["poly", "poly"]`` for the sidewall, ``["poly", <metal index>]`` for an
overlap.

A **private implementation module, not part of the public API**: it imports
its sibling coupling modules and never ``extract_parasitics`` or ``extract``.
"""

from __future__ import annotations

from decimal import Decimal
from math import ceil
from typing import TYPE_CHECKING, Any, NamedTuple

from .decks.parasitics import POLY_ROLE
from .extract_base import spice_safe_net_name
from .extract_parasitics_coupling import _net_pair_key, compute_coupling
from .extract_parasitics_cross import (
    _facing_length_um,
    _merge_cross_layer_pairs,
    _role_pair_sort_key,
)
from .extract_parasitics_neighbours import neighbour_index
from .extract_parasitics_unmodelled_overlap import _NetShapeIndex
from .extract_progress_phases import phase

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck
    from .decks.parasitics import CrossLayerRole
    from .decks.parasitics_poly import PolyCapacitance


class PolySource(NamedTuple):
    """The ground pass's poly geometry."""

    l2n: kdb.LayoutToNetlist
    #: The ground pass's registered layers; a FinFET run registers no poly.
    layer_index: Mapping[str, int]
    #: Each measured net's poly less its recognised MOS gates.
    field_regions: Mapping[kdb.Net, kdb.Region]
    #: Whole-layout drawn regions by role (``"poly"``, ``"metal<i>"``).
    drawn: Mapping[str, kdb.Region]


class _PolyPairs:
    """The poly capacitance accumulated per net pair, with the role pairs
    that contributed to it."""

    def __init__(self, net_ids: Mapping[kdb.Net, int]) -> None:
        self._net_ids = net_ids
        self.ff: dict[tuple[int, int], float] = {}
        self._roles: dict[
            tuple[int, int], set[tuple[CrossLayerRole, CrossLayerRole]]
        ] = {}

    def charge(
        self,
        net_a: kdb.Net,
        net_b: kdb.Net,
        capacitance_ff: float,
        roles: tuple[CrossLayerRole, CrossLayerRole],
    ) -> None:
        """Add one positive contribution; a zero one makes no capacitor."""
        if capacitance_ff <= 0.0:
            return
        key = _net_pair_key(self._net_ids[net_a], self._net_ids[net_b])
        self.ff[key] = self.ff.get(key, 0.0) + capacitance_ff
        self._roles.setdefault(key, set()).add(roles)

    def role_lists(self) -> dict[tuple[int, int], list[list[CrossLayerRole]]]:
        """Each pair's ``poly_pairs`` value, poly before the metal levels."""
        return {
            key: [list(pair) for pair in sorted(roles, key=_role_pair_sort_key)]
            for key, roles in self._roles.items()
        }


def _accumulate_sidewall(
    model: PolyCapacitance,
    field_regions: Mapping[kdb.Net, kdb.Region],
    net_names: Mapping[kdb.Net, str],
    critical_nets: frozenset[str] | None,
    dbu: float,
    pairs: _PolyPairs,
) -> None:
    """Fold in the field-poly sidewall coupling of every pair of distinct nets
    with at least one side in ``critical_nets``: facing-edge length strictly
    closer than the model's lookback, times its coefficient.

    The length is the cross-layer pass's (the union of qualifying spans on
    each edge), averaged over the two nets' edges, so it depends on neither
    net order nor polygon insertion order."""
    if not (critical_nets and model.sidewall_ff_um and model.sidewall_lookback_um):
        return
    lookback = float(Decimal(str(model.sidewall_lookback_um)) / Decimal(str(dbu)))
    radius = ceil(lookback)
    items = list(field_regions.items())
    near = neighbour_index([region for _net, region in items])
    critical = [
        spice_safe_net_name(net_names[net]) in critical_nets for net, _ in items
    ]
    for a, (net_a, region_a) in enumerate(items):
        if not critical[a]:
            continue
        for b in near(region_a, radius):
            # A pair of two critical nets is visited from the lower one only.
            if b == a or (critical[b] and b < a):
                continue
            net_b, region_b = items[b]
            length_um = (
                _facing_length_um(region_a, region_b, lookback, dbu)
                + _facing_length_um(region_b, region_a, lookback, dbu)
            ) / 2
            charge = length_um * model.sidewall_ff_um
            pairs.charge(net_a, net_b, charge, (POLY_ROLE, POLY_ROLE))


def _overlaps(
    zone: kdb.Region, poly: _NetShapeIndex, metal: _NetShapeIndex
) -> Iterator[tuple[kdb.Net, kdb.Net, kdb.Region]]:
    """``(poly net, metal net, shared region)`` inside each piece of ``zone``,
    distinct nets only (a net's own overlap is connectivity)."""
    for piece in zone.merged().each():
        poly_inside = poly.regions_inside(piece)
        if not poly_inside:
            continue
        metal_inside = metal.regions_inside(piece)
        for i_poly, poly_region in poly_inside.items():
            for i_metal, metal_region in metal_inside.items():
                net_poly, net_metal = poly.nets[i_poly], metal.nets[i_metal]
                if net_poly is net_metal:
                    continue
                shared = poly_region & metal_region
                if not shared.is_empty():
                    yield net_poly, net_metal, shared


def _poly_nets(
    source: PolySource,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_names: Mapping[kdb.Net, str],
) -> dict[kdb.Net, kdb.Region]:
    """Each net's whole poly conductor, gates included: the compact model
    covers a gate's coupling to its channel, not to the metal above it.

    Only a net with field poly or measured metal: the ground pass reports no
    other, so a capacitor to one would have no node to land on."""
    poly_layer = source.layer_index.get("poly")
    if poly_layer is None:
        return {}
    reported = set(source.field_regions).union(*metal_regions)
    regions = {
        net: source.l2n.polygons_of_net(net, poly_layer)
        for net in net_names
        if net in reported
    }
    return {net: region for net, region in regions.items() if not region.is_empty()}


def _exposed_zones(
    drawn: Mapping[str, kdb.Region], num_levels: int
) -> Iterator[tuple[int, kdb.Region]]:
    """``(level, zone)`` per metal level: the drawn poly under that level's
    drawn metal with no lower metal drawn between them, whichever net owns it.

    Stops at the first level with no drawn region, since geometry unknown
    there could shield every level above it."""
    if "poly" not in drawn:
        return
    exposed = drawn["poly"]
    for level in range(num_levels):
        metal = drawn.get(f"metal{level}")
        if metal is None:
            return
        yield level, exposed & metal
        exposed = exposed - metal


def _accumulate_overlap(
    model: PolyCapacitance,
    source: PolySource,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_ids: Mapping[kdb.Net, int],
    net_names: Mapping[kdb.Net, str],
    dbu: float,
    pairs: _PolyPairs,
    deductions: dict[tuple[kdb.Net, int], kdb.Region],
) -> None:
    """Fold in the plate coupling between each measured net's poly and every
    other net's metal, level by level, over :func:`_exposed_zones`.

    Each overlap is also recorded in ``deductions``, to come off the *metal*
    net's ground area term. The poly's ground term stays: it lies between that
    metal and the substrate."""
    import klayout.db as kdb

    poly_nets = _poly_nets(source, metal_regions, net_names)
    if not poly_nets:
        return
    poly_index = _NetShapeIndex(poly_nets, net_ids, net_names)
    coefficients = dict(enumerate(model.metal_overlaps_ff_um2))
    for level, zone in _exposed_zones(source.drawn, len(metal_regions)):
        coefficient = coefficients.get(level)
        if coefficient is None or not metal_regions[level] or zone.is_empty():
            continue
        metal_index = _NetShapeIndex(metal_regions[level], net_ids, net_names)
        areas: dict[tuple[kdb.Net, kdb.Net], int] = {}
        for net_poly, net_metal, shared in _overlaps(zone, poly_index, metal_index):
            deductions.setdefault((net_metal, level), kdb.Region()).insert(shared)
            key = (net_poly, net_metal)
            areas[key] = areas.get(key, 0) + shared.area()
        for (net_poly, net_metal), area in areas.items():
            charge = area * dbu * dbu * coefficient
            pairs.charge(net_poly, net_metal, charge, (POLY_ROLE, level))


def describe_conductor_capacitance_gaps(
    deck: ExtractionDeck, parasitics_deck: ParasiticsDeck
) -> list[dict[str, Any]]:
    """``parasitics.conductors_without_capacitance_coefficient[]``:
    ``{"role", "layer", "datatype"}`` for each conductor the extraction deck
    declares (poly, then ``sub_metals``, then ``metal<i>``) that has no
    capacitance model. An explicit zero coefficient is a model. A deck-level
    statement, so it does not depend on the layout or on any critical-net
    selection, and no warning mirrors it (as none does the cross-layer
    list)."""
    poly_model = parasitics_deck.poly or parasitics_deck.poly_capacitance
    declared = [("poly", deck.poly, poly_model)]
    sub_models = dict(enumerate(parasitics_deck.sub_metals))
    declared += [
        (level.name, level.layer, sub_models.get(i))
        for i, level in enumerate(deck.sub_metals)
    ]
    models = dict(enumerate(parasitics_deck.metals))
    declared += [
        (f"metal{i}", layer, models.get(i)) for i, layer in enumerate(deck.metals)
    ]
    return [
        {"role": role, "layer": layer[0], "datatype": layer[1]}
        for role, layer, model in declared
        if model is None
    ]


def compute_coupling_with_poly(
    circuit: kdb.Circuit,
    parasitics_deck: ParasiticsDeck,
    dbu: float,
    metal_regions: list[dict[kdb.Net, kdb.Region]],
    net_names: Mapping[kdb.Net, str],
    *,
    net_ids: Mapping[kdb.Net, int],
    poly: PolySource,
    critical_nets: frozenset[str] | None = None,
    capacitor_top_regions: dict[str, kdb.Region] | None = None,
    deck: ExtractionDeck | None = None,
) -> tuple[dict[tuple[kdb.Net, int], float], list[dict[str, Any]]]:
    """:func:`~klayout_tools.extract_parasitics_coupling.compute_coupling`,
    with the deck's poly sidewall and poly-to-metal overlap capacitance added
    to its pairs (still one entry per net pair) and the poly-shielded metal
    area added to its ground deductions, unioned with the metal passes' own so
    no square micrometre is deducted twice."""
    model = parasitics_deck.poly_capacitance
    pairs = _PolyPairs(net_ids)
    deductions: dict[tuple[kdb.Net, int], kdb.Region] = {}
    if model is not None:
        phase("poly_coupling")
        _accumulate_sidewall(
            model, poly.field_regions, net_names, critical_nets, dbu, pairs
        )
        _accumulate_overlap(
            model, poly, metal_regions, net_ids, net_names, dbu, pairs, deductions
        )
    deduction_um2, coupled_pairs = compute_coupling(
        circuit,
        parasitics_deck,
        dbu,
        metal_regions,
        net_names,
        net_ids=net_ids,
        critical_nets=critical_nets,
        capacitor_top_regions=capacitor_top_regions,
        deck=deck,
        extra_deductions=deductions,
    )
    return deduction_um2, _merge_cross_layer_pairs(
        coupled_pairs,
        pairs.ff,
        pairs.role_lists(),
        net_ids,
        net_names,
        key="poly_pairs",
    )
