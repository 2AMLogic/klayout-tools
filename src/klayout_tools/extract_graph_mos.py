"""MOS source/drain footprints for the ``--resistance-graph`` report (#8907).

The graph models each M1 contact onto a MOS source/drain with the deck's N+ or
P+ contact resistance, so it needs to know which polarity every extracted S/D
terminal footprint belongs to. Split out of :mod:`extract_graph_ports` to hold
that module's file-size ceiling.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    import klayout.db as kdb

    from .decks import MOSFlavour

MOS_SD_ROLES = ("nfet_sd", "pfet_sd")


def mos_sd_layer_roles(
    l2n: kdb.LayoutToNetlist, flavours: Iterable[MOSFlavour]
) -> dict[int, str]:
    """Layer index -> N+/P+ role (``nfet_sd``/``pfet_sd``) of every layer a MOS
    source/drain terminal footprint can come from.

    KLayout registers flavoured and isolated source/drain layers with a suffix
    (``nfet_sd_06v0``). A ``drain_marker`` flavour (gf180mcu's asymmetric LDMOS,
    issue #4570) instead hands the extractor explicit ``mos_source_<flavour>``
    and ``mos_drain_<flavour>`` terminal layers, which no suffix rule reaches.
    Both carry that flavour's own polarity: ``extract_flavour`` gives its
    terminal pair to the PMOS pass when ``pfet_only`` and to the NMOS pass
    otherwise."""
    names = list(l2n.layer_names())
    roles = {
        l2n.layer_index(name): role
        for name in names
        for role in MOS_SD_ROLES
        if name == role or name.startswith(role + "_")
    }
    for flavour in flavours:
        if flavour.drain_marker is None:
            continue
        role = "pfet_sd" if flavour.pfet_only else "nfet_sd"
        for name in (f"mos_source_{flavour.flavour}", f"mos_drain_{flavour.flavour}"):
            if name in names:
                roles[l2n.layer_index(name)] = role
    return roles


def mos_sd_footprints(
    l2n: kdb.LayoutToNetlist, net: kdb.Net, layer_roles: Mapping[int, str]
) -> dict[str, kdb.Region]:
    """The merged source/drain terminal footprint of ``net`` per N+/P+ role,
    read from the extracted devices' own S/D terminals."""
    import klayout.db as kdb

    regions = {role: kdb.Region() for role in MOS_SD_ROLES}
    for terminal in net.each_terminal():
        if terminal.terminal_def().name not in ("S", "D"):
            continue
        for index, region in l2n.shapes_of_terminal(terminal).items():
            if index in layer_roles:
                regions[layer_roles[index]].insert(region)
    return {role: region.merged() for role, region in regions.items()}
