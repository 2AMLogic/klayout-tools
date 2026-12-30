"""Drawn conductors carrying selected ports of an extracted electrical net."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Set
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from .extract_core_connectivity import connect_metal_stack, connect_tap_ties

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


class PortLocation(NamedTuple):
    role: str
    name: str
    x: int
    y: int


@dataclass
class PortLocations:
    """Literal port occurrences on the selected top circuit's clusters."""

    top: str
    by_cluster: dict[int, set[PortLocation]] = field(default_factory=dict)

    def add(self, net: kdb.Net, role: str, name: str, point: kdb.Point) -> None:
        if net.circuit().name == self.top:
            self.by_cluster.setdefault(net.cluster_id, set()).add(
                PortLocation(role, name, point.x, point.y)
            )


def _drawn_islands(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: ExtractionDeck,
    marks: Set[PortLocation],
) -> list[list[str]]:
    """Extract just this net's drawn shapes, without a global substrate tie.

    Attach the selected texts to their own conductors in the routing graph.
    Each island then supplies its port names directly, without point probes.
    """
    import klayout.db as kdb

    routing = kdb.LayoutToNetlist(net.circuit().name, l2n.internal_layout().dbu)
    conductors: dict[str, kdb.Region] = {}

    def conductor(role: str) -> kdb.Region:
        index = l2n.layer_index(role)
        region = (
            kdb.Region() if index is None else l2n.polygons_of_net(net, index, True)
        )
        routing.register(region, role)
        conductors[role] = region
        return region

    contact, poly = conductor("contact"), conductor("poly")
    routing.connect(poly)
    routing.connect(contact)
    routing.connect(poly, contact)
    well, tap = conductor("nwell"), conductor("tap")
    routing.connect(well)
    connect_tap_ties(routing, well, tap, contact, ())
    metals = [conductor(f"metal{i}") for i in range(len(deck.metals))]
    vias = [
        conductor(f"via{i}")
        for i in range(min(len(deck.vias), max(0, len(metals) - 1)))
    ]
    connect_metal_stack(routing, contact, metals, vias, ())
    texts_by_role: dict[str, kdb.Texts] = defaultdict(kdb.Texts)
    for role, name, x, y in marks:
        texts_by_role[role].insert(kdb.Text(name, x, y))
    indexes = []
    for role, texts in texts_by_role.items():
        indexes.append(routing.register(texts, role + "_ports"))
        routing.connect(conductors[role], texts)
    routing.extract_netlist()
    circuit = routing.netlist().circuit_by_name(net.circuit().name)
    groups = []
    if circuit is not None:
        for island in circuit.each_net():
            names = {
                t.string
                for i in indexes
                for t in routing.texts_of_net(island, i, False).each()
            }
            if names:
                groups.append(sorted(names))
    return sorted(groups)


def substrate_tap_layers(l2n: kdb.LayoutToNetlist) -> list[int]:
    """Registered substrate-tie slices with drawn geometry."""
    return [
        index
        for index in l2n.layer_indexes()
        if l2n.layer_name(index).startswith("tap_substrate")
        and not l2n.layer_by_index(index).is_empty()
    ]


def port_islands(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: ExtractionDeck,
    marks: Set[PortLocation],
    substrate_layers: list[int],
) -> list[list[str]]:
    """Partition the selected names only where a global tie could join islands."""
    names = sorted({m.name for m in marks})
    if not names:
        return []
    if len(names) > 1 and not (net.terminal_count() or net.subcircuit_pin_count()):
        if any(
            not l2n.polygons_of_net(net, i, True).is_empty() for i in substrate_layers
        ):
            return _drawn_islands(l2n, net, deck, marks)
    return [names]
