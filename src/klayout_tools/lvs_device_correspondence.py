"""``device_correspondence[]`` construction for ``klt lvs`` (issue #10568).

The device counterpart of :mod:`~klayout_tools.lvs_net_correspondence`: one
row per device pair the comparer matched, each side naming the input devices
the compared one stands for. Nothing is matched here -- the pairs are the
comparer's own ``match_devices`` events and the members are what each device
carries (:mod:`~klayout_tools.lvs_device_identity`).
"""

from __future__ import annotations

from typing import Any

from .lvs_device_identity import device_members, device_name

Side = dict[str, Any]


def _side(device: Any) -> Side:
    return {
        "circuit": device.circuit().name,
        "class": device.device_class().name,
        "name": device_name(device),
        "members": device_members(device),
    }


def _side_order(side: Side) -> tuple[str, str, str]:
    return (side["circuit"], side["name"], side["class"])


def build_device_correspondence(logger: Any) -> list[dict[str, Side]]:
    """The report's ``device_correspondence[]``: one row per matched pair, so
    ``len(rows) == counts.devices.matched``, sorted by the reference device
    and then the layout device, each by ``(circuit, name, class)`` -- the
    class because one circuit's ``M1`` and ``R1`` are both named ``1``."""
    rows = [
        {"reference": _side(reference), "layout": _side(layout)}
        for layout, reference in logger.device_matches
    ]
    return sorted(
        rows,
        key=lambda row: (_side_order(row["reference"]), _side_order(row["layout"])),
    )
