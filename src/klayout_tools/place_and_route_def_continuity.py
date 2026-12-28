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
from typing import Any, NamedTuple


class GridComparison(NamedTuple):
    """One special net's DEF routing as found on the committed stream."""

    missing: set[str]
    has_cut: bool
    #: ``(DEF layer, GDS "layer/datatype")`` of every strap run found.
    strap_layers: set[tuple[str, str]]
    #: The strap runs of the connected pieces (none when not connected), by
    #: GDS "layer/datatype", in the committed stream's dbu.
    straps: dict[str, Any]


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


def connected_straps(
    required: dict[str, Any],
    present: dict[str, Any],
    links: set[tuple[str, str]],
    cuts: set[str],
    strap_runs: dict[str, Any],
    rails: dict[str, Any],
) -> dict[str, Any]:
    """The strap runs, by layer, of every piece that carries one through a via
    to another conductor layer and to the net's FOLLOWPIN rails; none when the
    committed stream (``present``) splits a piece the DEF draws
    (``required``). A strap and a via on separate pieces do not count, and a
    net that draws no rail has nothing to say where its supply is."""
    import klayout.db as kdb

    pieces = list(_pieces(present, links))
    if len(pieces) > sum(1 for _ in _pieces(required, links)):
        return {}
    found = {layer: kdb.Region() for layer in strap_runs}
    for piece in pieces:
        if (
            _overlaps(piece, strap_runs)
            and _overlaps(piece, rails)
            and sum(not piece[layer].is_empty() for layer in piece.keys() - cuts) > 1
        ):
            for layer in strap_runs.keys() & piece.keys():
                found[layer] += piece[layer] & strap_runs[layer]
    return {layer: run for layer, run in found.items() if not run.is_empty()}


def _via_geometry(special_top: Any, index: int) -> Any:
    import klayout.db as kdb

    pads = kdb.Region()
    for instance in special_top.each_inst():
        if instance.cell.name.startswith("VIA_"):
            master = kdb.Region(instance.cell.begin_shapes_rec(index))
            for transform in instance.cell_inst.each_cplx_trans():
                pads.insert(master.transformed(transform))
    return pads


def compare_grid(
    special: Any,
    special_top: Any,
    merged: Any,
    merged_top: Any,
    committed: Any,
    committed_top: Any,
    cuts: set[str],
    stripes: dict[str, Any],
    rails: dict[str, Any],
) -> GridComparison:
    """Check routing retained by the merge and require physical evidence
    of a run outside via pads, a cut on a technology CUT layer, and
    (``connected_straps``) the two joined on the committed stream.
    """
    import klayout.db as kdb

    dbus = (special.dbu, merged.dbu, committed.dbu)
    dbu = min(dbus)
    tolerance = max(1, round(max(dbus) / dbu))

    def scaled(region: Any, layout: Any) -> Any:
        return region.transformed(kdb.ICplxTrans(layout.dbu / dbu))

    def flat(layout: Any, top: Any, info: Any) -> Any:
        index = layout.find_layer(info.layer, info.datatype)
        if index is None:
            return kdb.Region()
        return scaled(kdb.Region(top.begin_shapes_rec(index)), layout)

    missing = set(stripes)
    has_cut = False
    required_grid: dict[str, Any] = {}
    present_grid: dict[str, Any] = {}
    strap_runs: dict[str, Any] = {}
    strap_layers: set[tuple[str, str]] = set()
    for index in special.layer_indexes():
        info = special.get_info(index)
        layer = info.name.split(".")[0]
        wires = kdb.Region(special_top.shapes(index))
        pads = _via_geometry(special_top, index)
        drawn = wires | pads
        if not drawn.area():
            continue
        required = scaled(drawn, special) & flat(merged, merged_top, info)
        present = flat(committed, committed_top, info)
        if required.is_empty() or not (required - present.sized(tolerance)).is_empty():
            missing.add(f"{info.layer}/{info.datatype}")
            continue
        required_grid[layer] = required_grid.get(layer, kdb.Region()) + required
        present_grid[layer] = present_grid.get(layer, kdb.Region()) + (
            required & present
        )
        if layer in cuts and (scaled(pads, special) & required & present).area():
            has_cut = True
        if layer in stripes:
            run = scaled((stripes[layer] & wires) - pads, special) & required & present
            if run.area():
                missing.discard(layer)
                strap_runs[layer] = strap_runs.get(layer, kdb.Region()) + run
                strap_layers.add((layer, f"{info.layer}/{info.datatype}"))
    straps = connected_straps(
        required_grid,
        present_grid,
        via_links(special, special_top, cuts),
        cuts,
        strap_runs,
        {layer: scaled(region, special) for layer, region in rails.items()},
    )
    to_committed = kdb.ICplxTrans(dbu / committed.dbu)
    return GridComparison(
        missing,
        has_cut,
        strap_layers,
        {
            gds_layer: straps[layer].transformed(to_committed)
            for layer, gds_layer in strap_layers
            if layer in straps
        },
    )
