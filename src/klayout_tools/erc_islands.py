"""Isolation-island partition shared by ``klt extract`` and ``klt erc``.

Neutral home so both engines number and classify deep-well isolation islands
with the same code (design note ``docs/design/erc-substrate-continuity.md``
section 5). Pure functions over ``klayout.db`` regions; no deck or extraction
dependency.
"""

from __future__ import annotations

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


class _SplitWell(kdb.Region):
    """A well sharing a boundary with its parent island's remainder.

    Only these regions require positive area to claim a component. Keep
    that distinction per region since one layout can also have whole tubs.
    """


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
    remainder outside every well. Wells come first so a component crossing
    a well edge belongs to the well. A component merely touching the edge
    from the remainder stays there.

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
        refined.append(island - near)
    return refined


def partition_region_by_islands(
    region: kdb.Region, islands: list[kdb.Region]
) -> tuple[kdb.Region, list[kdb.Region]]:
    """Assign each connected component to the first matching body (#1128).

    Whole islands and asserted boxes accept a touch. A split well requires
    positive overlap (#12617), since a tap on the other side of its edge
    belongs to the remainder. Keep components whole for device recognition.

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
                if isinstance(island, _SplitWell)
                else component_region.interacting(island)
            )
            if not hit.is_empty():
                per_island[index] += component_region
                break
        else:
            outside += component_region
    return outside, per_island


def partition_substrate_taps(
    taps: kdb.Region, islands: list[kdb.Region], *, joins: kdb.Region | None = None
) -> tuple[kdb.Region, list[kdb.Region]]:
    """Only tap diffusion inside a split well can tie it (gf180mcu ``ptap_dw``).

    Extraction connects contacts to these clipped slices. ERC already
    wired the full tap in its tie graph, so check the same contact cuts
    (or the direct conductor) against the clipped slice here.
    """
    outside, parts = partition_region_by_islands(taps, islands)
    for index, island in enumerate(islands):
        if isinstance(island, _SplitWell) and not parts[index].is_empty():
            inside = parts[index] & island
            parts[index] = inside if joins is None else inside.interacting(joins)
    return outside, parts
