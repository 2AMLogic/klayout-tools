"""Device identity across a re-creation, for the fold lineage (issue #9208).

KLayout names a nameless device after its id (``$3``), and a new id comes with
a device re-created on another class
(``lvs_combine_ids._renew_conflicting_device_classes``,
``lvs_mos_options.split_layout_mos_flavours``) and with ``Netlist.assign()``
(it compacts the ids of the netlist a retry adopts). The netlist
``options.keep_extracted`` retained, written before any of them, then names the
device differently from the combine input the lineage is captured from and from
the netlist the comparer reads. :func:`carry_origin` records the earlier name on
a re-created device and :func:`stamp_origin` fixes it on every device of the
combine input; :func:`origin_of` / :func:`reported_key` read it back.
"""

from __future__ import annotations

from typing import Any

from .lvs_device_identity import carry_identity

#: ``NetlistObject`` property naming the device a re-created one stands for. It
#: outlives ``Netlist.dup()``, ``combine_devices()`` and ``Netlist.assign()``.
ORIGIN_PROPERTY = "klt:combine_origin"

#: ``(circuit name, device class name, device name)``: the class is part of the
#: key because KLayout's SPICE reader drops the element prefix, so ``M1`` and
#: ``R1`` of one circuit are both named ``1``.
DeviceKey = tuple[str, str, str]


def origin_of(device: Any) -> str:
    """The name ``device`` has in the netlist the combine started from."""
    return str(device.property(ORIGIN_PROPERTY) or device.expanded_name())


def reported_key(device: Any) -> DeviceKey:
    """``device`` as the lineage names it (see :func:`origin_of`)."""
    return (device.circuit().name, device.device_class().name, origin_of(device))


def stamp_origin(device: Any) -> str:
    """Fix ``device``'s current name as its origin (a no-op once it has one)
    and return it."""
    origin = origin_of(device)
    device.set_property(ORIGIN_PROPERTY, origin)
    return origin


def carry_origin(original: Any, replacement: Any) -> None:
    """Record that ``replacement`` re-creates ``original``; a second
    re-creation keeps the first one's name. What the original was in its input
    goes with it (issue #10568)."""
    replacement.set_property(ORIGIN_PROPERTY, origin_of(original))
    carry_identity(original, replacement)
