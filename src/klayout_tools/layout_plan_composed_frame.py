"""The ``device_groups[]`` half of the ``klt layout-plan-execute`` response,
in composed-cell coordinates (issue #11244).

``gen_compose.compose()`` already reports each block's ``offset_um`` and
``bbox_um`` in the composed frame, but a group's own ``ports[]`` come from
its ``klt gen`` report, in the group's own cell. A caller driving its own
router therefore had to re-apply the block's ``orientation`` and
``offset_um`` itself before it could land a wire on a port named by
``nets[].pins[]``. :func:`composed_ports` applies exactly the transform
``compose()`` applies (orientation about the group's own origin, then the
offset), so every ``{block, port}`` resolves to a position from the
response alone.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from .gen_compose_base import QUARTER_TURN_ORIENTATIONS, orient_bbox_um, orient_port


def placement_bboxes_um(
    device_groups: list[dict[str, Any]], generated: dict[str, dict[str, Any]]
) -> dict[str, dict[str, float]]:
    """``{group id: bbox_um}`` that ``rows[]``/``abutment[]`` are laid out
    from, in each group's own frame.

    A ``rotate_90``/``rotate_270`` group (issue #11831) is laid out from its
    turned footprint, width and height swapped, as ``compose()`` will place
    it. The other orientations keep the ``klt gen`` report's own ``bbox_um``.
    """
    bboxes: dict[str, dict[str, float]] = {}
    for group in device_groups:
        bbox = generated[group["id"]]["bbox_um"]
        orientation = group.get("orientation", "none")
        if orientation in QUARTER_TURN_ORIENTATIONS:
            bbox = orient_bbox_um(bbox, orientation)
        bboxes[group["id"]] = bbox
    return bboxes


def composed_ports(
    ports: list[dict[str, Any]],
    orientation: str,
    offset_um: dict[str, float],
) -> list[dict[str, Any]]:
    """A ``klt gen`` report's ``ports[]`` moved into composed-cell
    coordinates.

    Each entry is :func:`gen_compose_base.orient_port` of the reported port
    -- position oriented about the group's own origin, ``direction_deg``
    remapped, every other field (``name``, ``layer``, ``width_um``, ...)
    copied unchanged -- with ``offset_um`` then added to its position. An
    entry reporting no ``{x_um, y_um}`` geometry, or not a JSON object at
    all, is passed through untouched, as every ``compose()`` reader of it
    does.
    """
    framed: list[dict[str, Any]] = []
    for port in ports:
        if not isinstance(port, dict):
            framed.append(port)
            continue
        entry = orient_port(port, orientation)
        if is_finite_number(entry.get("x_um")) and is_finite_number(entry.get("y_um")):
            entry["x_um"] = entry["x_um"] + offset_um["x"]
            entry["y_um"] = entry["y_um"] + offset_um["y"]
        framed.append(entry)
    return framed


def device_groups_response(
    device_groups: list[dict[str, Any]],
    generated: dict[str, dict[str, Any]],
    resolved_params_by_id: dict[str, dict[str, Any]],
    composed_blocks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """One response entry per ``device_groups[]`` request entry: Phase B's
    validated echo (``id``, ``generator``, ``devices``), the resolved ``klt
    gen`` ``params``, and the group's own ``compose()`` ``blocks[]`` entry's
    ``offset_um``/``bbox_um``, plus its generated ``ports[]`` through
    :func:`composed_ports`."""
    blocks_by_id = {block["id"]: block for block in composed_blocks}
    return [
        {
            "id": group["id"],
            "generator": group["generator"],
            "devices": group["devices"],
            "resolved_params": resolved_params_by_id[group["id"]],
            "offset_um": blocks_by_id[group["id"]]["offset_um"],
            "bbox_um": blocks_by_id[group["id"]]["bbox_um"],
            "ports": composed_ports(
                generated[group["id"]].get("ports") or [],
                blocks_by_id[group["id"]].get("orientation", "none"),
                blocks_by_id[group["id"]]["offset_um"],
            ),
        }
        for group in device_groups
    ]
