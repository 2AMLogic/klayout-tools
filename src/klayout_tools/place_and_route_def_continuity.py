"""Whether a committed stream's power straps are electrically joined to the
grid (issue #11569).

:mod:`~klayout_tools.place_and_route_def_evidence` shows that a special net's
routing is drawn in a committed GDS, layer by layer. A strap run and a via cut
can each be drawn and still sit on separate conductors, so this module follows
the connections: shapes join on a layer where they touch and across layers only
through one of the net's own via cuts.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any


def via_links(special: Any, special_top: Any, cuts: set[str]) -> set[tuple[str, str]]:
    """The ``(cut layer, conductor layer)`` pairs the net's own vias join."""
    names = {
        index: special.get_info(index).name.split(".")[0]
        for index in special.layer_indexes()
    }
    links: set[tuple[str, str]] = set()
    for cell_index in {instance.cell_index for instance in special_top.each_inst()}:
        cell = special.cell(cell_index)
        if not cell.name.startswith("VIA_"):
            continue
        drawn = {name for index, name in names.items() if not cell.bbox(index).empty()}
        links.update((cut, other) for cut in drawn & cuts for other in drawn - cuts)
    return links


def _pieces(
    layers: dict[str, Any], links: set[tuple[str, str]]
) -> Iterator[dict[str, Any]]:
    """The electrically connected pieces of one net's geometry: shapes join
    on a layer where they touch, and across layers only through a via's cut.
    Nothing is sized, so a one-dbu gap separates."""
    import klayout.db as kdb

    rest = {name: region.merged() for name, region in layers.items()}
    edges = [
        edge
        for cut, other in sorted(links)
        if cut in rest and other in rest
        for edge in ((cut, other), (other, cut))
    ]
    for name in rest:
        while not rest[name].is_empty():
            piece = {layer: kdb.Region() for layer in rest}
            piece[name].insert(next(iter(rest[name].each_merged())))
            rest[name] -= piece[name]
            grown = True
            while grown:
                grown = False
                for source, target in edges:
                    touched = piece[source] & rest[target]
                    if touched.is_empty():
                        continue
                    found = rest[target].interacting(touched)
                    piece[target] += found
                    rest[target] -= found
                    grown = True
            yield piece


def _overlaps(piece: dict[str, Any], regions: dict[str, Any]) -> bool:
    return any(
        layer in piece and (piece[layer] & region).area()
        for layer, region in regions.items()
    )


def strap_connected(
    required: dict[str, Any],
    present: dict[str, Any],
    links: set[tuple[str, str]],
    cuts: set[str],
    strap_runs: dict[str, Any],
    rails: dict[str, Any],
) -> bool:
    """Whether the committed stream (``present``) splits none of the pieces
    the DEF draws (``required``), and one piece carries a strap run through a
    via to another conductor layer -- to the net's FOLLOWPIN rails, where it
    draws any. A strap and a via on separate pieces do not count."""
    pieces = list(_pieces(present, links))
    if len(pieces) > sum(1 for _ in _pieces(required, links)):
        return False
    return any(
        _overlaps(piece, strap_runs)
        and (not rails or _overlaps(piece, rails))
        and sum(not piece[layer].is_empty() for layer in piece.keys() - cuts) > 1
        for piece in pieces
    )
