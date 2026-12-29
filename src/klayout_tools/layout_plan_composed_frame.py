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
    from, before translation.

    A plan with any ``rotate_90``/``rotate_270`` group (issue #11831) is laid
    out from every group's placed footprint, its ``klt gen`` bbox under its own
    ``orientation`` as ``compose()`` will place it: a constraint has two sides,
    so turning only one of them would misplace a flipped neighbour. A plan with
    no quarter turn keeps each report's own ``bbox_um``, so its placement is
    unchanged (issue #11844).
    """
    orientations = {g["id"]: g.get("orientation", "none") for g in device_groups}
    if QUARTER_TURN_ORIENTATIONS.isdisjoint(orientations.values()):
        return {group_id: generated[group_id]["bbox_um"] for group_id in orientations}
    return {
        group_id: orient_bbox_um(generated[group_id]["bbox_um"], orientation)
        for group_id, orientation in orientations.items()
    }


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
