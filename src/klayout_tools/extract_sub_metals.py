"""The conductor levels below ``metals[0]`` of ``klt extract`` (issue #11529):
``ExtractionDeck.sub_metals``, read off the layout, registered with
``LayoutToNetlist`` and connected to what their cuts join.

A leaf like the other ``extract_*`` helpers: it imports ``klayout.db`` and
the deck types, never ``extract``. A
**private implementation module, not part of the public API**.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import klayout.db as kdb

    from .decks import ExtractionDeck
    from .decks.extraction_sub_metal import SubMetalCut, SubMetalLevel


def conductor_key(level: SubMetalLevel) -> str:
    """The internal ``layer_index`` key of a level's own conductor layer
    (reports and coupling rows use ``level.name`` itself)."""
    return f"sub_metal_level.{level.name}"


def read_sub_metals(
    layout: kdb.Layout, top_cell: kdb.Cell, deck: ExtractionDeck
) -> dict[str, kdb.Region]:
    """``{layer_index key: Region}`` for every ``sub_metals`` conductor and
    cut layer, as drawn: ``extract.py`` masks and counts the black-box marker
    for these with every other conductor layer. Empty for a deck that
    declares no level, so nothing downstream runs."""
    regions = {
        conductor_key(level): _drawn(layout, top_cell, level.layer)
        for level in deck.sub_metals
    }
    for level in deck.sub_metals:
        for cut in level.cuts:
            regions[cut_key(level, cut)] = _drawn(layout, top_cell, cut.layer)
    return regions


def _drawn(
    layout: kdb.Layout, top_cell: kdb.Cell, layer: tuple[int, int]
) -> kdb.Region:
    import klayout.db as kdb

    return kdb.Region(top_cell.begin_shapes_rec(layout.layer(*layer)))


def cut_key(level: SubMetalLevel, cut: SubMetalCut) -> str:
    """The ``layer_index`` key of one cut layer of ``level``; the length
    prefix keeps any two (level, cut) name pairs distinct."""
    return f"sub_metal_cut.{len(level.name)}.{level.name}.{cut.name}"


def register_sub_metals(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    layer_index: dict[str, int],
    regions: dict[str, kdb.Region],
) -> None:
    """Register every ``sub_metals`` layer under its ``layer_index`` key, the
    way ``extract.py`` registers ``poly``/``contact``/each metal level."""
    for level in deck.sub_metals:
        for key in (conductor_key(level), *(cut_key(level, cut) for cut in level.cuts)):
            layer_index[key] = l2n.register(regions[key], key)


def connect_sub_metals(
    l2n: kdb.LayoutToNetlist,
    deck: ExtractionDeck,
    regions: dict[str, kdb.Region],
    poly: kdb.Region,
    diffusion: list[kdb.Region],
    metals: list[kdb.Region],
) -> list[kdb.Region]:
    """Join each level's conductor to every region its cuts name: the
    ``poly`` role, every MOS source/drain region, a ``metals`` index, or
    another level's conductor. A cut joining a metal index the deck lacks
    joins nothing (the schema already refused one out of range). Return the
    registered cuts that can also land on an abstracted cell's poly terminal."""
    from .decks.extraction_sub_metal import JOINS_DIFFUSION, JOINS_POLY

    poly_cuts = []
    for level in deck.sub_metals:
        conductor = regions[conductor_key(level)]
        l2n.connect(conductor)
        for cut in level.cuts:
            cut_layer = regions[cut_key(level, cut)]
            l2n.connect(conductor, cut_layer)
            if cut.joins == JOINS_POLY:
                l2n.connect(cut_layer, poly)
                poly_cuts.append(cut_layer)
            elif cut.joins == JOINS_DIFFUSION:
                for region in diffusion:
                    l2n.connect(cut_layer, region)
            elif isinstance(cut.joins, int):
                if cut.joins < len(metals):
                    l2n.connect(cut_layer, metals[cut.joins])
            else:
                l2n.connect(cut_layer, regions[conductor_key(_level(deck, cut.joins))])
    return poly_cuts


class SubMetalLanding(NamedTuple):
    level: str
    joins: str | int
    region: kdb.Region

    def role_pair(self) -> tuple[tuple[str, ...], str]:
        """Lower role candidates and upper role for graph and cut inventory."""
        if isinstance(self.joins, int):
            return (self.level,), f"metal{self.joins}"
        if self.joins == "diffusion":
            return ("nfet_sd", "pfet_sd", "diffusion"), self.level
        return (self.joins,), self.level


def sub_metal_landings(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    deck: ExtractionDeck,
    layer_index: dict[str, int],
) -> list[SubMetalLanding]:
    """The net's nonempty declared cut layers and the two roles each joins."""
    landings: list[SubMetalLanding] = []
    for level in deck.sub_metals:
        for cut in level.cuts:
            shapes = l2n.polygons_of_net(net, layer_index[cut_key(level, cut)])
            if not shapes.is_empty():
                landings.append(SubMetalLanding(level.name, cut.joins, shapes))
    return landings


def sub_metal_ports(
    landings: Sequence[SubMetalLanding], conductors: Mapping[str | int, kdb.Region]
) -> dict[str | int, list[kdb.Region]]:
    """The lumped-resistance ports of each conductor role: one region per
    **conductor interface** (the unordered pair a cut joins), whichever cut
    layers draw it, holding only the cuts with the net's conductor on both
    sides. A cut with one side missing leads nowhere and is not a port."""
    import klayout.db as kdb

    interfaces: dict[frozenset, tuple[str, str | int, kdb.Region]] = {}
    for level, joins, shapes in landings:
        if level not in conductors or joins not in conductors:
            continue
        both = shapes.merged().overlapping(conductors[level])
        both = both.overlapping(conductors[joins])
        if both.is_empty():
            continue
        key = frozenset((level, joins))
        _, _, cuts = interfaces.setdefault(key, (level, joins, kdb.Region()))
        cuts.insert(both)
    ports: dict[str | int, list[kdb.Region]] = {}
    for level, joins, cuts in interfaces.values():
        cuts = cuts.merged()
        ports.setdefault(level, []).append(cuts)
        ports.setdefault(joins, []).append(cuts)
    return ports


def _level(deck: ExtractionDeck, name: str) -> SubMetalLevel:
    return next(level for level in deck.sub_metals if level.name == name)
