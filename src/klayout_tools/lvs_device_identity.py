"""What each compared device was in its input, carried on the device itself.

``device_correspondence[]`` (issue #10568) names the devices the comparer
paired by what a caller can look up: the SPICE card of a netlist input, the
``klt extract`` device of a layout. Between the read and the compare a device
is renamed by ``options.flatten_*``, re-created on another class
(:mod:`~klayout_tools.lvs_combine_origin`) or deleted by a fold, so that
identity is stored as a ``NetlistObject`` property: KLayout keeps properties
across ``flatten()``, ``combine_devices()`` (the survivor's own), ``dup()``
and ``assign()``.

* :data:`SOURCE_PROPERTY` -- the device as read or extracted, set by
  :func:`stamp_read_devices` / :func:`stamp_extracted_devices`.
* :data:`MEMBERS_PROPERTY` -- on a fold's survivor, the devices it stands for,
  set by :func:`record_fold_members` where the fold's replay was verified;
  ``False`` where a fold happened whose membership is not known.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .netlist_card_log import CardLog, CardSources

SOURCE_PROPERTY = "klt:device_source"
MEMBERS_PROPERTY = "klt:device_members"

#: The parameter set KLayout appends to the circuit of a parametrized subckt.
_PARAMETER_SET = re.compile(r"\([^()]*=[^()]*\)$")


def _subckt_of(circuit_name: str) -> str:
    """The ``.subckt`` a circuit was read from: KLayout names one circuit per
    parameter set of a parametrized subcircuit, e.g. ``LEAF(W=2U)``."""
    return _PARAMETER_SET.sub("", circuit_name)


def _source_instance(
    circuit_name: str, card: str, card_sources: CardSources | None
) -> str | None:
    """The card name the netlist *file* has for the card ``card`` the reader
    saw: ``card`` itself without a conversion, else what the conversion
    emitted it from. ``None`` when a converted netlist has no record of it."""
    if card_sources is None:
        return card
    return card_sources.get(
        (_subckt_of(circuit_name), card), card_sources.get(("", card))
    )


def stamp_read_devices(
    netlist: Any, cards: CardLog, card_sources: CardSources | None = None
) -> None:
    """Record on every device of a netlist read from SPICE the card it is.

    KLayout drops the element letter of a card (``M1`` and ``R1`` are both
    ``1``), so the letter comes from ``cards``, walked beside the devices of
    each circuit: both are in read order. ``card_sources`` is the conversion's
    record (``None`` when the file was read as written)."""
    by_circuit: dict[str, list[tuple[str, str]]] = {}
    for circuit_name, letter, name in cards:
        by_circuit.setdefault(circuit_name, []).append((letter, name))
    for circuit in netlist.each_circuit():
        remaining = iter(by_circuit.get(circuit.name, ()))
        for device in circuit.each_device():
            card = next((a + b for a, b in remaining if b == device.name), None)
            instance = (
                _source_instance(circuit.name, card, card_sources) if card else None
            )
            _stamp(device, _subckt_of(circuit.name), instance=instance)


def stamp_extracted_devices(
    netlist: Any,
    top_cell: str,
    instance_paths: Mapping[int, Sequence[Mapping[str, Any]]],
) -> None:
    """Record on every device of an inline extraction where it is drawn.

    ``instance_paths`` is the extraction's own ``Device.id()`` -> GDS instance
    path map, which ``klt extract`` reports as ``devices[].instance_path``. It
    covers the top circuit; a device of a child circuit (a FinFET extraction
    keeps the cell hierarchy) stands for every placement of that cell, so it
    gets the cell and a position in it but no path."""
    for circuit in netlist.each_circuit():
        is_top = circuit.name == top_cell
        for device in circuit.each_device():
            path = (
                [dict(level) for level in instance_paths.get(device.id(), ())]
                if is_top
                else None
            )
            position = device.trans.disp
            placement = {
                "cell": path[-1]["cell"] if path else circuit.name,
                "instance_path": path,
                "x_um": round(position.x, 6),
                "y_um": round(position.y, 6),
            }
            _stamp(device, circuit.name, placement=placement)


def _stamp(
    device: Any,
    source_circuit: str,
    *,
    instance: str | None = None,
    placement: dict[str, Any] | None = None,
) -> None:
    device.set_property(
        SOURCE_PROPERTY,
        {
            "class": device.device_class().name,
            "source": {
                "circuit": source_circuit,
                "device": device.expanded_name(),
                "instance": instance,
            },
            "placement": placement,
        },
    )


def carry_identity(original: Any, replacement: Any) -> None:
    """Hand ``original``'s recorded identity to the device re-creating it."""
    for key in (SOURCE_PROPERTY, MEMBERS_PROPERTY):
        value = device_property(original, key)
        if value is not None:
            replacement.set_property(key, value)


def device_property(device: Any, key: str) -> Any:
    """``device.property(key)``; ``None`` for a stand-in without properties."""
    reader = getattr(device, "property", None)
    return reader(key) if callable(reader) else None


def device_name(device: Any) -> str:
    """The name of ``device`` in the compared netlist, before any fold.

    A device read from SPICE keeps its name through a re-creation, and
    ``options.flatten_*`` prefixes it with the instances above it (``1.1B``).
    A nameless (extracted) device is named after an id that a re-creation
    changes, so its name is the one recorded at extraction."""
    if device.name:
        return str(device.name)
    recorded = device_property(device, SOURCE_PROPERTY)
    return str(recorded["source"]["device"] if recorded else device.expanded_name())


def device_members(device: Any) -> list[dict[str, Any]] | None:
    """The input devices ``device`` stands for, sorted by name: itself alone
    unless a fold recorded more, ``None`` when a fold's membership is unknown."""
    folded = device_property(device, MEMBERS_PROPERTY)
    if folded is False:
        return None
    name = device_name(device)
    if folded is None:
        recorded = device_property(device, SOURCE_PROPERTY) or {
            "class": device.device_class().name,
            "source": {
                "circuit": device.circuit().name,
                "device": device.expanded_name(),
                "instance": None,
            },
            "placement": None,
        }
        return [{"name": name, **recorded}]
    # A fold inside a subcircuit that was flattened afterwards: the survivor
    # got the instance prefix, the names recorded with the fold did not.
    survivor = folded["survivor"]
    prefix = name[: -len(survivor)] if name.endswith("." + survivor) else ""
    return [{**member, "name": prefix + member["name"]} for member in folded["members"]]


def record_fold_members(
    fold_input: Mapping[str, Any], combined: Any, verified: frozenset[str]
) -> None:
    """Record on each survivor of a fold the devices folded into it, read off
    ``fold_input``, the :mod:`~klayout_tools.lvs_combine_lineage` states the
    fold was replayed on. In a circuit whose replay was not ``verified`` any
    device may hide a fold, unless KLayout removed none."""
    for circuit in combined.each_circuit():
        state = fold_input.get(circuit.name)
        if state is None:
            continue
        if circuit.name in verified:
            survivors = {d.id: d for d in state.devices if d.alive and d.absorbed}
            for device in circuit.each_device():
                survivor = survivors.get(device.id())
                if survivor is not None:
                    groups = [entry.members for entry in (survivor, *survivor.absorbed)]
                    _record_members(device, groups)
        elif sum(1 for _ in circuit.each_device()) != len(state.devices):
            forget_members(circuit)


def _record_members(
    survivor: Any, groups: Sequence[list[dict[str, Any]] | None]
) -> None:
    """One unknown group makes the whole membership unknown."""
    if any(group is None for group in groups):
        survivor.set_property(MEMBERS_PROPERTY, False)
        return
    members = [member for group in groups for member in group or ()]
    members.sort(key=_member_order)
    survivor.set_property(
        MEMBERS_PROPERTY, {"survivor": device_name(survivor), "members": members}
    )


def _member_order(member: Mapping[str, Any]) -> tuple[str, str]:
    return member["name"], member["source"]["circuit"]


def forget_members(circuit: Any) -> None:
    """Mark every device of ``circuit`` as one that may hide an unknown fold."""
    for device in circuit.each_device():
        device.set_property(MEMBERS_PROPERTY, False)
