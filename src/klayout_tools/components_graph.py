"""Build the per-cell LayoutToNetlist graph and describe its connected geometry."""

from __future__ import annotations

from typing import Any

from ._layout import region as _region
from ._layout import texts as _texts
from .components_probe import probe_hits

#: Floating-point-noise cleanup applied to every micrometre value this module
#: reports -- same precision ``extract.py``'s ``black_box_regions`` uses.
_PRECISION_UM = 6


def _qualified_region(layout: Any, cell: Any, spec: dict[str, Any]) -> Any:
    """The spec's layer region after its optional ``and`` then ``not`` booleans.

    Plain boolean (not ``interacting``): a shape straddling a qualifier
    layer's edge is split, so only the overlapping/non-overlapping part
    survives. A qualifier layer absent from the layout is an empty region
    (``and`` then empties the entry, ``not`` is a no-op).
    """
    region = _region(layout, cell, spec["layer"])
    for key in ("and", "not"):
        layers = spec.get(key)
        if layers is None:
            continue
        mask = _region(layout, cell, layers[0])
        for layer in layers[1:]:
            mask = mask + _region(layout, cell, layer)
        mask = mask.merged()
        region = region & mask if key == "and" else region - mask
    return region


def _clipped_regions(
    kdb: Any,
    layout: Any,
    cell: Any,
    specs: list[dict[str, Any]],
    clip_box: Any | None,
) -> dict[str, Any]:
    regions = {}
    for spec in specs:
        region = _qualified_region(layout, cell, spec)
        if clip_box is not None:
            region &= kdb.Region(clip_box)
        regions[spec["name"]] = region
    return regions


def _clipped_label_texts(
    kdb: Any,
    layout: Any,
    cell: Any,
    specs: list[dict[str, Any]],
    clip_box: Any | None,
) -> dict[str, Any]:
    label_texts = {}
    for spec in specs:
        texts = _texts(layout, cell, spec["layer"])
        if clip_box is not None:
            texts = texts.interacting(kdb.Region(clip_box))
        label_texts[spec["name"]] = texts
    return label_texts


def _register_same_layer(
    l2n: Any,
    conductor_regions: dict[str, Any],
    via_regions: dict[str, Any],
) -> tuple[dict[str, int], dict[str, int]]:
    """Register both kinds before connecting the touching shapes on each layer."""

    def register(regions: dict[str, Any]) -> dict[str, int]:
        return {name: l2n.register(region, name) for name, region in regions.items()}

    conductor_index = register(conductor_regions)
    via_index = register(via_regions)
    for regions in (conductor_regions, via_regions):
        for region in regions.values():
            l2n.connect(region)
    return conductor_index, via_index


def components_for_cell(
    kdb: Any,
    layout: Any,
    cell: Any,
    conductor_specs: list[dict[str, Any]],
    via_specs: list[dict[str, Any]],
    label_specs: list[dict[str, Any]],
    clip_box: Any | None,
    dbu: float,
    probe_specs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, tuple[str, int] | None]]:
    """Compute every connected component for one top ``cell``, plus each
    probe's hit as ``{probe name: (cell name, cluster id) | None}``.

    The probes are answered on this very ``LayoutToNetlist`` -- the same
    post-qualifier, post-clip region objects that were ``register()``ed and
    ``connect()``ed, which is what ``probe_net`` requires -- so a hit's
    cluster id is one of the clusters the components below are built from.
    Every region here is flattened (``_layout.region`` uses
    ``begin_shapes_rec``), so the graph is a single circuit named after
    ``cell`` and a point inside an instanced child cell resolves in the top
    cell's frame like any other."""
    conductor_regions = _clipped_regions(kdb, layout, cell, conductor_specs, clip_box)
    via_regions = _clipped_regions(kdb, layout, cell, via_specs, clip_box)
    label_texts = _clipped_label_texts(kdb, layout, cell, label_specs, clip_box)

    l2n = kdb.LayoutToNetlist(cell.name, dbu)
    conductor_index, via_index = _register_same_layer(
        l2n, conductor_regions, via_regions
    )

    # Via-mediated joins only -- never a direct conductor<->conductor
    # connect(), so bare XY overlap between un-via'd conductors is never
    # treated as a connection.
    for spec in via_specs:
        conductor_a, conductor_b = spec["between"]
        via_region = via_regions[spec["name"]]
        l2n.connect(conductor_regions[conductor_a], via_region)
        l2n.connect(via_region, conductor_regions[conductor_b])

    # No `extract_devices()` call (nothing here recognises a device) and no
    # `Netlist.purge()` call afterwards -- every connected cluster, including
    # an isolated island with no via/label, survives as its own net below.
    l2n.extract_netlist()
    netlist = l2n.netlist()
    circuit = netlist.circuit_by_name(cell.name)
    hits = probe_hits(
        kdb,
        l2n,
        conductor_regions,
        probe_specs,
        cell.name,
        dbu,
        graph_empty=circuit is None,
    )
    if circuit is None:
        return [], hits

    components: list[dict[str, Any]] = []
    for net in circuit.each_net():
        component = _describe_net(
            kdb,
            net,
            l2n,
            cell.name,
            conductor_specs,
            conductor_index,
            via_specs,
            via_index,
            label_specs,
            label_texts,
            clip_box,
            dbu,
        )
        if component is not None:
            components.append(component)
    return components, hits


def _net_layer_entries(
    net: Any,
    l2n: Any,
    specs: list[dict[str, Any]],
    layer_index: dict[str, int],
    total_region: Any,
    dbu: float,
) -> list[dict[str, Any]]:
    """Summarize occupied layers in order and add their shapes to the net region."""
    entries: list[dict[str, Any]] = []
    for spec in specs:
        region = l2n.polygons_of_net(net, layer_index[spec["name"]])
        shape_count = region.count()
        if shape_count == 0:
            continue
        total_region += region
        entries.append(
            {
                "name": spec["name"],
                "layer": list(spec["layer"]),
                "shape_count": shape_count,
                "area_um2": round(region.area() * dbu * dbu, _PRECISION_UM),
            }
        )
    return entries


def _describe_net(
    kdb: Any,
    net: Any,
    l2n: Any,
    cell_name: str,
    conductor_specs: list[dict[str, Any]],
    conductor_index: dict[str, int],
    via_specs: list[dict[str, Any]],
    via_index: dict[str, int],
    label_specs: list[dict[str, Any]],
    label_texts: dict[str, Any],
    clip_box: Any | None,
    dbu: float,
) -> dict[str, Any] | None:
    """Build one component entry for ``net``, or ``None`` if it carries no
    geometry at all (can happen for a net KLayout creates with zero shapes)."""
    total_region = kdb.Region()

    conductors_present = _net_layer_entries(
        net, l2n, conductor_specs, conductor_index, total_region, dbu
    )
    vias_present = _net_layer_entries(net, l2n, via_specs, via_index, total_region, dbu)

    if total_region.is_empty():
        return None

    # Each label layer is scoped to its own declared `conductor` (issue
    # #1579): only that conductor's shapes in this net are tested against the
    # label's texts, so a text sitting on a lower conductor's pin/label layer
    # is never pulled into a different, upper-layer component that merely
    # crosses over it in XY with no via joining them. A label layer with no
    # declared `conductor` keeps the original any-layer behaviour, matching
    # against every conductor/via region present in this component.
    labels: set[str] = set()
    for spec in label_specs:
        texts = label_texts[spec["name"]]
        conductor_name = spec["conductor"]
        if conductor_name is not None:
            scope_region = l2n.polygons_of_net(net, conductor_index[conductor_name])
        else:
            scope_region = total_region
        for text in texts.interacting(scope_region).each():
            labels.add(text.string)

    box = total_region.bbox()
    touches_crop_boundary = False
    if clip_box is not None:
        touches_crop_boundary = (
            box.left == clip_box.left
            or box.right == clip_box.right
            or box.bottom == clip_box.bottom
            or box.top == clip_box.top
        )

    return {
        "id": "",  # assigned after the deterministic sort in the caller
        "cell": cell_name,
        "bbox_um": {
            "left": round(box.left * dbu, _PRECISION_UM),
            "bottom": round(box.bottom * dbu, _PRECISION_UM),
            "right": round(box.right * dbu, _PRECISION_UM),
            "top": round(box.top * dbu, _PRECISION_UM),
        },
        "conductors": conductors_present,
        "vias": vias_present,
        "labels": sorted(labels),
        "touches_crop_boundary": touches_crop_boundary,
        # Private, stripped by the caller once `id` exists: the only handle a
        # `--probe` hit has on this component before the deterministic sort.
        "_cluster_id": (cell_name, net.cluster_id),
    }
