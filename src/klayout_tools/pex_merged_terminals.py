"""Which runset device terminals the merged leg's series R reaches (issue #11528).

The net correspondence (:mod:`klayout_tools.pex_net_correspondence`) joins the
two engines' *nets*. This module joins the *device terminals* on a matched
net, so the curated leg's per-terminal star can be written onto the runset
devices: a mapped terminal moves to its own leg node with the curated star's
leg resistance back to the net's hub, which puts extracted R into a signal
path. Before this join the writer left every terminal on the net's node and
hung the capacitors behind one side-branch R, so no extracted resistance sat
between two terminals.

The join is by evidence, never by name or order alone. A curated
``(device, terminal)`` pairs with a runset ``(device, terminal)`` only when

- both terminals carry the same terminal name,
- the two devices declare the same terminal set, and
- every other terminal of the curated device that lies on a *matched* net
  finds the runset device's same terminal on the matched runset net -- the
  net correspondence is the evidence, a disagreement on any matched net is a
  refusal; a terminal on a net the correspondence left unmatched, or on an
  ambiguous curated label, verifies nothing and contradicts nothing.

A pairing is used only when it is unique on both sides -- or, for parallel
units nothing can tell apart, when their whole group pairs uniquely with a
group of the same size, each unit then taking an even share of the group's leg
R (:mod:`klayout_tools.pex_merged_groups`, issue #11908). Everything else is
reported as unmapped (an ambiguous one with the devices it could not be told
from, issue #12072) and keeps its place on the hub: the device stays
connected (no floating node), and the leg resistance the curated star gave
its counterpart is simply not written (``unwritten_resistance_ohm``).

A net with no mappable terminal at all gets one of two forms (issue
#12071). The default ``shielding`` writes the net's whole R between its node
and a fresh hub holding the capacitors: no signal crosses it at DC, but in
AC and transient analysis the capacitors' current does. For a capacitance to
AC ground, above 1 / (2 pi R C) the R screens it and the net loads its driver
as R rather than as C; coupled loading also depends on the other end.
``unwritten`` leaves the R out and hangs the capacitors on the net's own node
instead.

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .pex_merged_groups import (
    Group,
    explain_refusals,
    group_devices,
    group_shares,
    pair_groups,
)
from .pex_merged_unmapped import curated_rows, leg_resistance, runset_rows

#: The merged leg puts R in a signal path: every mapped terminal sits on its
#: own leg node, one series resistor per leg.
STAR = "star"
#: No terminal could be mapped: the net's R sits between the node holding
#: every terminal and the hub holding the capacitors, as before #11528.
SHIELDING = "shielding"
#: No terminal could be mapped and the caller asked for the R to be left out
#: (issue #12071): the capacitors hang on the net's own node and the netlist
#: carries no series R for the net. The ``shielding`` branch screens the
#: net's capacitance in AC and transient analysis; this form does not.
UNWRITTEN = "unwritten"
#: The curated net carries no series resistance.
NO_RESISTANCE = "none"


@dataclass
class Leg:
    """One runset device terminal moved onto its own node, with the curated
    star's own leg resistance. ``index`` is the terminal's position in the
    curated net's ``terminals[]``, which the leg node is named after;
    ``node`` is filled in by the writer. ``group`` is set on a leg paired as
    one of a group of interchangeable units: the resistance is then the
    group's even share, and the curated device only names the leg slot."""

    device: str
    terminal: str
    index: int
    curated_device: str
    curated_terminal: str
    resistance_ohm: float
    node: str = ""
    group: dict[str, Any] | None = None


@dataclass
class NetResistance:
    """What the merged writer does with one matched net's series R."""

    runset: str
    runset_cluster_id: int
    curated: str
    cluster_id: int
    resistance_ohm: float
    legs: list[Leg] = field(default_factory=list)
    unmapped: list[dict[str, Any]] = field(default_factory=list)
    hub: str = ""
    topology: str = NO_RESISTANCE

    @property
    def written_resistance_ohm(self) -> float:
        """The series R the netlist carries for this net."""
        if self.topology == SHIELDING:
            return self.resistance_ohm
        if self.topology == UNWRITTEN:
            return 0.0
        return sum(leg.resistance_ohm for leg in self.legs)

    @property
    def unwritten_resistance_ohm(self) -> float:
        """The curated star's leg R left out: the legs of unmapped curated
        terminals, the net's whole R under ``unwritten`` (the shielding form
        writes it instead)."""
        if self.topology == SHIELDING:
            return 0.0
        if self.topology == UNWRITTEN:
            return self.resistance_ohm
        return sum(
            float(row.get("resistance_ohm") or 0.0)
            for row in self.unmapped
            if row["side"] == "curated"
        )

    def demote(self, leg: Leg, reason: str) -> None:
        """Move a planned leg back to the hub: its device card could not be
        rewritten, so the terminal stays where the runset wrote it."""
        self.legs.remove(leg)
        self.unmapped.append(
            {
                "side": "runset",
                "device": leg.device,
                "terminal": leg.terminal,
                "reason": reason,
                "candidates": [f"{leg.curated_device}.{leg.curated_terminal}"],
            }
        )
        self.unmapped.append(
            {
                "side": "curated",
                "device": leg.curated_device,
                "terminal": leg.curated_terminal,
                "resistance_ohm": leg.resistance_ohm,
                "reason": reason,
                "candidates": [f"{leg.device}.{leg.terminal}"],
            }
        )

    def report(self) -> dict[str, Any]:
        """The ``extraction.net_correspondence.series_resistance[]`` row."""
        return {
            "runset": self.runset,
            "runset_cluster_id": self.runset_cluster_id,
            "curated": self.curated,
            "cluster_id": self.cluster_id,
            "resistance_ohm": self.resistance_ohm,
            "topology": self.topology,
            "hub": self.hub,
            "written_resistance_ohm": self.written_resistance_ohm,
            "unwritten_resistance_ohm": self.unwritten_resistance_ohm,
            "legs": [
                {
                    "device": leg.device,
                    "terminal": leg.terminal,
                    "node": leg.node,
                    "resistance_ohm": leg.resistance_ohm,
                    "curated_device": leg.curated_device,
                    "curated_terminal": leg.curated_terminal,
                    **({"group": dict(leg.group)} if leg.group else {}),
                }
                for leg in self.legs
            ],
            "unmapped_terminals": [dict(row) for row in self.unmapped],
        }


def _unique_net_ids(nets: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """``{name: net_id}`` for the names that belong to exactly one net."""
    seen: dict[str, set[int]] = defaultdict(set)
    for net in nets:
        seen[net["name"]].add(net["net_id"])
    return {name: ids.pop() for name, ids in seen.items() if len(ids) == 1}


@dataclass(frozen=True)
class _Join:
    """The two reports, indexed for the join."""

    runset_by_name: dict[str, Mapping[str, Any]]
    curated_by_name: dict[str, Mapping[str, Any]]
    #: ``{(device, terminal): net_id}`` over every curated star leg, which
    #: names the exact cluster where a label drawn on several nets cannot.
    leg_clusters: dict[tuple[str, str], int]
    curated_net_ids: dict[str, int]
    runset_net_ids: dict[str, int]
    curated_to_runset: dict[int, int]

    @classmethod
    def over(
        cls,
        matched: Sequence[Mapping[str, Any]],
        parasitic_nets: Sequence[Mapping[str, Any]],
        *,
        runset_devices: Sequence[Mapping[str, Any]],
        runset_nets: Sequence[Mapping[str, Any]],
        curated_devices: Sequence[Mapping[str, Any]],
        curated_nets: Sequence[Mapping[str, Any]],
    ) -> _Join:
        return cls(
            runset_by_name={device["name"]: device for device in runset_devices},
            curated_by_name={device["name"]: device for device in curated_devices},
            leg_clusters={
                (terminal["device"], terminal["terminal"].lower()): entry["net_id"]
                for entry in parasitic_nets
                for terminal in entry.get("terminals") or ()
            },
            curated_net_ids=_unique_net_ids(curated_nets),
            runset_net_ids=_unique_net_ids(runset_nets),
            curated_to_runset={
                row["cluster_id"]: row["runset_cluster_id"] for row in matched
            },
        )

    def curated_cluster(self, device: str, terminal: str, net: str) -> int | None:
        """The curated cluster under a device terminal, ``None`` when neither
        its star leg nor its label says which."""
        cluster = self.leg_clusters.get((device, terminal))
        return self.curated_net_ids.get(net) if cluster is None else cluster

    def runset_cluster(self, device: str, terminal: str, net: str) -> int | None:
        """The runset cluster a net name stands for, ``None`` for a name on
        several nets."""
        return self.runset_net_ids.get(net)

    def runset_terminals(self, devices: Sequence[Mapping[str, Any]], cluster: int):
        """``[(device name, terminal key)]`` of the runset devices on the
        runset net ``cluster``, in device-name order."""
        return [
            (device["name"], terminal)
            for device in sorted(devices, key=lambda device: device["name"])
            for terminal, net in device["nets"].items()
            if net is not None and self.runset_net_ids.get(net) == cluster
        ]

    def agrees(
        self, curated_device: Mapping[str, Any], runset_device: Mapping[str, Any]
    ) -> bool:
        """Whether the two devices hang on the same nets, wherever the net
        correspondence can tell: same terminal set, and on every terminal
        whose curated net is matched, the runset device's same terminal on
        the matched runset net."""
        curated_nets = curated_device["nets"]
        runset_nets = runset_device["nets"]
        if curated_nets.keys() != runset_nets.keys():
            return False
        for terminal, curated_net in curated_nets.items():
            runset_net = runset_nets[terminal]
            if curated_net is None or runset_net is None:
                if (curated_net is None) != (runset_net is None):
                    return False
                continue
            cluster = self.curated_cluster(
                curated_device["name"], terminal, curated_net
            )
            if cluster is None:
                continue  # an ambiguous curated label verifies nothing
            runset_cluster = self.curated_to_runset.get(cluster)
            if runset_cluster is None:
                continue  # the correspondence left this net unmatched
            if self.runset_net_ids.get(runset_net) != runset_cluster:
                return False
        return True


def _pairs(
    join: _Join,
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
) -> tuple[list[tuple[int, tuple[str, str]]], dict, dict]:
    """Every curated-terminal / runset-terminal pair the evidence allows, and
    the two indexes a pairing must be unique in."""
    pairs = []
    for index, terminal in curated_terms:
        if leg_resistance(terminal) <= 0.0:
            continue
        curated_device = join.curated_by_name.get(terminal["device"])
        if curated_device is None:
            continue
        for runset_terminal in runset_terminals:
            if terminal["terminal"].lower() != runset_terminal[1]:
                continue
            if (
                runset_device := join.runset_by_name.get(runset_terminal[0])
            ) and join.agrees(curated_device, runset_device):
                pairs.append((index, runset_terminal))
    by_curated: dict[int, list[tuple[str, str]]] = defaultdict(list)
    by_runset: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, runset_terminal in pairs:
        by_curated[index].append(runset_terminal)
        by_runset[runset_terminal].append(index)
    return pairs, by_curated, by_runset


def _mapped_legs(
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    pairs: Sequence[tuple[int, tuple[str, str]]],
    by_curated: Mapping[int, Sequence[Any]],
    by_runset: Mapping[tuple[str, str], Sequence[Any]],
) -> list[Leg]:
    """The legs for the pairings that are unique on both sides."""
    legs = []
    for index, runset_terminal in pairs:
        if len(by_curated[index]) != 1 or len(by_runset[runset_terminal]) != 1:
            continue
        terminal = curated_terms[index][1]
        legs.append(
            Leg(
                device=runset_terminal[0],
                terminal=runset_terminal[1],
                index=index,
                curated_device=terminal["device"],
                curated_terminal=terminal["terminal"],
                resistance_ohm=leg_resistance(terminal),
            )
        )
    return legs


@dataclass
class _NetJoin:
    """One matched net's join: its curated star legs, its runset terminals and
    the pairs the evidence allows between them."""

    net: NetResistance
    curated_terms: list[tuple[int, Mapping[str, Any]]]
    runset_terminals: list[tuple[str, str]]
    pairs: list[tuple[int, tuple[str, str]]]
    by_curated: dict[int, list[tuple[str, str]]]
    by_runset: dict[tuple[str, str], list[int]]

    @classmethod
    def over(
        cls,
        join: _Join,
        net: NetResistance,
        entry: Mapping[str, Any],
        runset_terminals: list[tuple[str, str]],
    ) -> _NetJoin:
        curated_terms = list(enumerate(entry.get("terminals") or ()))
        return cls(
            net,
            curated_terms,
            runset_terminals,
            *_pairs(join, curated_terms, runset_terminals),
        )

    def allowed_devices(self) -> list[tuple[str, str]]:
        """``[(curated device, runset device)]`` over the allowed pairs."""
        return [
            (self.curated_terms[index][1]["device"], runset_terminal[0])
            for index, runset_terminal in self.pairs
        ]

    def assign(
        self,
        pairings: Sequence[tuple[Group, Group]],
        curated_why: Mapping[str, Mapping[str, Any]],
        runset_why: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Set the net's legs -- the unique pairings and the paired groups'
        even shares -- and list every terminal left out, the ambiguous ones
        with their device's ``*_why`` record."""
        legs = _mapped_legs(
            self.curated_terms, self.pairs, self.by_curated, self.by_runset
        )
        for index, (device, key), ohm, group in group_shares(
            pairings, self.curated_terms, self.runset_terminals
        ):
            terminal = self.curated_terms[index][1]
            legs.append(
                Leg(
                    device=device,
                    terminal=key,
                    index=index,
                    curated_device=terminal["device"],
                    curated_terminal=terminal["terminal"],
                    resistance_ohm=ohm,
                    group=group,
                )
            )
        self.net.legs = sorted(legs, key=lambda leg: leg.index)
        taken = {(leg.device, leg.terminal) for leg in self.net.legs}
        self.net.unmapped = runset_rows(
            self.curated_terms,
            self.runset_terminals,
            taken,
            self.by_runset,
            runset_why,
        )
        self.net.unmapped += curated_rows(
            self.curated_terms,
            self.runset_terminals,
            {leg.index for leg in self.net.legs},
            self.by_curated,
            curated_why,
        )


def map_terminals(
    *,
    matched: Sequence[Mapping[str, Any]],
    parasitic_nets: Sequence[Mapping[str, Any]],
    runset_devices: Sequence[Mapping[str, Any]],
    runset_nets: Sequence[Mapping[str, Any]],
    curated_devices: Sequence[Mapping[str, Any]],
    curated_nets: Sequence[Mapping[str, Any]],
) -> dict[int, NetResistance]:
    """Plan the series R of every matched net that carries one, keyed by
    curated ``cluster_id`` and ordered like ``matched``.

    ``runset_devices``/``runset_nets`` and ``curated_devices`` are the two
    reports' ``devices[]`` and ``nets[]``; the runset ones name nodes the way
    the merged netlist spells them. A net the curated leg reports with no
    series R is planned too, so a reader finds every matched net here.
    """
    join = _Join.over(
        matched,
        parasitic_nets,
        runset_devices=runset_devices,
        runset_nets=runset_nets,
        curated_devices=curated_devices,
        curated_nets=curated_nets,
    )
    parasitic = {entry["net_id"]: entry for entry in parasitic_nets}
    plan: dict[int, NetResistance] = {}
    joins: list[_NetJoin] = []
    for row in matched:
        entry = parasitic.get(row["cluster_id"])
        if entry is None:
            continue
        net = NetResistance(
            runset=row["runset"],
            runset_cluster_id=row["runset_cluster_id"],
            curated=row["curated"],
            cluster_id=row["cluster_id"],
            resistance_ohm=float(entry["resistance_ohm"]),
        )
        plan[row["cluster_id"]] = net
        # A net with no series R has nothing to put in a signal path: nothing
        # to map, and nothing to report as left out.
        if net.resistance_ohm > 0.0:
            terminals = join.runset_terminals(runset_devices, row["runset_cluster_id"])
            joins.append(_NetJoin.over(join, net, entry, terminals))
    # Groups pair once over every net, so a unit never takes one group's value
    # on one net and another's on the next.
    curated_groups = group_devices(curated_devices, join.curated_cluster)
    runset_groups = group_devices(runset_devices, join.runset_cluster)
    allowed = [pair for joined in joins for pair in joined.allowed_devices()]
    pairings = pair_groups(curated_groups, runset_groups, allowed)
    why = explain_refusals(
        curated_groups,
        runset_groups,
        allowed,
        curated_side=(join.curated_by_name, join.curated_cluster),
        runset_side=(join.runset_by_name, join.runset_cluster),
        matched=join.curated_to_runset,
    )
    for joined in joins:
        joined.assign(pairings, *why)
    return plan
