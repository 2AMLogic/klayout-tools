"""Supplementary spacing checks for derived plates on their own metal layer."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb


def separate_peer_plates(
    region: kdb.Region,
    other_region: kdb.Region,
    base_region: kdb.Region,
    distance: int,
) -> tuple[kdb.Region, kdb.EdgePairs]:
    """Return unrelated metal and the spacing findings involving plate-bearing metal.

    For gf180mcu's `mim.space.1`, the derived region is the virtual bottom
    plate cut from Metal4. Remove whole polygons that touch the unsized
    FuseTop region, using the same selection that feeds the derivation.
    Subtracting only the derived fragments would create a zero-gap clipping seam.
    """
    import klayout.db as kdb

    other_merged = other_region.merged()
    peer_region = other_merged.interacting(base_region)
    unrelated_metal = other_merged - peer_region

    # Compare distinct, whole polygons. Using the clipped outlines could
    # introduce a false gap between two devices that share one bottom plate.
    edge_pairs = peer_region.isolated_check(distance)

    # Use the PDK's unshielded separation check on each whole polygon and
    # its own virtual plates, so returning leads are measured and adjacent
    # MiM pairs are counted only by the peer check.
    for polygon in peer_region.each():
        plate_metal = kdb.Region(polygon)
        own_plates = region.interacting(plate_metal)
        for edge_pair in plate_metal.separation_check(
            own_plates, distance, shielded=False
        ).each():
            # Continuous metal at an angled join can produce a zero-gap pair.
            if edge_pair.distance() != 0:
                edge_pairs.insert(edge_pair)
    return unrelated_metal, edge_pairs
