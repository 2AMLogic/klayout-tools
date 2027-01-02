"""Isolation-island partition shared by ``klt extract`` and ``klt erc``.

Neutral home so both engines number and classify deep-well isolation islands
with the same code (design note ``docs/design/erc-substrate-continuity.md``
section 5). Pure functions over ``klayout.db`` regions; no deck or extraction
dependency.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

import klayout.db as kdb


def is_ring_closed(island: kdb.Region, ring_region: kdb.Region) -> bool:
    """Whether ``ring_region`` (an n-well) closes ``island``'s whole outline.

    A deep-n-well only isolates the p-well above it when an n-well ring
    joins it all the way round. The island's outer outline (holes ignored)
    must be covered by ``ring_region`` on its outside band (a ring abutting
    or enclosing the island) or on its inside band (a ring drawn overlapping
    the island edge); each band is one database unit wide.
    """
    hull = kdb.Region()
    for polygon in island.each():
        hull.insert(kdb.Polygon(list(polygon.each_point_hull())))
    hull = hull.merged()
    if hull.is_empty():
        return False
    outside_band = hull.sized(1) - hull
    inside_band = hull - hull.sized(-1)
    return (outside_band - ring_region).is_empty() or (
        inside_band - ring_region
    ).is_empty()


def _bbox_key(region: kdb.Region) -> tuple[int, int, int, int]:
    box = region.bbox()
    return (box.left, box.bottom, box.right, box.top)


class _SplitPiece(kdb.Region):
    """One body of an island that disjoint wells split: a well, or the rest.

    Geometry belongs to a piece by where it lies (positive area), never by
    what it connects to. Keep that distinction per region since one layout
    can also have whole tubs.
    """


class _SplitWell(_SplitPiece):
    """A well of a split island."""


class _StraddlingGates(_SplitPiece):
    """NMOS channels lying in two or more wells of split islands."""


def sorted_islands(
    isolation_region: kdb.Region,
    ring_region: kdb.Region | None = None,
    well_region: kdb.Region | None = None,
) -> list[kdb.Region]:
    """Connected components of ``isolation_region``, sorted by bounding box.

    The order is stable across runs (raw ``Region`` iteration order is not a
    documented guarantee), so ``vsubs_iso<n>`` numbering agrees everywhere.

    When ``ring_region`` is given, only islands closed by it (see
    :func:`is_ring_closed`) are returned: an unclosed deep-n-well does not
    isolate its p-well, so that geometry stays on the shared substrate
    rather than hiding an ``erc.supply_short``. ``None`` keeps every island.

    ``well_region`` (the deck's ``substrate_isolation_wells`` layer) then
    splits an island that holds disjoint isolated wells, in that island's
    place: see :func:`split_islands_by_wells`. ``None`` splits nothing.
    """
    components = (
        kdb.Region(component) for component in isolation_region.merged().each()
    )
    if ring_region is not None:
        components = (c for c in components if is_ring_closed(c, ring_region))
    return split_islands_by_wells(sorted(components, key=_bbox_key), well_region)


def split_islands_by_wells(
    islands: list[kdb.Region], well_region: kdb.Region | None
) -> list[kdb.Region]:
    """Refine ``islands`` by the isolated wells drawn inside them (#12617).

    A deep-n-well tub isolates each p-well drawn in it from the substrate
    *and* from the tub's other p-wells, so two disjoint wells in one tub are
    two bodies: a tap in one does not bias the other. ``well_region`` is the
    deck's ``substrate_isolation_wells`` layer (gf180mcu ``LVPWELL``), whose
    connected components are counted per island after clipping to it.

    An island holding two or more such components is replaced, in place, by
    one entry per component (bounding-box order) followed by the island's
    remainder outside every well. Wells come first so a channel crossing one
    well's edge belongs to that well. Geometry merely touching the edge from
    the remainder stays there.

    An island holding one component or none is returned unchanged, so a tub
    that draws no well, or a single connected one, keeps its one identity.
    ``None`` or an empty ``well_region`` returns ``islands`` itself.
    """
    if well_region is None or well_region.is_empty() or not islands:
        return islands
    # A scratch shape tree hands each island only the wells whose bounding
    # box touches its own. Clipping the whole layer once per island is
    # islands x wells: measured 19 s for 1600 two-well islands, 0.4 s here.
    scratch = kdb.Layout()
    cell = scratch.create_cell("WELLS")
    layer = scratch.layer(0, 0)
    cell.shapes(layer).insert(well_region)
    refined: list[kdb.Region] = []
    for island in islands:
        near = kdb.Region(cell.begin_shapes_rec_touching(layer, island.bbox()))
        wells = [_SplitWell(well) for well in (near & island).merged().each()]
        if len(wells) < 2:
            refined.append(island)
            continue
        refined.extend(sorted(wells, key=_bbox_key))
        # Never empty: disjoint wells cannot cover a connected island.
        remainder = _SplitPiece()
        remainder.insert(island - near)
        refined.append(remainder)
    return refined


def add_straddling_gates(
    islands: list[kdb.Region],
    channels: Iterable[kdb.Region],
    substrate_net: str,
) -> list[str]:
    """Give channels that lie in two or more split wells a body of their own.

    Such a channel has no one body, and choosing a well by drawing order would
    let a mirrored copy of the layout change the LVS verdict (#12617). Append
    one entry holding those channels: no tap reaches it, so the devices keep an
    untied ``<substrate_net>_iso<n>`` net. Use the same NMOS channels as device
    recognition, after flavour exclusions and dummy suppression.
    Returns one warning naming that net and the channels. With no such
    channel, ``islands`` is left alone.
    """
    wells = [island for island in islands if isinstance(island, _SplitWell)]
    if not wells:
        return []
    gates = kdb.Region()
    for channel in channels:
        gates += channel
    gates.merge()
    seen, straddling = kdb.Region(), _StraddlingGates()
    for well in wells:
        here = gates.overlapping(well)
        straddling.insert(here & seen)
        seen += here
    straddling.merge()
    if straddling.is_empty():
        return []
    islands.append(straddling)
    where = ", ".join(str(gate.bbox()) for gate in straddling.each())
    return [
        f"{straddling.count()} NMOS channel(s) lie in two or more disjoint "
        "isolated wells, so their body is ambiguous. They are bound to the "
        f"untied net '{substrate_net}_iso{len(islands) - 1}' and cannot match a "
        f"tied body (channel boxes in database units: {where})"
    ]


def partition_gates_by_islands(
    gates: kdb.Region, active: kdb.Region, islands: list[kdb.Region]
) -> tuple[kdb.Region, list[kdb.Region]]:
    """Assign each NMOS channel in ``gates`` to the island that is its body.

    A whole island claims every channel of an ``active`` component touching it
    (#1128). Inside a split island the channel's own location decides instead
    (#12617), because the source or drain of a device in one well may be drawn
    into the next. Returns ``(outside, per_island)``.
    """
    rest = gates.merged()
    parts = [kdb.Region() for _ in islands]
    # Channels in several wells first, then each split island's wells before
    # its remainder (list order).
    order = sorted(
        (i for i, island in enumerate(islands) if isinstance(island, _SplitPiece)),
        key=lambda i: not isinstance(islands[i], _StraddlingGates),
    )
    for index in order:
        parts[index] = rest.overlapping(islands[index])
        rest = rest.not_overlapping(islands[index])
    whole = _whole_islands(islands)
    tubs = kdb.Region()
    for island in whole:
        tubs += island
    near = active.merged().interacting(tubs).interacting(rest)
    _outside, near_parts = partition_region_by_islands(near, whole)
    for index, component in enumerate(near_parts):
        if not component.is_empty():
            parts[index] += rest.interacting(component)
            rest = rest.not_interacting(component)
    return rest, parts


def partition_mos_by_islands(
    active: kdb.Region,
    gates: kdb.Region,
    diffusion: kdb.Region,
    islands: list[kdb.Region],
) -> list[tuple[kdb.Region, kdb.Region]]:
    """``(gate, source/drain)`` of each NMOS extraction pass: the devices
    outside every island, then one pair per island.

    Without a split island an active component goes to one pass as a whole.
    With one, a diffusion shared by channels in two wells is in both passes.
    Use the surviving gates throughout. Recomputing them from active and poly
    would restore dummy channels (#12648).
    """
    if not islands:
        return [(gates, diffusion)]
    if not any(isinstance(island, _SplitPiece) for island in islands):
        outside, parts = partition_region_by_islands(active, islands)
        return [(part & gates, part & diffusion) for part in (outside, *parts)]
    outside, parts = partition_gates_by_islands(gates, active, islands)
    return [(gate, diffusion.interacting(gate)) for gate in (outside, *parts)]


def _whole_islands(islands: list[kdb.Region]) -> list[kdb.Region]:
    """``islands`` with every split piece emptied, so indices still align."""
    return [kdb.Region() if isinstance(i, _SplitPiece) else i for i in islands]


def partition_region_by_islands(
    region: kdb.Region, islands: list[kdb.Region]
) -> tuple[kdb.Region, list[kdb.Region]]:
    """Assign each connected component to the first matching body (#1128).

    Whole islands and asserted boxes accept a touch. A piece of a split island
    requires positive overlap (#12617). A component reaching several pieces
    still goes to the first, so NMOS channels and taps use
    :func:`partition_gates_by_islands` and :func:`partition_substrate_taps`.

    Returns ``(region, [])`` -- ``region`` itself, completely unmodified,
    with no connected-component walk at all -- when ``islands`` is empty.
    This is the overwhelmingly common case (a deck that declares no
    ``substrate_isolation``, or a layout that draws no shapes on one that is
    declared) and is deliberately a fast, no-op path: skipping the walk
    means the returned region is the exact same object passed in, not a
    reassembled-from-merged-components copy that could fracture polygons
    differently, so every caller stays byte-for-byte identical to the
    pre-#1128 code path in that case.
    """
    if not islands:
        return region, []
    outside = kdb.Region()
    per_island: list[kdb.Region] = [kdb.Region() for _ in islands]
    for component in region.merged().each():
        component_region = kdb.Region(component)
        for index, island in enumerate(islands):
            hit = (
                component_region.overlapping(island)
                if isinstance(island, _SplitPiece)
                else component_region.interacting(island)
            )
            if not hit.is_empty():
                per_island[index] += component_region
                break
        else:
            outside += component_region
    return outside, per_island


class TapPartition(NamedTuple):
    """Substrate-tap diffusion by body, and how each part may be contacted.

    A connectivity graph must keep the slices of a crossing tap apart
    (#12617). Registering the tap whole joins the cuts on its slices, and
    connecting a remainder slice to every cut ties it through one that only
    touches its edge. Use :meth:`conductor` and :meth:`ties`.
    """

    outside: kdb.Region
    per_island: list[kdb.Region]
    #: The parts of taps crossing a split-island edge that lie outside every
    #: well: on the island's remainder, and beyond the island. They may meet
    #: only ``loose_joins``.
    loose: tuple[kdb.Region, kdb.Region]
    #: ``joins`` less the cuts reaching a well slice of the same tap. It is
    #: ``joins`` itself when no island is split.
    loose_joins: kdb.Region | None

    def conductor(self, taps: kdb.Region) -> kdb.Region:
        """``taps`` less the loose parts: geometry that may meet every cut."""
        if all(part.is_empty() for part in self.loose):
            return taps
        return taps - self.loose[0] - self.loose[1]

    def ties(
        self, islands: list[kdb.Region], joins: kdb.Region
    ) -> list[tuple[kdb.Region, kdb.Region]]:
        """``(tap slice, cuts that may tie it)``: outside, then per island."""
        rest = joins if self.loose_joins is None else self.loose_joins
        return [(self.outside, rest)] + [
            (part, joins if isinstance(island, _SplitWell) else rest)
            for island, part in zip(islands, self.per_island, strict=True)
        ]


def partition_substrate_taps(
    taps: kdb.Region, islands: list[kdb.Region], *, joins: kdb.Region | None = None
) -> TapPartition:
    """Assign tap diffusion to bodies, cutting taps at split-island edges.

    Only the diffusion inside a split well can tie it (gf180mcu ``ptap_dw``),
    and a tap crossing several pieces can tie each of them, so every slice is
    judged on its own. Both extraction and ERC supply the contact cuts
    (``joins``, or the direct conductor). A cut reaching any well slice
    cannot also tie the synthetic remainder, even when it straddles the
    edge. With no joins supplied, return the unfiltered geometry.
    Taps clear of every split island keep the original partition rule.
    """
    pieces = [
        (i, island)
        for i, island in enumerate(islands)
        if isinstance(island, _SplitPiece) and not isinstance(island, _StraddlingGates)
    ]
    if not pieces:
        outside, parts = partition_region_by_islands(taps, islands)
        return TapPartition(outside, parts, (kdb.Region(), kdb.Region()), joins)
    wells, remainder = kdb.Region(), kdb.Region()
    for _, piece in pieces:
        if isinstance(piece, _SplitWell):
            wells += piece
        else:
            remainder += piece
    area = wells + remainder
    taps = taps.merged()
    cut = taps.overlapping(area)
    beyond = cut - area
    crossing = cut.not_inside(wells).not_inside(remainder) - wells
    loose_joins = None
    if joins is not None:
        # A direct ERC conductor can span several independent taps. Keep
        # its landings on taps that have no contacted well slice of their own.
        well_sites = (cut & wells).interacting(joins)
        loose_joins = joins.not_interacting(well_sites) + (
            joins & taps.not_overlapping(well_sites)
        )
        beyond = beyond.interacting(loose_joins)
    outside, parts = partition_region_by_islands(
        taps.not_overlapping(area) + beyond, _whole_islands(islands)
    )
    for index, piece in pieces:
        inside = cut & piece
        eligible = joins if isinstance(piece, _SplitWell) else loose_joins
        parts[index] = inside if eligible is None else inside.interacting(eligible)
    return TapPartition(
        outside, parts, (crossing & remainder, crossing - area), loose_joins
    )
