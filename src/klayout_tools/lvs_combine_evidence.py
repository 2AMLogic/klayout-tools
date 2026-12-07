"""Fold-lineage evidence on ``klt lvs`` findings (issue #9208).

:mod:`klayout_tools.lvs_combine_lineage` records which pre-combine devices
an ``options.combine_devices`` fold merged into each surviving device.
:func:`combine_evidence` turns that record into the ``details`` a finding
that names a folded device carries, so a committed report can be followed
back to the devices as drawn: the ids in ``device.layout`` /
``device.reference`` are post-combine.
"""

from __future__ import annotations

from typing import Any

from .extract_base import spice_safe_net_name
from .lvs_base import _PARAM_DISPLAY_NAMES
from .lvs_combine_lineage import DeviceKey, FoldLineage, Lineage


def device_key(device: Any) -> DeviceKey:
    """A KLayout ``Device`` in the lineage's own terms: ``(circuit, class,
    Device.expanded_name())``."""
    return (
        device.circuit().name,
        device.device_class().name,
        device.expanded_name(),
    )


def _fold_of(side_lineage: Lineage, device: Any) -> tuple[DeviceKey, ...] | None:
    if device is None:
        return None
    return side_lineage.get(device_key(device))


def _member(key: DeviceKey) -> dict[str, str]:
    return {
        "circuit": key[0],
        "class": key[1],
        "device": spice_safe_net_name(key[2]),
    }


def _parameters(device: Any) -> dict[str, float]:
    """The device's class parameters, spelled as ``property.name`` spells
    them (``w_um``/``l_um``, every other parameter lower-cased)."""
    return {
        _PARAM_DISPLAY_NAMES.get(
            definition.name, definition.name.lower()
        ): device.parameter(definition.id())
        for definition in device.device_class().parameter_definitions()
    }


def combine_evidence(
    lineage: FoldLineage | None, layout: Any, reference: Any
) -> dict[str, Any] | None:
    """``details`` for a finding that names layout device ``layout`` and/or
    reference device ``reference`` (either may be ``None``), or ``None``
    when neither is a fold.

    A finding involving a fold carries ``constituents`` -- each present
    side's pre-combine devices, the survivor first, as ``{"circuit",
    "class", "device"}`` -- and ``combined_parameters``, each present side's
    post-combine class parameters spelled as ``property.name`` spells them.
    A counterpart that did not fold is its own one-member list.
    """
    if not lineage:
        return None
    sides = (("layout", layout), ("reference", reference))
    folds = {side: _fold_of(lineage.sides[side], device) for side, device in sides}
    if all(fold is None for fold in folds.values()):
        return None
    constituents: dict[str, list[dict[str, str]]] = {}
    parameters: dict[str, dict[str, float]] = {}
    for side, device in sides:
        if device is None:
            continue
        members = folds[side] or (device_key(device),)
        constituents[side] = [_member(key) for key in members]
        parameters[side] = _parameters(device)
    return {"constituents": constituents, "combined_parameters": parameters}
