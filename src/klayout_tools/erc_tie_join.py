"""Tap conductors of ``klt erc`` ties in the tie extraction graph.

One tie's taps can span several tap layers: a tap crossing the edge of a split
isolation island is one conductor per slice (issue #12617), so every reader
goes through :func:`net_tap_polygons` rather than a single layer index.
"""

from __future__ import annotations

from typing import Any


def register_tie_join(
    l2n: Any,
    regions: dict[str, Any],
    tie: dict[str, Any],
    tap_sites: Any,
    islands: list[Any],
) -> tuple[tuple[int, ...], bool, Any]:
    """Wire the tap sites to the declared ``connect_to`` role.

    Return the tap layer indices, a disjointness flag and the geometry
    joining the taps to the role (qualified cuts or the conductor itself).
    The substrate pass needs that geometry when a well clips a tap.

    ``islands`` holds the isolation islands of a substrate tie, and is empty
    for a drawn-well tie. A tap crossing a split island's edge is one
    conductor per slice, as in extraction (#12617): its loose slices get
    layers of their own, joined only through cuts no well slice has taken.

    The flag tells :func:`~klayout_tools.erc_ties._degenerate_tie_reasons`
    whether a direct tie misses its target everywhere (#7419). Measure it on
    the declared ``tap_region``, before a substrate assertion narrows it (#9659).
    A contact-qualified tie always returns ``False`` for this flag.
    """
    from .erc_islands import partition_substrate_taps

    target = regions[tie["connect_to"]]
    disjoint = False
    if tie["through"] is None:
        disjoint = tie["tap_region"].interacting(target).is_empty()
        joins = target
    else:
        # Keep each whole cut that lands on both sides. A cut landing only
        # on the other endpoint of the declared via cannot tie this role.
        joins = regions[tie["through"]].overlapping(target).overlapping(tap_sites)
        l2n.register(joins)
        l2n.connect(joins, target)
    slices = partition_substrate_taps(tap_sites, islands, joins=joins)
    conductor = slices.conductor(tap_sites)
    tap_indices = [l2n.register(conductor, f"{tie['name']}__tap")]
    l2n.connect(conductor)
    l2n.connect(conductor, joins)
    if conductor is not tap_sites:
        l2n.register(slices.loose_joins)
        l2n.connect(slices.loose_joins, joins)
        for loose in slices.loose:
            tap_indices.append(l2n.register(loose))
            l2n.connect(loose)
            l2n.connect(loose, slices.loose_joins)
    return tuple(tap_indices), disjoint, joins


def net_tap_polygons(l2n: Any, net: Any, tie: dict[str, Any]) -> Any:
    """``net``'s own polygons over every tap layer registered for ``tie``."""
    import klayout.db as kdb

    taps = kdb.Region()
    for index in tie["tap_indices"]:
        taps += l2n.polygons_of_net(net, index)
    return taps
