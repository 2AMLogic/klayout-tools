"""Island resistor-network assembly for ``klt power``'s resistive-network
extraction (:mod:`klayout_tools.power`).

:func:`_build_island_network` turns one electrically-connected island's
per-layer polygons and vias into node/edge lists: every merged metal polygon
is modelled by :mod:`klayout_tools._power_mesh`'s polygon-to-resistor
helpers, and every via polygon is tapped onto the modelled rails it
physically lands on (:func:`_add_via_edges`, issue #2259). The network is
then checked to be one connected component (:func:`_warn_if_network_fragmented`).

Split out of :mod:`klayout_tools.power` unchanged (issue #8452) to respect
the per-file size and complexity ratchets; the via-tapping pass became
:func:`_add_via_edges` so :func:`_build_island_network` meets
``MAX_COMPLEXITY``. ``kdb`` is imported under ``TYPE_CHECKING`` for the
annotations and lazily inside the two functions that build a ``kdb.Region``,
so importing this module never imports KLayout.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._power_mesh import (
    _model_box_polygon,
    _model_centreline_polygon,
    _model_mesh_polygon,
)
from ._power_octilinear import has_diagonal_edges, plan_octilinear
from ._unionfind import UnionFind
from .resistor_mesh import decompose_manhattan_polygon, rails_under_via

if TYPE_CHECKING:
    import klayout.db as kdb


def _nearest_endpoint(
    rails: list[dict[str, Any]], x_um: float, y_um: float
) -> str | None:
    """The id of the node nearest to ``(x_um, y_um)`` among the endpoints of
    ``rails`` -- the via-tap approximation :mod:`klayout_tools.power`'s
    docstring documents. ``None`` when ``rails`` is empty.

    ``rails`` must be the merged polygon(s) the via **physically lands on**
    (:func:`rails_under_via`), never every rail the net owns on that layer:
    scoped to the tapped polygon this only moves the tap to one of that
    polygon's own ends, but searched net-wide it rewires the via to an
    unrelated segment that merely happens to be closer (issue #2259)."""
    best_id: str | None = None
    best_dist: float | None = None
    for rail in rails:
        for node_id, nx, ny in rail["endpoints"]:
            dist = (nx - x_um) ** 2 + (ny - y_um) ** 2
            if best_dist is None or dist < best_dist:
                best_dist = dist
                best_id = node_id
    return best_id


def _connected_component_count(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> int:
    """How many connected components one island's emitted resistor network
    has, by union-find over its ``edges``.

    The invariant this exists to check (issue #2259): the connectivity model
    (``LayoutToNetlist``) already decided these nodes are **one** electrically
    connected island, so the network built from it must be one component too.
    More than one means the network lost connectivity the layout has -- which
    is silent and one-directional toward "looks fine", because orphaned nodes
    drop out of ``worst_case_droop_mv`` and carry no current for the EM
    verdict."""
    node_ids = {node["id"] for node in nodes}
    groups = UnionFind(node_ids)
    components = len(node_ids)
    for edge in edges:
        if groups.union(edge["from"], edge["to"]):
            components -= 1
    return components


def _count_via_cuts(
    polygon: Any,
    via: dict[str, Any],
    dbu: float,
    net_name: str,
    island_id: str,
    warnings: list[str],
) -> tuple[int, str]:
    """``(n_cuts, n_cuts_source)`` for one merged via polygon (issue #3401).

    Without the via's ``cut_size_um``/``cut_space_um`` the shape is one cut
    (``"assumed"``, the flat per-shape model). With them, a rectangle holds
    ``floor((W+s)/(c+s)) * floor((H+s)/(c+s))`` cuts at pitch ``c+s``; a
    non-rectangular polygon falls back to ``floor(area / (c+s)^2)`` with a
    warning. Never fewer than one."""
    cut = via.get("cut_size_um")
    space = via.get("cut_space_um")
    if cut is None or space is None:
        return 1, "assumed"
    pitch = cut + space
    box = polygon.bbox()
    # Epsilon absorbs dbu rounding so an exactly-fitting array is not
    # undercounted by a float ulp.
    eps = 1e-9
    if polygon.is_box():
        cols = int((box.width() * dbu + space) / pitch + eps)
        rows = int((box.height() * dbu + space) / pitch + eps)
        n_cuts = cols * rows
    else:
        n_cuts = int(polygon.area() * dbu * dbu / (pitch * pitch) + eps)
        warnings.append(
            f"power net {net_name!r} island {island_id!r}: a non-rectangular "
            f"{via['name']!r} via shape's cut count is estimated from its "
            "area, not counted per cut"
        )
    return max(1, n_cuts), "spec"


def _warn_if_network_fragmented(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    net_name: str,
    island_id: str,
    warnings: list[str],
) -> None:
    """Report, in ``warnings``, an island whose emitted resistor network is
    not one connected component (issue #2259).

    This is the cheap invariant that catches the whole "the network lost
    connectivity the layout has" class outright: the connectivity model
    already decided this island's geometry is electrically one, so anything
    built from it must be one component too. It is worth a warning rather
    than being left implicit because nothing else in the report shows it --
    ``island_count`` still reads 1, and the nodes that fall off the pad's
    component are dropped from ``worst_case_droop_mv`` (making it go *down*)
    and carry no current for the EM verdict."""
    components = _connected_component_count(nodes, edges)
    if components <= 1:
        return
    warnings.append(
        f"power net {net_name!r} island {island_id!r}: the extracted "
        f"resistor network has {components} disconnected components, but "
        "the layout connects this island's geometry as one -- some "
        "connection is not modelled (most often a via layer missing from "
        "'vias', or one whose 'between' roles do not match the layers it "
        "joins). Nodes on components with no pad cannot be solved, so the "
        "reported droop understates the real one"
    )


def _add_via_edges(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    vias: list[dict[str, Any]],
    via_layer_index: dict[str, int],
    rails_by_layer: dict[str, list[dict[str, Any]]],
    dbu: float,
    net_name: str,
    island_id: str,
    warnings: list[str],
    add_edge: Any,
) -> None:
    """The via-tapping pass of :func:`_build_island_network`: one ``"via"``
    edge per merged via polygon the island's ``net`` owns on each ``vias``
    role, between the rail endpoints nearest the polygon's centre on its two
    ``between`` layers.

    Each endpoint search is scoped to the merged rail polygon the via
    physically lands on (issue #2259), never the whole net's rails. A via
    that lands on no modelled segment of either layer is skipped with a
    warning rather than wired to an unrelated segment."""
    import klayout.db as kdb

    for via in vias:
        region = l2n.polygons_of_net(net, via_layer_index[via["name"]]).merged()
        for polygon in region.each():
            box = polygon.bbox()
            cx = (box.left + box.right) / 2 * dbu
            cy = (box.bottom + box.top) / 2 * dbu
            layer_a, layer_b = via["between"]
            # Scoped to the merged polygon this via actually lands on, per
            # role -- never the whole net's rails (issue #2259).
            via_region = kdb.Region(polygon)
            node_a = _nearest_endpoint(
                rails_under_via(rails_by_layer[layer_a], via_region, box), cx, cy
            )
            node_b = _nearest_endpoint(
                rails_under_via(rails_by_layer[layer_b], via_region, box), cx, cy
            )
            if node_a is None or node_b is None:
                missing = layer_a if node_a is None else layer_b
                warnings.append(
                    f"power net {net_name!r} island {island_id!r}: a "
                    f"{via['name']!r} via at ({cx:.3f}, {cy:.3f}) um lands on no "
                    f"modelled {missing!r} segment of this net -- skipped"
                )
                continue
            n_cuts, n_cuts_source = _count_via_cuts(
                polygon, via, dbu, net_name, island_id, warnings
            )
            add_edge(
                "via",
                via["name"],
                node_a,
                node_b,
                via["resistance_ohm"] / n_cuts,
                via["current_limit_a"],
                via["current_limit_source"],
                # Issue #2345: a via edge's geometry is its merged polygon's
                # area, not a length/width -- the flat per-shape model
                # applies to the merged shape as a whole (issue #2345's
                # "per-cut vs per-merged-polygon" caveat, now visible in
                # data).
                area_um2=polygon.area() * dbu * dbu,
                n_cuts=n_cuts,
                n_cuts_source=n_cuts_source,
                resistance_ohm_source=via["resistance_ohm_source"],
            )


def _model_polygon(
    polygon: Any,
    entry: dict[str, Any],
    dbu: float,
    add_node: Any,
    add_edge: Any,
    max_decomposition_cells: int,
    tallies: dict[str, int],
) -> tuple[list[tuple[str, float, float]], str | None]:
    """One merged metal polygon's resistors: ``(endpoints, None)``, or ``([],
    unsolved_reason)`` when it cannot be modelled. A box is one edge; a
    polygon with only axis-aligned edges a rectangle mesh; one with diagonal
    edges a centreline graph (issue #11992). ``tallies`` counts the last two."""
    if polygon.is_box():
        return _model_box_polygon(polygon.bbox(), entry, dbu, add_node, add_edge), None
    if has_diagonal_edges(polygon):
        plan, reason = plan_octilinear(polygon, max_decomposition_cells, dbu)
        if plan is None:
            return [], (
                f"a {entry['name']} segment with 45-degree or other "
                f"non-Manhattan edges could not be modelled -- {reason}"
            )
        tallies["polygons"] += 1
        tallies["runs"] += len(plan.segments) // 2
        return _model_centreline_polygon(plan, entry, dbu, add_node, add_edge), None
    cells, reason = decompose_manhattan_polygon(polygon, max_decomposition_cells)
    if cells is None:
        return [], (
            f"a non-rectangular {entry['name']} segment could not be "
            f"decomposed into rectangles -- {reason}"
        )
    tallies["segments"] += 1
    tallies["cells"] += len(cells)
    return _model_mesh_polygon(cells, entry, dbu, add_node, add_edge), None


def _warn_how_modelled(
    tallies: dict[str, int], net_name: str, island_id: str, warnings: list[str]
) -> None:
    """Say in ``warnings`` which models an island's non-rectangular polygons
    got."""
    prefix = f"power net {net_name!r} island {island_id!r}: "
    if tallies["segments"]:
        warnings.append(
            f"{prefix}{tallies['segments']} non-rectangular segment(s) decomposed "
            f"into {tallies['cells']} rectangular sub-segment(s) -- "
            "resistance is modelled per sub-segment, not from a bounding box"
        )
    if tallies["polygons"]:
        warnings.append(
            f"{prefix}octilinear (45-degree) resistor model applied to "
            f"{tallies['polygons']} segment(s), as {tallies['runs']} straight "
            "run(s) -- resistance is modelled along each centreline at the width "
            "perpendicular to it, with bends and junctions lumped to a point"
        )


def _build_island_network(
    l2n: kdb.LayoutToNetlist,
    net: kdb.Net,
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    layer_index: dict[str, int],
    via_layer_index: dict[str, int],
    dbu: float,
    net_name: str,
    island_id: str,
    warnings: list[str],
    max_decomposition_cells: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Build one electrically-connected island's node/edge lists -- see
    :mod:`klayout_tools.power`'s docstring for the resistor-network model.

    Returns ``(nodes, edges, unsolved_reason)``. ``nodes``/``edges`` are both
    empty when ``net`` has no geometry on any declared ``stackup`` layer (the
    caller decides whether that is worth a warning). ``unsolved_reason`` is a
    string -- with empty ``nodes``/``edges`` -- when some segment's geometry
    cannot be modelled exactly (issue #2171): the island is declared
    unsolved rather than approximated in the non-conservative direction."""
    import klayout.db as kdb

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    rails_by_layer: dict[str, list[dict[str, Any]]] = {
        entry["name"]: [] for entry in stackup
    }
    counters = {"node": 0, "edge": 0}

    def add_node(layer_name: str, x_um: float, y_um: float) -> str:
        node_id = f"n{counters['node']}"
        counters["node"] += 1
        nodes.append(
            {
                "id": node_id,
                "layer": layer_name,
                "x_um": round(x_um, 6),
                "y_um": round(y_um, 6),
            }
        )
        return node_id

    def add_edge(
        kind: str,
        layer_name: str,
        frm: str,
        to: str,
        resistance_ohm: float,
        current_limit_a: float | None = None,
        current_limit_source: str | None = None,
        length_um: float | None = None,
        cross_um: float | None = None,
        area_um2: float | None = None,
        n_cuts: int | None = None,
        n_cuts_source: str | None = None,
        resistance_ohm_source: str | None = None,
    ) -> None:
        edge_id = f"e{counters['edge']}"
        counters["edge"] += 1
        edges.append(
            {
                "id": edge_id,
                "kind": kind,
                "layer": layer_name,
                "from": frm,
                "to": to,
                "resistance_ohm": round(resistance_ohm, 9),
                # Issue #2345: the geometry this edge's resistance (and, for
                # a metal edge, its per-width EM limit) was computed from --
                # `length_um`/`cross_um` on a metal edge
                # (`resistance_ohm = sheet_resistance_ohm_per_sq *
                # length_um / cross_um`, `current_limit_a =
                # current_limit_a_per_um * cross_um`), `area_um2` on a via
                # edge (one merged via polygon -- the flat per-shape
                # `resistance_ohm`/`current_limit_a` applies to the merged
                # shape as a whole, per docs/cli/power.md's "one via shape
                # = one resistor" caveat). `null` for the geometry an
                # edge's kind does not have, matching `current_limit_a`'s
                # own null convention.
                "length_um": round(length_um, 6) if length_um is not None else None,
                "cross_um": round(cross_um, 6) if cross_um is not None else None,
                "area_um2": round(area_um2, 12) if area_um2 is not None else None,
                # Issue #846, Phase 1c: this edge's own EM current-density
                # limit, `null` when its `stackup`/`vias` role declared none
                # -- see `_validate_stackup`/`_validate_vias` in
                # :mod:`klayout_tools.power` and `docs/cli/power.md`'s "EM
                # current-density verdict" section.
                "current_limit_a": (
                    round(current_limit_a, 12) if current_limit_a is not None else None
                ),
                "current_limit_source": current_limit_source,
                # Issue #5791: where this edge's `resistance_ohm` came
                # from -- the contributing role's spec citation
                # (`stackup[].sheet_resistance_source` on a metal edge,
                # `vias[].resistance_ohm_source` on a via edge), `null`
                # when that role declared none.
                "resistance_ohm_source": resistance_ohm_source,
                # Issue #3401: cuts this via edge's `resistance_ohm` was
                # divided across (`null` on a metal edge); `n_cuts_source`
                # is "spec" when `cut_size_um`/`cut_space_um` derived it,
                # "assumed" when absent (one cut, the flat per-shape model).
                "n_cuts": n_cuts,
                "n_cuts_source": n_cuts_source,
            }
        )

    tallies = {"segments": 0, "cells": 0, "polygons": 0, "runs": 0}
    for entry in stackup:
        region = l2n.polygons_of_net(net, layer_index[entry["name"]]).merged()
        for polygon in region.each():
            endpoints, reason = _model_polygon(
                polygon,
                entry,
                dbu,
                add_node,
                add_edge,
                max_decomposition_cells,
                tallies,
            )
            if reason is not None:
                return [], [], reason
            if endpoints:
                # `region`/`bbox` scope each via tap's endpoint search to the
                # polygon it lands on (issue #2259) -- see `rails_under_via`.
                rails_by_layer[entry["name"]].append(
                    {
                        "endpoints": endpoints,
                        "region": kdb.Region(polygon),
                        "bbox": polygon.bbox(),
                    }
                )

    _warn_how_modelled(tallies, net_name, island_id, warnings)

    _add_via_edges(
        l2n,
        net,
        vias,
        via_layer_index,
        rails_by_layer,
        dbu,
        net_name,
        island_id,
        warnings,
        add_edge,
    )

    # The connectivity model already declared these nodes one island, so the
    # network built from it must be one connected component (issue #2259).
    _warn_if_network_fragmented(nodes, edges, net_name, island_id, warnings)

    return nodes, edges, None
