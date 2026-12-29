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

The same transform, run the other way round, feeds placement:
:func:`placement_bboxes_um` hands the ``rows[]``/``abutment[]`` pass each
group's *oriented* local bbox, the footprint ``compose()`` will actually
translate (issue #11844).
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from .gen_compose_base import orient_bbox_um, orient_port


def placement_bboxes_um(
    device_groups: list[dict[str, Any]], generated: dict[str, dict[str, Any]]
) -> dict[str, dict[str, float]]:
    """``{group id: bbox_um}`` the ``rows[]``/``abutment[]`` pass lays the
    groups out from: each group's ``klt gen`` ``bbox_um`` through its own
    ``orientation``, about the group's own origin (issue #11844).

    :func:`klayout_tools.gen_compose.compose` orients a block's metadata
    *before* ``offset_um`` translates it, so the edges a neighbour's offset
    has to respect are the oriented ones. Measured from the report's own
    un-oriented bbox instead, a successor was placed ``spacing_um`` past a
    right edge the placed block no longer had: a ``mirror_x`` block whose
    report runs ``-0.125..1.215`` lands at ``-1.215..0.125``, and the row
    overlapped it by ``0.09um``; a ``mirror_y``/``rotate_180`` one lost its
    bottom alignment by its whole height. Every orientation, quarter turns
    (issue #11831) included, goes through
    :func:`gen_compose_base.orient_bbox_um` -- the transform ``compose()``
    itself applies -- so this map and the composed instances cannot drift;
    ``"none"`` is the identity.
    """
    return {
        group["id"]: orient_bbox_um(
            generated[group["id"]]["bbox_um"], group.get("orientation", "none")
        )
        for group in device_groups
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
