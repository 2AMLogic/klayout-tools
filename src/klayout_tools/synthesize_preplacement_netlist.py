"""Connectivity and scope checks of a pre-placement repair export (#9773).

Both netlists are OpenROAD ``write_verilog`` output, which is flat, so the
existing gate-level reader parses them as written. Net names are never
compared: the original hierarchy and the export name internal nets
differently. A net is the set of pins and top-level ports it joins, and the
repair may only split such a set across inserted buffers.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .liberty_parse import Group, LibertyParseError, parse_liberty
from .synthesize_abc_stages import SynthesizeError
from .verilog_netlist import VerilogNetlistError, parse_gate_level_verilog

#: ``(instance, pin)``, or ``("", name)`` for a top-level port bit.
Endpoint = tuple[str, str]

_VIOLATION_ROW = re.compile(r"^\s*(\S.*?)\s+\S+\s+\S+\s+\S+\s+\(VIOLATED\)\s*$")


class Library:
    """Pin directions and output functions of the request's Liberty cells."""

    def __init__(self, paths: list[str]) -> None:
        self._cells: dict[str, Group] = {}
        self._pins: dict[str, dict[str, tuple[str, str]]] = {}
        for path in paths:
            try:
                tree = parse_liberty(path)
            except LibertyParseError as exc:
                raise SynthesizeError(f"cannot read Liberty '{path}': {exc}") from exc
            for cell in tree.children("cell"):
                self._cells.setdefault(cell.args[0], cell)

    def pins(self, cell: str) -> dict[str, tuple[str, str]]:
        """``{pin: (direction, function)}``; empty for a cell no Liberty names."""
        if cell not in self._pins:
            group = self._cells.get(cell)
            self._pins[cell] = {
                pin.args[0]: (
                    pin.attributes.get("direction", ""),
                    "".join(pin.attributes.get("function", "").split()),
                )
                for pin in (group.children("pin") if group else [])
            }
        return self._pins[cell]

    def is_output(self, cell: str, pin: str) -> bool:
        return self.pins(cell).get(pin, ("", ""))[0] == "output"

    def is_input(self, cell: str, pin: str) -> bool:
        return self.pins(cell).get(pin, ("", ""))[0] == "input"

    def buffer_pins(self, cell: str) -> tuple[str, str] | None:
        """``(input, output)`` when ``cell`` is a single-input buffer."""
        pins = self.pins(cell)
        inputs = [pin for pin, (kind, _) in pins.items() if kind == "input"]
        outputs = [pin for pin, (kind, _) in pins.items() if kind == "output"]
        if len(inputs) != 1 or len(outputs) != 1:
            return None
        if pins[outputs[0]][1].strip("()") != inputs[0]:
            return None
        return inputs[0], outputs[0]

    def same_function(self, old: str, new: str) -> bool:
        """Whether ``new`` has ``old``'s pins, directions and output functions."""
        pins = self.pins(old)
        return bool(pins) and pins == self.pins(new)


@dataclass(frozen=True)
class FlatNetlist:
    cells: dict[str, str]  # instance -> cell type
    pins: dict[str, dict[str, str]]  # instance -> {pin: net}
    ports: dict[str, str]  # top-level port bit -> net

    def nets(self) -> dict[str, frozenset[Endpoint]]:
        joined: dict[str, set[Endpoint]] = defaultdict(set)
        for instance, pins in self.pins.items():
            for pin, net in pins.items():
                joined[net].add((instance, pin))
        for port, net in self.ports.items():
            joined[net].add(("", port))
        return {net: frozenset(ends) for net, ends in joined.items()}


def read_flat_netlist(path: Path) -> FlatNetlist:
    try:
        modules = parse_gate_level_verilog(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, VerilogNetlistError) as exc:
        raise SynthesizeError(f"cannot read netlist '{path}': {exc}") from exc
    if len(modules) != 1:
        raise SynthesizeError(
            f"netlist '{path}' has {len(modules)} modules; the repair export "
            "must be one flat module"
        )
    module = modules[0]
    cells: dict[str, str] = {}
    pins: dict[str, dict[str, str]] = {}
    for instance in module["instances"]:
        cells[instance["name"]] = instance["cell"]
        joined: dict[str, str] = {}
        for port, net in instance["connections"].items():
            if isinstance(net, list):  # a multi-bit connection has no pin names
                joined.update({f"{port}#{bit}": name for bit, name in enumerate(net)})
            else:
                joined[port] = net
        pins[instance["name"]] = joined
    aliases = module["port_aliases"]
    return FlatNetlist(
        cells, pins, {port: aliases.get(port, port) for port in module["ports"]}
    )


def violation_names(report: Path) -> list[str]:
    """The pin of each ``(VIOLATED)`` row of a ``report_check_types`` report."""
    try:
        rows = report.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise SynthesizeError(f"cannot read violator report '{report}': {exc}") from exc
    names = []
    for row in rows:
        if "(VIOLATED)" not in row:
            continue
        match = _VIOLATION_ROW.match(row)
        if match is None:
            raise SynthesizeError(f"cannot read electrical violation: {row.strip()}")
        names.append(match.group(1).replace("\\", ""))
    return names


def _name(endpoint: Endpoint) -> str:
    return "/".join(part for part in endpoint if part)


def _examples(nets: set[frozenset[Endpoint]]) -> str:
    first = min(nets, key=sorted)
    return ", ".join(_name(end) for end in sorted(first)[:3])


@dataclass
class _Tree:
    """The nets one original net was split into, and the buffers joining them."""

    nets: list[str]
    buffers: list[str]
    outputs: list[str]  # the net each buffer drives
    original: frozenset[Endpoint]


def _inserted(before: FlatNetlist, after: FlatNetlist, library: Library) -> list[str]:
    dropped = sorted(before.cells.keys() - after.cells.keys())
    if dropped:
        raise SynthesizeError(
            f"preplacement repair removed {len(dropped)} instance(s), "
            f"e.g. '{dropped[0]}'"
        )
    added = sorted(after.cells.keys() - before.cells.keys())
    for instance in added:
        if library.buffer_pins(after.cells[instance]) is None:
            raise SynthesizeError(
                f"preplacement repair added '{instance}' "
                f"({after.cells[instance]}), which is not a buffer"
            )
    return added


def _trees(
    after: FlatNetlist, added: list[str], library: Library
) -> tuple[list[_Tree], dict[str, frozenset[Endpoint]]]:
    """Merge the nets each inserted buffer joins, as ``(trees, net -> pins)``."""
    parent: dict[str, str] = {}

    def find(net: str) -> str:
        parent.setdefault(net, net)
        while parent[net] != net:
            parent[net] = parent[parent[net]]
            net = parent[net]
        return net

    ends: dict[str, tuple[str, str]] = {}
    for instance in added:
        source, sink = library.buffer_pins(after.cells[instance]) or ("", "")
        pins = after.pins[instance]
        if source not in pins or sink not in pins:
            raise SynthesizeError(
                f"inserted buffer '{instance}' has an unconnected pin"
            )
        ends[instance] = (pins[source], pins[sink])
        parent[find(pins[source])] = find(pins[sink])
    nets = after.nets()
    grouped: dict[str, list[str]] = defaultdict(list)
    for net in sorted(nets):
        grouped[find(net)].append(net)
    buffered: dict[str, list[str]] = defaultdict(list)
    for instance, (source, _) in ends.items():
        buffered[find(source)].append(instance)
    skipped = set(added)
    trees = []
    for root, members in grouped.items():
        original = frozenset(
            end for net in members for end in nets[net] if end[0] not in skipped
        )
        buffers = buffered.get(root, [])
        outputs = [ends[buffer][1] for buffer in buffers]
        trees.append(_Tree(members, buffers, outputs, original))
    return trees, nets


def _require_same_nets(old: set[frozenset[Endpoint]], trees: list[_Tree]) -> None:
    for tree in trees:
        if tree.buffers and not tree.original:
            raise SynthesizeError(
                f"inserted buffer '{tree.buffers[0]}' is connected to no original pin"
            )
    new = {tree.original for tree in trees if tree.original}
    if new != old:
        raise SynthesizeError(
            "preplacement repair changed connections beyond inserting buffers: "
            f"{len(old - new)} original net(s) are not reproduced"
            + (f", e.g. one joining {_examples(old - new)}" if old - new else "")
            + f"; {len(new - old)} net(s) are new"
            + (f", e.g. one joining {_examples(new - old)}" if new - old else "")
        )


def _require_buffer_tree(
    tree: _Tree,
    after: FlatNetlist,
    nets: dict[str, frozenset[Endpoint]],
    library: Library,
) -> None:
    """Every sink hangs below the original driver, through buffers only."""
    outputs = Counter(tree.outputs)
    roots = [net for net in tree.nets if net not in outputs]
    if max(outputs.values()) > 1 or len(roots) != 1:
        raise SynthesizeError(
            "inserted buffers around "
            f"{_examples({tree.original})} are not one tree below a single net"
        )
    drivers = [
        end
        for end in tree.original
        if end[0] and library.is_output(after.cells[end[0]], end[1])
    ]
    root = nets[roots[0]]
    if (drivers and not set(drivers) <= root) or (
        not drivers and not any(not end[0] for end in root)
    ):
        raise SynthesizeError(
            f"the driver of the net joining {_examples({tree.original})} "
            "is not at the root of its inserted buffers"
        )


def _violating(before: FlatNetlist, names: list[str]) -> set[Endpoint]:
    found: set[Endpoint] = set()
    for name in names:
        instance, _, pin = name.rpartition("/")
        if pin in before.pins.get(instance, {}):
            found.add((instance, pin))
        elif name in before.ports:
            found.add(("", name))
        else:
            raise SynthesizeError(
                f"violating pin '{name}' is not in the original netlist"
            )
    return found


@dataclass
class RepairDiff:
    summary: dict[str, Any]
    resizes: list[dict[str, str]]
    sinks: list[str]


def check_repair(
    before: FlatNetlist,
    after: FlatNetlist,
    library: Library,
    violations: list[str],
) -> RepairDiff:
    """Raise unless ``after`` is ``before`` plus buffers and resized drivers
    on the nets ``violations`` name; otherwise describe what changed."""
    added = _inserted(before, after, library)
    old = set(before.nets().values())
    trees, nets = _trees(after, added, library)
    _require_same_nets(old, trees)
    repaired = [tree for tree in trees if tree.buffers]
    for tree in repaired:
        _require_buffer_tree(tree, after, nets, library)

    flagged = _violating(before, violations)
    violating = {net for net in old if net & flagged}
    for tree in repaired:
        if tree.original not in violating:
            raise SynthesizeError(
                f"preplacement repair buffered the net joining "
                f"{_examples({tree.original})}, which no violation names"
            )
    named = set().union(*violating) if violating else set()
    resizes = []
    for instance in sorted(before.cells):
        old_cell, new_cell = before.cells[instance], after.cells[instance]
        if old_cell == new_cell:
            continue
        drives = any(
            (instance, pin) in named and library.is_output(old_cell, pin)
            for pin in before.pins[instance]
        )
        if not drives or not library.same_function(old_cell, new_cell):
            raise SynthesizeError(
                f"preplacement repair changed '{instance}' from {old_cell} to "
                f"{new_cell}, which is not a resize of a violating net's driver"
            )
        resizes.append({"instance": instance, "from": old_cell, "to": new_cell})

    sinks = sorted(
        f"{end[0]}/{end[1]}"
        for tree in repaired
        for end in tree.original
        if end[0] and library.is_input(after.cells[end[0]], end[1])
    )
    moved = set().union(*(tree.original for tree in repaired)) if repaired else set()
    return RepairDiff(
        summary={
            "connectivity": {
                "status": "passed",
                "repaired_nets": len(repaired),
                "inserted_buffers": len(added),
                "sinks": len(sinks),
                "unchanged_endpoints": sum(len(net) for net in old) - len(moved),
            },
            "scope": {
                "status": "passed",
                "violating_nets": len(violating),
                "inserted_buffers": len(added),
                "resized_drivers": len(resizes),
            },
        },
        resizes=resizes,
        sinks=sinks,
    )
