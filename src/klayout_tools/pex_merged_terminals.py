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

A pairing is used only when it is unique on both sides. Everything else is
reported as unmapped and keeps its place on the hub: the device stays
connected (no floating node), and the leg resistance the curated star gave
its counterpart is simply not written (``unwritten_resistance_ohm``).

Like the rest of the merged leg this is a **private implementation module,
not part of the public API**.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: The merged leg puts R in a signal path: every mapped terminal sits on its
#: own leg node, one series resistor per leg.
STAR = "star"
#: No terminal could be mapped: the net's R sits between the node holding
#: every terminal and the hub holding the capacitors, as before #11528.
SHIELDING = "shielding"
#: The curated net carries no series resistance.
NO_RESISTANCE = "none"

#: Why a runset terminal stayed on the hub. ``card_mismatch`` and
#: ``child_circuit_pin`` are the writer's (it alone reads the netlist text).
NO_CURATED_TERMINAL = "no_curated_terminal"
NO_RUNSET_TERMINAL = "no_runset_terminal"
NO_RESISTANCE_REASON = "no_resistance"
DEVICE_MISMATCH = "device_mismatch"
AMBIGUOUS_DEVICE = "ambiguous_device"
CARD_MISMATCH = "card_mismatch"
CHILD_CIRCUIT_PIN = "child_circuit_pin"


@dataclass
class Leg:
    """One runset device terminal moved onto its own node, with the curated
    star's own leg resistance. ``index`` is the terminal's position in the
    curated net's ``terminals[]``, which the leg node is named after;
    ``node`` is filled in by the writer."""

    device: str
    terminal: str
    index: int
    curated_device: str
    curated_terminal: str
    resistance_ohm: float
    node: str = ""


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
        return sum(leg.resistance_ohm for leg in self.legs)

    @property
    def unwritten_resistance_ohm(self) -> float:
        """The curated star's leg R left out: the legs of unmapped curated
        terminals (the shielding form writes the net's whole R instead)."""
        if self.topology == SHIELDING:
            return 0.0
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


def _leg_resistance(terminal: Mapping[str, Any]) -> float:
    return float(terminal.get("resistance_ohm") or 0.0)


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

    def runset_terminals(self, devices: Sequence[Mapping[str, Any]], cluster: int):
        """``[(device name, terminal key)]`` of the runset devices on the
        runset net ``cluster``, in report order."""
        return [
            (device["name"], terminal)
            for device in devices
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
            cluster = self.leg_clusters.get((curated_device["name"], terminal))
            if cluster is None:
                cluster = self.curated_net_ids.get(curated_net)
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
        if _leg_resistance(terminal) <= 0.0:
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
    join: _Join,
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
                resistance_ohm=_leg_resistance(terminal),
            )
        )
    return legs


def _runset_rows(
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
    mapped: set[tuple[str, str]],
    by_runset: Mapping[tuple[str, str], Sequence[Any]],
) -> list[dict[str, Any]]:
    """Every runset terminal left on the hub, with why nothing paired."""
    rows = []
    for runset_terminal in runset_terminals:
        if runset_terminal in mapped:
            continue
        same = [
            terminal
            for _, terminal in curated_terms
            if terminal["terminal"].lower() == runset_terminal[1]
        ]
        if not same:
            reason = NO_CURATED_TERMINAL
        elif all(_leg_resistance(terminal) <= 0.0 for terminal in same):
            reason = NO_RESISTANCE_REASON
        elif not by_runset.get(runset_terminal):
            reason = DEVICE_MISMATCH
        else:
            reason = AMBIGUOUS_DEVICE
        rows.append(
            {
                "side": "runset",
                "device": runset_terminal[0],
                "terminal": runset_terminal[1],
                "reason": reason,
                "candidates": [
                    f"{terminal['device']}.{terminal['terminal']}" for terminal in same
                ],
            }
        )
    return rows


def _curated_rows(
    curated_terms: Sequence[tuple[int, Mapping[str, Any]]],
    runset_terminals: Sequence[tuple[str, str]],
    mapped: set[int],
    by_curated: Mapping[int, Sequence[Any]],
) -> list[dict[str, Any]]:
    """Every curated star leg with no runset terminal to move, with why,
    and the leg R that leaves the netlist without it."""
    rows = []
    for index, terminal in curated_terms:
        if index in mapped or _leg_resistance(terminal) <= 0.0:
            continue
        same = [
            item for item in runset_terminals if item[1] == terminal["terminal"].lower()
        ]
        if not same:
            reason = NO_RUNSET_TERMINAL
        elif not by_curated.get(index):
            reason = DEVICE_MISMATCH
        else:
            reason = AMBIGUOUS_DEVICE
        rows.append(
            {
                "side": "curated",
                "device": terminal["device"],
                "terminal": terminal["terminal"],
                "resistance_ohm": _leg_resistance(terminal),
                "reason": reason,
                "candidates": [f"{device}.{name}" for device, name in same],
            }
        )
    return rows


def _join_net(
    net: NetResistance,
    entry: Mapping[str, Any],
    runset_terminals: Sequence[tuple[str, str]],
    join: _Join,
) -> None:
    # A net with no series R has nothing to put in a signal path: nothing to
    # map, and nothing to report as left out.
    if net.resistance_ohm <= 0.0:
        return
    curated_terms = [
        (index, terminal) for index, terminal in enumerate(entry.get("terminals") or ())
    ]
    pairs, by_curated, by_runset = _pairs(join, curated_terms, runset_terminals)
    net.legs = _mapped_legs(join, curated_terms, pairs, by_curated, by_runset)
    taken = {(leg.device, leg.terminal) for leg in net.legs}
    net.unmapped = _runset_rows(curated_terms, runset_terminals, taken, by_runset)
    net.unmapped += _curated_rows(
        curated_terms, runset_terminals, {leg.index for leg in net.legs}, by_curated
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
        _join_net(
            net,
            entry,
            join.runset_terminals(runset_devices, row["runset_cluster_id"]),
            join,
        )
        plan[row["cluster_id"]] = net
    return plan
