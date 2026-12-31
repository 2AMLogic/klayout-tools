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
- **A refusal is explained** (issue #12072) by the set of groups those allowed
  pairs link: they are what the join could not tell apart.

The two engines name device classes their own way, so class and parameters
are compared within each extraction, never across them.

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from typing import Any

from .pex_merged_unmapped import leg_resistance

#: How a group leg's value was derived: the group's curated leg values on the
#: net and terminal, summed and divided evenly over its runset units.
EVEN_SHARE = "even_share"

#: Why the devices of a linked set stayed ``ambiguous_device``: more than one
#: group is an allowed partner; the two groups hold different unit counts; or
#: they pair, but could not move as a whole on the net and terminal.
MULTIPLE_PARTNER_GROUPS = "multiple_partner_groups"
GROUP_SIZE_MISMATCH = "group_size_mismatch"
GROUP_NOT_WHOLE = "group_not_whole"

#: Why a net could not check one device against another.
UNMATCHED_NET = "unmatched_net"
AMBIGUOUS_LABEL = "ambiguous_label"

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
    return [
        (groups[0], others[0])
        for groups, others in _linked_groups(curated, runset, allowed)
        if len(groups) == len(others) == 1 and len(groups[0]) == len(others[0]) > 1
    ]


def _linked_groups(
    curated: Mapping[str, Group],
    runset: Mapping[str, Group],
    allowed: Iterable[tuple[str, str]],
) -> list[tuple[list[Group], list[Group]]]:
    """``(curated groups, runset groups)`` for every set of groups the
    ``allowed`` device pairs link, directly or through one another."""
    links: dict[tuple[int, Group], set[tuple[int, Group]]] = defaultdict(set)
    for curated_device, runset_device in allowed:
        ours, theirs = (0, curated[curated_device]), (1, runset[runset_device])
        links[ours].add(theirs)
        links[theirs].add(ours)
    seen: set[tuple[int, Group]] = set()
    linked = []
    for start in sorted(links):
        if start in seen:
            continue
        seen.add(start)
        queue = [start]
        found: tuple[list[Group], list[Group]] = ([], [])
        while queue:
            node = queue.pop()
            found[node[0]].append(node[1])
            fresh = links[node] - seen
            seen |= fresh
            queue.extend(fresh)
        linked.append((sorted(found[0]), sorted(found[1])))
    return linked


def _cause(groups: Sequence[Group], others: Sequence[Group]) -> str:
    """Why a linked set of curated ``groups`` and runset ``others`` can leave a
    terminal ambiguous."""
    if len(groups) > 1 or len(others) > 1:
        return MULTIPLE_PARTNER_GROUPS
    if len(groups[0]) != len(others[0]):
        return GROUP_SIZE_MISMATCH
    return GROUP_NOT_WHOLE


def _unverified_nets(
    sides: Sequence[tuple[str, Sequence[Mapping[str, Any]], Cluster]],
    matched: Container[int],
) -> list[dict[str, Any]]:
    """The nets the join could not check these devices against each other on:
    a label it cannot resolve to one net, or -- on a terminal where one side's
    devices sit on different nets -- a curated net the correspondence left
    unmatched."""
    terminals: dict[str, set[tuple[str, str, int | None]]] = defaultdict(set)
    for side, devices, cluster in sides:
        for device in devices:
            for terminal, net in device["nets"].items():
                if net is not None:
                    found = cluster(device["name"], terminal, net)
                    terminals[terminal].add((side, net, found))
    unverified: set[tuple[str, str, int | None, str]] = set()
    for seen in terminals.values():
        # Devices all on one net could not be told apart by it anyway.
        differ = any(
            len({found for other, _, found in seen if other == side}) > 1
            for side, _, _ in sides
        )
        for side, net, found in seen:
            if found is None:
                unverified.add((side, net, None, AMBIGUOUS_LABEL))
            elif differ and side == "curated" and found not in matched:
                unverified.add((side, net, found, UNMATCHED_NET))
    return [
        {"side": side, "net": net, "cluster_id": found, "reason": reason}
        for side, net, found, reason in sorted(
            unverified, key=lambda item: (item[0], item[1], item[3], item[2] or 0)
        )
    ]


def explain_refusals(
    curated: Mapping[str, Group],
    runset: Mapping[str, Group],
    allowed: Iterable[tuple[str, str]],
    *,
    curated_side: tuple[Mapping[str, Mapping[str, Any]], Cluster],
    runset_side: tuple[Mapping[str, Mapping[str, Any]], Cluster],
    matched: Container[int],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """``({curated device: record}, {runset device: record})``: what the join
    could not tell each device apart from, for its ``ambiguous_device`` rows.
    A ``*_side`` is one extraction's ``{name: device}`` and its cluster
    lookup; ``matched`` holds the matched curated cluster ids."""
    explained: tuple[dict, dict] = ({}, {})
    for groups, others in _linked_groups(curated, runset, allowed):
        members = [
            [name for group in side for name in group] for side in (groups, others)
        ]
        record = {
            "cause": _cause(groups, others),
            "curated_groups": [list(group) for group in groups],
            "runset_groups": [list(group) for group in others],
            "unverified_nets": _unverified_nets(
                [
                    (label, [devices[name] for name in names], cluster)
                    for label, names, (devices, cluster) in zip(
                        ("curated", "runset"),
                        members,
                        (curated_side, runset_side),
                        strict=True,
                    )
                ],
                matched,
            ),
        }
        for names, by_device in zip(members, explained, strict=True):
            by_device.update(dict.fromkeys(names, record))
    return explained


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
