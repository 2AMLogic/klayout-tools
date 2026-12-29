"""Pair interchangeable parallel units as a group (issue #11908).

The terminal join (:mod:`klayout_tools.pex_merged_terminals`) takes a pairing
only when it is unique on both sides, so N parallel units -- same nets on
every terminal -- give N x N allowed pairs and none is taken. No evidence can
tell such units apart, and none is needed: this module pairs the *group* with
its counterpart and gives every unit the same share of the group's leg R.

- **Interchangeable** is decided inside one extraction: same device class,
  same parameters (junction geometry apart, which follows how a unit shares
  diffusion with its neighbours), same terminal set, and every terminal on the
  same identified net cluster. A terminal whose net cannot be identified (a
  dangling terminal, or a label drawn on several nets with no curated leg to
  name the cluster) leaves its device alone, never grouped. Agreement with
  the *other* extraction is no test of this: it skips unmatched nets.
- **A group pairs** with a group of the other extraction only when the join's
  allowed pairs, taken over every matched net at once, connect the two to each
  other and to nothing else, and both hold the same number of units.

The two engines name device classes their own way, so class and parameters
are compared within each extraction, never across them.

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .pex_merged_unmapped import leg_resistance

#: How a group leg's value was derived: the group's curated leg values on the
#: net and terminal, summed and divided evenly over its runset units.
EVEN_SHARE = "even_share"

#: Device parameters that describe a unit's surroundings, not which device it
#: is: an end unit and an inner unit of one array differ in these alone.
_JUNCTION_PARAMS = frozenset({"as_um2", "ad_um2", "ps_um", "pd_um"})

#: ``(device name, terminal key, net name) -> net cluster``, ``None`` when the
#: net cannot be identified.
Cluster = Callable[[str, str, str], "int | None"]

#: A group: the sorted names of its devices.
Group = tuple[str, ...]


def _signature(device: Mapping[str, Any], cluster: Cluster) -> tuple[Any, ...] | None:
    """What two units must share to be interchangeable, or ``None`` when a
    terminal's net cannot be identified."""
    nets = []
    for terminal, net in device["nets"].items():
        found = None if net is None else cluster(device["name"], terminal, net)
        if found is None:
            return None
        nets.append((terminal, found))
    params = sorted(
        (key, f"{value:.9g}")
        for key, value in (device.get("params") or {}).items()
        if key not in _JUNCTION_PARAMS
    )
    return (device["class"], device.get("feed"), tuple(sorted(nets)), tuple(params))


def group_devices(
    devices: Iterable[Mapping[str, Any]], cluster: Cluster
) -> dict[str, Group]:
    """``{device name: its group}`` over one extraction's ``devices[]``."""
    members: dict[Any, list[str]] = defaultdict(list)
    for device in devices:
        signature = _signature(device, cluster)
        # A device with no signature is keyed by its own name: a group of one.
        members[signature or device["name"]].append(device["name"])
    return {
        name: group
        for group in (tuple(sorted(names)) for names in members.values())
        for name in group
    }


def pair_groups(
    curated: Mapping[str, Group],
    runset: Mapping[str, Group],
    allowed: Iterable[tuple[str, str]],
) -> list[tuple[Group, Group]]:
    """The ``(curated group, runset group)`` pairings of two or more units
    that the ``allowed`` ``(curated device, runset device)`` pairs -- over
    every matched net -- connect to each other and to nothing else. Groups of
    one are the join's own unique pairing and are not listed."""
    forward: dict[Group, set[Group]] = defaultdict(set)
    back: dict[Group, set[Group]] = defaultdict(set)
    for curated_device, runset_device in allowed:
        forward[curated[curated_device]].add(runset[runset_device])
        back[runset[runset_device]].add(curated[curated_device])
    return sorted(
        (group, other)
        for group, others in forward.items()
        if len(others) == 1
        for other in others
        if len(back[other]) == 1 and len(group) == len(other) > 1
    )


def group_shares(
    pairings: Sequence[tuple[Group, Group]],
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
) -> list[tuple[int, tuple[str, str], float, dict[str, Any]]]:
    """``(curated index, runset terminal, resistance, group record)`` for every
    leg one net's paired groups take.

    A group moves on a terminal only as a whole: every curated unit must have a
    star leg with resistance there and every runset unit a terminal on the net.
    Units are lined up in device-name order, the same on every net; the curated
    unit only names the leg slot, since every unit gets the even share.
    """
    slot_of = {
        (terminal["device"], terminal["terminal"].lower()): (index, ohm)
        for index, terminal in curated_terms
        if (ohm := leg_resistance(terminal)) > 0.0
    }
    present = set(runset_terminals)
    keys = sorted({terminal for _, terminal in runset_terminals})
    legs: list[tuple[int, tuple[str, str], float, dict[str, Any]]] = []
    for curated_group, runset_group in pairings:
        for key in keys:
            # A group is in device-name order, so both lists line up by it.
            slots = [
                slot_of[name, key] for name in curated_group if (name, key) in slot_of
            ]
            units = [(name, key) for name in runset_group if (name, key) in present]
            if not len(slots) == len(units) == len(runset_group):
                continue
            total = math.fsum(ohm for _, ohm in slots)
            record = {
                "resistance_rule": EVEN_SHARE,
                "resistance_ohm": total,
                "curated_devices": list(curated_group),
                "runset_devices": list(runset_group),
            }
            legs.extend(
                (index, unit, total / len(units), record)
                for (index, _), unit in zip(slots, units, strict=True)
            )
    return legs
