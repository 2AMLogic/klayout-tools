"""Drop extracted devices inside pattern-matched cells while preserving wiring
(issue #9874).

Split out of ``extract.py`` so the per-file size ratchet holds. Imports only
from ``decks`` and ``extract_abstract``, never from ``extract``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

from .decks import ExtractionDeck
from .extract_abstract import _abstract_cell_mask_layers, collect_abstract_instances

if TYPE_CHECKING:
    import klayout.db as kdb


def _local_device_layers(deck: ExtractionDeck) -> set[tuple[int, int]]:
    """Device-forming layers excluding well/implant overhang layers.

    Excludes routing/labels (via ``_abstract_cell_mask_layers``) plus field
    and implant layers (``nwell``, ``substrate_isolation``, ``tap_nplus``,
    ``tap_pplus``, ``tap_nplus_complement``) that routinely overhang cell
    boundaries into neighboring cells.
    """
    overhang = {
        layer
        for layer in (
            deck.nwell,
            deck.substrate_isolation,
            deck.tap_nplus,
            deck.tap_pplus,
            getattr(deck, "tap_nplus_complement", None),
        )
        if layer is not None
    }
    return _abstract_cell_mask_layers(deck) - overhang


def _cell_local_device_boxes(
    layout: kdb.Layout, cell: kdb.Cell, dev_layers: set[tuple[int, int]]
) -> kdb.Region:
    """Per-polygon bounding boxes of a matched cell's own device-layer shapes.

    Using each merged polygon's bounding box handles non-convex (L/U/ring)
    recognition shapes whose center ``device.trans.disp`` lies outside the
    polygon itself without swallowing unrelated cells inside a hollow frame.
    """
    import klayout.db as kdb

    region = kdb.Region()
    for layer in dev_layers:
        layer_index = layout.find_layer(*layer)
        if layer_index is not None:
            region += kdb.Region(cell.begin_shapes_rec(layer_index))
    if region.is_empty():
        return region
    boxes = kdb.Region()
    for poly in region.merged().each():
        boxes.insert(poly.bbox())
    return boxes


def _cell_top_region(
    local_boxes: kdb.Region, transforms: list[kdb.ICplxTrans]
) -> kdb.Region:
    import klayout.db as kdb

    region = kdb.Region()
    for trans in transforms:
        region += local_boxes.transformed(trans)
    return region


def _drop_devices_for_cells(
    layout: kdb.Layout,
    deck: ExtractionDeck,
    top_circuit: kdb.Circuit,
    ordered_cells: list[int],
    by_cell: dict[int, list[kdb.ICplxTrans]],
) -> dict[int, int]:
    import klayout.db as kdb

    dropped_by_cell: dict[int, int] = dict.fromkeys(ordered_cells, 0)
    dbu = layout.dbu
    remaining: dict[int, tuple[kdb.Device, tuple[int, int]]] = {
        device.id(): (
            device,
            (round(device.trans.disp.x / dbu), round(device.trans.disp.y / dbu)),
        )
        for device in top_circuit.each_device()
    }
    if not remaining:
        return dropped_by_cell

    dev_layers = _local_device_layers(deck)
    to_remove: list[kdb.Device] = []
    for cell_index in ordered_cells:
        if not remaining:
            break
        local_boxes = _cell_local_device_boxes(
            layout, layout.cell(cell_index), dev_layers
        )
        if local_boxes.is_empty():
            continue
        dev_reg = kdb.Region()
        dev_reg.merged_semantics = False
        for _, (px, py) in remaining.values():
            dev_reg.insert(kdb.Box(px, py, px + 1, py + 1))
        hits = dev_reg.interacting(_cell_top_region(local_boxes, by_cell[cell_index]))
        if hits.is_empty():
            continue
        hit_coords = {(poly.bbox().left, poly.bbox().bottom) for poly in hits.each()}
        matched_ids = [
            dev_id for dev_id, (_, coord) in remaining.items() if coord in hit_coords
        ]
        for dev_id in matched_ids:
            device, _ = remaining.pop(dev_id)
            to_remove.append(device)
        dropped_by_cell[cell_index] = len(matched_ids)

    for device in to_remove:
        top_circuit.remove_device(device)
    return dropped_by_cell


def drop_ignored_cell_devices(
    layout: kdb.Layout,
    top_cell: kdb.Cell,
    deck: ExtractionDeck,
    top_circuit: kdb.Circuit | None,
    patterns: tuple[str, ...],
    ignored_device_cells_out: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Remove devices whose recognition center falls inside a pattern-matched
    cell's device-layer geometry, preserving all wiring, rails, and wells.

    Runs immediately after ``l2n.extract_netlist()`` and before pin promotion /
    purge, so internal nets that only connected to dropped devices are cleaned
    up automatically while shorts inside matched cells remain intact.
    """
    if not patterns:
        return []

    matched_instances = collect_abstract_instances(layout, top_cell, patterns)
    if not matched_instances:
        return []

    by_cell: dict[int, list[kdb.ICplxTrans]] = defaultdict(list)
    for cell_index, trans in matched_instances:
        by_cell[cell_index].append(trans)

    ordered_cells = sorted(by_cell, key=lambda ci: layout.cell(ci).name)
    dropped_by_cell = (
        _drop_devices_for_cells(layout, deck, top_circuit, ordered_cells, by_cell)
        if top_circuit is not None
        else dict.fromkeys(ordered_cells, 0)
    )

    report = [
        {
            "cell": layout.cell(cell_index).name,
            "instance_count": len(by_cell[cell_index]),
            "devices_dropped": dropped_by_cell[cell_index],
        }
        for cell_index in ordered_cells
    ]
    if ignored_device_cells_out is not None:
        ignored_device_cells_out.extend(report)
    return report
