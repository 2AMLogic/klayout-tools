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

from .lvs_base import _PARAM_DISPLAY_NAMES
from .lvs_combine_lineage import FoldLineage, SideLineage
from .lvs_combine_origin import DeviceKey, reported_key


def _members(side: SideLineage, device: Any) -> tuple[DeviceKey, ...] | None:
    """The pre-combine devices ``device`` stands for, or ``None`` when that is
    not known: a fold is known from the lineage, an unfolded device only
    where its circuit's replay was verified (any other circuit may hide one)."""
    if device is None:
        return None
    key = reported_key(device)
    if key in side.folds:
        return side.folds[key]
    return (key,) if key[0] in side.verified else None


def _spelling(name: str) -> str:
    """KLayout's own device name -- not the net-name rewrite the display ids
    use, which maps ``FOO.BAR`` and ``FOO_BAR`` to one name -- with a leading
    ``$`` or ``\\`` backslash-escaped; one leading backslash off is the name."""
    return "\\" + name if name[:1] in ("$", "\\") else name


def _member(key: DeviceKey) -> dict[str, str]:
    return {"circuit": key[0], "class": key[1], "device": _spelling(key[2])}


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
    A counterpart that did not fold is its own one-member list, but only
    where its circuit was verified; a side whose circuit was not has no
    ``constituents`` entry rather than a guess.
    """
    if not lineage:
        return None
    sides = (("layout", layout), ("reference", reference))
    known = {side: _members(lineage.sides[side], device) for side, device in sides}
    if not any(members and len(members) > 1 for members in known.values()):
        return None
    constituents: dict[str, list[dict[str, str]]] = {}
    parameters: dict[str, dict[str, float]] = {}
    for side, device in sides:
        if device is None:
            continue
        members = known[side]
        if members is not None:
            constituents[side] = [_member(key) for key in members]
        parameters[side] = _parameters(device)
    return {"constituents": constituents, "combined_parameters": parameters}
