"""Extract power-net connectivity and build each matched island network."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._devices import conductor_role_layers, cut_device_bodies, device_body_cuts
from ._layout import region as _region
from ._layout import texts as _texts
from ._power_network import _build_island_network
from ._power_spec import PowerError

if TYPE_CHECKING:
    import klayout.db as kdb


def _net_labels(expanded_name: str) -> list[str]:
    """The individual labels behind one KLayout net name.

    ``LayoutToNetlist`` names a net after **every** text label attached to
    it, comma-joined -- a chip-level ``VDD_CORE`` bus landing on a pad
    cell's own ``DVDD`` plate is named ``"DVDD,VDD_CORE"`` (issue #2171).
    """
    return [label.strip() for label in expanded_name.split(",") if label.strip()]


def _matched_nets(circuit: Any, entry: dict[str, str]) -> list[Any]:
    """Every extracted net one ``power_nets`` entry selects, ordered by
    cluster id so a given layout+spec always numbers islands the same way.

    ``match: "exact"`` compares the whole comma-joined ``expanded_name()``;
    the default ``match: "label"`` *additionally* matches any net carrying
    the requested name as one of its labels, which is what makes a spec
    written against design net names work on a pad-connected PDN.
    """
    name = entry["name"]
    by_label = entry["match"] == "label"
    matched = []
    for candidate in circuit.each_net():
        if candidate.cluster_id == 0:
            continue
        expanded = candidate.expanded_name()
        if expanded == name or (by_label and name in _net_labels(expanded)):
            matched.append(candidate)
    return sorted(matched, key=lambda candidate: candidate.cluster_id)


def _describe_observed_nets(circuit: Any, limit: int = 20) -> str:
    """The net names this layout actually carries, for a zero-match
    diagnostic (issue #2171: the old message pointed at the layer/datatype
    numbers even when the layers were right and only the *name* was off)."""
    observed = sorted(
        {
            candidate.expanded_name()
            for candidate in circuit.each_net()
            if candidate.cluster_id != 0 and candidate.name
        }
    )
    if not observed:
        return (
            "no net in this layout carries any label at all on the declared "
            "'stackup' 'label_layer' text layers"
        )
    shown = ", ".join(repr(name) for name in observed[:limit])
    if len(observed) > limit:
        shown += f", ... (+{len(observed) - limit} more)"
    return f"nets actually present: {shown}"


def _net_extent_um(
    l2n: kdb.LayoutToNetlist,
    net: Any,
    stackup: list[dict[str, Any]],
    layer_index: dict[str, int],
    dbu: float,
) -> tuple[float, float, float, float] | None:
    """``(x0, y0, x1, y1)`` -- the bounding box, in um, of this net cluster's
    own drawn geometry across every declared ``stackup`` layer, or ``None``
    when it has none.

    Computed independently of whether the island's resistor network could be
    built, so a pad or a ``current_model`` instance that geometrically lands
    on an *unsolved* island (issue #2190) can be recognised as belonging to
    it -- an unsolved island has zero nodes by construction, so it would
    otherwise never be found by the nearest-node search and the pad/instance
    would silently reattach to a different, electrically unrelated island of
    the same net."""
    total = None
    for entry in stackup:
        box = l2n.polygons_of_net(net, layer_index[entry["name"]]).bbox()
        if box.empty():
            continue
        total = box if total is None else total + box
    if total is None:
        return None
    return (total.left * dbu, total.bottom * dbu, total.right * dbu, total.top * dbu)


def _build_net_islands(
    l2n: kdb.LayoutToNetlist,
    matched: list[Any],
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    layer_index: dict[str, int],
    via_layer_index: dict[str, int],
    dbu: float,
    net_name: str,
    warnings: list[str],
    max_decomposition_cells: int,
) -> tuple[list[dict[str, Any]], dict[str, tuple[float, float, float, float]]]:
    """One ``networks[].islands`` list: every matched net cluster turned
    into its own node/edge network, or reported with an
    ``unsolved_reason`` when its geometry cannot be modelled exactly (issue
    #2171 -- never silently approximated in the non-conservative
    direction). Also returns each appended island's own geometric extent
    (``island_id`` -> bbox, um), used by ``_solve_ir_drop`` to scope pad/
    instance attachment to the physically correct island (issue #2190)."""
    islands: list[dict[str, Any]] = []
    extents: dict[str, tuple[float, float, float, float]] = {}
    for island_index, net in enumerate(matched):
        island_id = f"{net_name}#{island_index}"
        extent = _net_extent_um(l2n, net, stackup, layer_index, dbu)
        nodes, edges, unsolved_reason = _build_island_network(
            l2n,
            net,
            stackup,
            vias,
            layer_index,
            via_layer_index,
            dbu,
            net_name,
            island_id,
            warnings,
            max_decomposition_cells,
        )
        if unsolved_reason is not None:
            warnings.append(
                f"power net {net_name!r} island {island_id!r} is unsolved: "
                f"{unsolved_reason} -- no resistor model was emitted for it, "
                "rather than approximating it by a bounding box (which would "
                "understate resistance and overstate EM headroom)"
            )
            islands.append(
                {
                    "island_id": island_id,
                    "node_count": 0,
                    "edge_count": 0,
                    "unsolved_reason": unsolved_reason,
                    "nodes": [],
                    "edges": [],
                }
            )
            if extent is not None:
                extents[island_id] = extent
            continue
        if not nodes:
            warnings.append(
                f"power net {net_name!r} island {island_id!r} (net id "
                f"{net.cluster_id}) has a matching label but no geometry on "
                "the declared 'stackup' layers -- skipped"
            )
            continue
        islands.append(
            {
                "island_id": island_id,
                "node_count": len(nodes),
                "edge_count": len(edges),
                "unsolved_reason": None,
                "nodes": nodes,
                "edges": edges,
            }
        )
        if extent is not None:
            extents[island_id] = extent
    return islands, extents


def _extract_connectivity(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    devices: list[dict[str, Any]],
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
) -> tuple[kdb.LayoutToNetlist, dict[str, int], dict[str, int], list[dict[str, Any]]]:
    dbu = layout.dbu

    # Imported lazily, matching `load_layout`'s own lazy `klayout.db` import.
    import klayout.db as kdb

    l2n = kdb.LayoutToNetlist(top_cell.name, dbu)

    # `devices[]` (issue #2260): the declared device bodies, resolved once
    # and subtracted from their own role below -- so a drawn poly-resistor
    # or MiM-capacitor body breaks the net instead of becoming a low-
    # resistance path in the R network that the IR-drop and EM verdicts are
    # then computed against. `role_layers` (role name -> its declared
    # `(layer, datatype)`) is what lets `device_body_cuts` report the area
    # each declaration *actually* subtracted -- `marker ∩ that role's own
    # drawn region` -- rather than the marker layer's own area. Both are
    # empty (and so a no-op) whenever the spec declares no `devices`, which
    # is what keeps this feature byte-identical when unused.
    role_layers = conductor_role_layers(stackup, vias)
    device_cuts, devices_applied = device_body_cuts(
        layout, top_cell, devices, role_layers, verb="klt power"
    )

    layer_index: dict[str, int] = {}
    metal_regions: dict[str, Any] = {}
    for entry in stackup:
        metal_region = cut_device_bodies(
            _region(layout, top_cell, entry["layer"]), device_cuts.get(entry["name"])
        )
        metal_regions[entry["name"]] = metal_region
        layer_index[entry["name"]] = l2n.register(metal_region, entry["name"])
        l2n.connect(metal_region)
        if entry["label_layer"] is not None:
            label_texts = _texts(layout, top_cell, entry["label_layer"])
            l2n.register(label_texts, f"{entry['name']}_label")
            l2n.connect(metal_region, label_texts)

    via_layer_index: dict[str, int] = {}
    for via in vias:
        via_region = cut_device_bodies(
            _region(layout, top_cell, via["layer"]), device_cuts.get(via["name"])
        )
        via_layer_index[via["name"]] = l2n.register(via_region, via["name"])
        l2n.connect(via_region)
        layer_a, layer_b = via["between"]
        l2n.connect(metal_regions[layer_a], via_region)
        l2n.connect(via_region, metal_regions[layer_b])

    try:
        l2n.extract_netlist()
    except Exception as exc:  # KLayout raises a bare RuntimeError on internal failure
        raise PowerError(f"connectivity extraction failed: {exc}") from exc

    return l2n, layer_index, via_layer_index, devices_applied


def _extract_power_networks(
    file: str,
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    devices: list[dict[str, Any]],
    stackup: list[dict[str, Any]],
    vias: list[dict[str, Any]],
    power_net_entries: list[dict[str, str]],
    max_decomposition_cells: int,
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, tuple[float, float, float, float]]],
    list[dict[str, Any]],
    list[str],
]:
    l2n, layer_index, via_layer_index, devices_applied = _extract_connectivity(
        layout, top_cell, devices, stackup, vias
    )
    netlist = l2n.netlist()
    circuit = netlist.circuit_by_name(top_cell.name)
    if circuit is None:
        raise PowerError(
            f"no circuit named '{top_cell.name}' in the extracted connectivity graph"
        )

    warnings: list[str] = []
    networks: list[dict[str, Any]] = []
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]] = {}
    total_islands = 0

    for net_entry in power_net_entries:
        net_name = net_entry["name"]
        matched = _matched_nets(circuit, net_entry)
        if not matched:
            warnings.append(
                f"power net {net_name!r} matches no labelled net in this layout -- "
                f"{_describe_observed_nets(circuit)}; check 'power_nets' against "
                "the layout's own pin/label text (a 'power_nets' entry matches a "
                "net that *carries* that label, so 'VDD_CORE' matches a net named "
                "'DVDD,VDD_CORE'), and that at least one 'stackup' entry's "
                "'label_layer' actually carries it"
            )
            networks.append(
                {
                    "net": net_name,
                    "island_count": 0,
                    "node_count": 0,
                    "edge_count": 0,
                    "islands": [],
                }
            )
            continue

        islands, extents = _build_net_islands(
            l2n,
            matched,
            stackup,
            vias,
            layer_index,
            via_layer_index,
            layout.dbu,
            net_name,
            warnings,
            max_decomposition_cells,
        )
        net_extents[net_name] = extents
        total_islands += len(islands)
        networks.append(
            {
                "net": net_name,
                "island_count": len(islands),
                "node_count": sum(island["node_count"] for island in islands),
                "edge_count": sum(island["edge_count"] for island in islands),
                "islands": islands,
            }
        )

    if total_islands == 0:
        raise PowerError(
            "none of the requested 'power_nets' matched any geometry in "
            f"'{file}' against this spec's 'stackup' -- "
            f"{_describe_observed_nets(circuit)}; see the per-net explanation "
            "this run would have reported in 'warnings', and check the "
            "layer/datatype numbers against the layout's own resolved PDK "
            "layer map"
        )
    return networks, net_extents, devices_applied, warnings
