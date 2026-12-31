"""Connectivity and scope checks of a pre-placement repair export (#9773).

Compare the flat mapped reference with OpenROAD's export by pin, port and
constant, independent of internal net names. The repair may split a net
across buffers. An assign propagates a driver only from right to left, so
every driver must still reach the loads it reached before, inout ports
included: their external driver may release the pad.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._verilog_netlist_parse import GateLevelModule, flat_gate_level_wiring
from .openroad_verilog import strip_parameter_overrides
from .synthesize_abc_stages import SynthesizeError
from .synthesize_preplacement_library import Library
from .verilog_cell_models import CONST_NETS
from .verilog_netlist import VerilogNetlistError

#: ``(instance, pin)``, or ``("", name)`` for a top-level port bit.
Endpoint = tuple[str, str]

_VIOLATION_ROW = re.compile(r"^\s*(\S.*?)\s+\S+\s+\S+\s+\S+\s+\(VIOLATED\)\s*$")


@dataclass(frozen=True)
class FlatNetlist:
    cells: dict[str, str]  # instance -> cell type
    pins: dict[str, dict[str, str]]  # instance -> {pin: net}
    ports: dict[str, str]  # top-level port bit -> net
    directions: dict[str, str]  # top-level port bit -> declared direction

    # Only endpoints whose connected name differs from the Liberty member.
    sta_names: dict[Endpoint, str] = field(default_factory=dict)
    # Directed wiring, before assignments merge the names above. An inout, or
    # a pin of unknown direction, is both a driver and a load.
    drives: dict[Endpoint, str] = field(default_factory=dict)
    loads: dict[Endpoint, str] = field(default_factory=dict)
    assigns: dict[str, str] = field(default_factory=dict)  # sink -> source

    def reaching_drivers(
        self, buffers: Mapping[str, tuple[str, str]] | None = None
    ) -> dict[Endpoint, set[Endpoint]]:
        """``{load: drivers}`` by directed assignments, seeing through each of
        ``buffers``, ``{instance: (input pin, output pin)}``."""
        buffers = buffers or {}
        sinks: dict[str, list[str]] = defaultdict(list)
        for sink, source in self.assigns.items():
            sinks[source].append(sink)
        for instance, (source, sink) in buffers.items():
            sinks[self.loads[instance, source]].append(self.drives[instance, sink])
        reached: dict[str, set[Endpoint]] = defaultdict(set)
        for driver, net in self.drives.items():
            if driver[0] in buffers:
                continue
            pending = [net]
            while pending:
                current = pending.pop()
                if driver not in reached[current]:
                    reached[current].add(driver)
                    pending.extend(sinks.get(current, ()))
        return {
            load: reached.get(net, set())
            for load, net in self.loads.items()
            if load[0] not in buffers
        }

    def sta_name(self, endpoint: Endpoint) -> str:
        instance, pin = endpoint
        return _name((instance, self.sta_names.get(endpoint, pin)))

    def nets(self) -> dict[str, frozenset[Endpoint]]:
        joined: dict[str, set[Endpoint]] = defaultdict(set)
        for instance, pins in self.pins.items():
            for pin, net in pins.items():
                joined[net].add((instance, pin))
        for port, net in self.ports.items():
            joined[net].add(("", port))
        return {net: frozenset(ends) for net, ends in joined.items()}


def _connected_pins(
    instance: str, cell: str, connections: dict[str, str | list[str]], library: Library
) -> Iterator[tuple[str, str, str]]:
    """Yield (Liberty member, connected OpenSTA pin, net) for each connection."""
    for port, net in connections.items():
        bits = library.bus_pins(cell, port)
        if bits is None and isinstance(net, str):
            yield library.liberty_pin_name(cell, port), port, net
            continue
        nets = [net] if isinstance(net, str) else net
        if bits is None:
            # An untimed black box can still be compared by connection order.
            bits = tuple(f"{port}#{bit}" for bit in range(len(nets)))
        if len(bits) != len(nets):
            raise SynthesizeError(
                f"instance '{instance}' ({cell}) bus '{port}' has {len(nets)} "
                f"connected bit(s), but Liberty defines {len(bits)}"
            )
        for bit, wire in zip(bits, nets, strict=True):
            yield bit, library.grouped_pin_name(cell, bit), wire


def _pin_drives(library: Library, cell: str, pin: str) -> bool:
    return library.direction(cell, pin) in ("output", "inout")


def _directed_wiring(
    raw: GateLevelModule, port_bits: dict[str, str], library: Library
) -> tuple[dict[Endpoint, str], dict[Endpoint, str]]:
    """``(drives, loads)``: the net bit each endpoint drives and reads."""
    # Seen from inside the module, an input port drives like a cell output.
    inward = {"input": "output", "output": "input"}
    ends: dict[Endpoint, tuple[str, str]] = {}
    for port, bit in port_bits.items():
        way = raw.port_directions.get(bit, "")
        ends["", port] = (inward.get(way, way), bit)
    for inst in raw.instances:
        for pin, _, bit in _connected_pins(
            inst.name, inst.cell, inst.connections, library
        ):
            ends[inst.name, pin] = (library.direction(inst.cell, pin), bit)
    drives = {("", net): net for net in CONST_NETS}
    drives.update({end: bit for end, (way, bit) in ends.items() if way != "input"})
    loads = {end: bit for end, (way, bit) in ends.items() if way != "output"}
    return drives, loads


def read_flat_netlist(path: Path, library: Library) -> FlatNetlist:
    try:
        # Parameter overrides take no part in connectivity (issue #11877).
        text, _ = strip_parameter_overrides(path.read_text(encoding="utf-8"))
        raw, module = flat_gate_level_wiring(text)
    except (OSError, UnicodeError, VerilogNetlistError) as exc:
        raise SynthesizeError(f"cannot read netlist '{path}': {exc}") from exc
    cells: dict[str, str] = {}
    pins: dict[str, dict[str, str]] = {}
    sta_names: dict[Endpoint, str] = {}
    for instance in module["instances"]:
        name, cell = instance["name"], instance["cell"]
        cells[name] = cell
        pins[name] = {}
        for member, sta_pin, net in _connected_pins(
            name, cell, instance["connections"], library
        ):
            if member in pins[name]:
                raise SynthesizeError(
                    f"instance '{name}' connects pin '{member}' twice"
                )
            pins[name][member] = net
            if sta_pin != member:
                sta_names[name, member] = sta_pin
    port_bits = dict(zip(module["ports"], raw.ports, strict=True))
    aliases = module["port_aliases"]
    return FlatNetlist(
        cells,
        pins,
        {port: aliases.get(port, port) for port in module["ports"]},
        {port: raw.port_directions.get(bit, "") for port, bit in port_bits.items()},
        sta_names,
        *_directed_wiring(raw, port_bits, library),
        raw.aliases,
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


def _require_same_nets(
    before: dict[str, frozenset[Endpoint]], trees: list[_Tree]
) -> None:
    for tree in trees:
        if tree.buffers and not tree.original:
            raise SynthesizeError(
                f"inserted buffer '{tree.buffers[0]}' is connected to no original pin"
            )
    old = set(before.values())
    new = {tree.original for tree in trees if tree.original}
    if new != old:
        raise SynthesizeError(
            "preplacement repair changed connections beyond inserting buffers: "
            f"{len(old - new)} original net(s) are not reproduced"
            + (f", e.g. one joining {_examples(old - new)}" if old - new else "")
            + f"; {len(new - old)} net(s) are new"
            + (f", e.g. one joining {_examples(new - old)}" if new - old else "")
        )


def _require_same_constants(
    before: dict[str, frozenset[Endpoint]], trees: list[_Tree]
) -> None:
    after = {
        net: tree.original for tree in trees for net in tree.nets if net in CONST_NETS
    }
    for net, value in CONST_NETS.items():
        changed = before.get(net, frozenset()) ^ after.get(net, frozenset())
        if changed:
            raise SynthesizeError(
                f"preplacement repair changed a constant {value} tie-off at "
                f"{_examples({changed})}"
            )


def _require_same_directions(before: FlatNetlist, after: FlatNetlist) -> None:
    for port in sorted(before.directions.keys() & after.directions.keys()):
        if before.directions[port] != after.directions[port]:
            raise SynthesizeError(
                f"preplacement repair changed the direction of port '{port}'"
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
    if (
        max(outputs.values()) > 1
        or len(roots) != 1
        or CONST_NETS.keys() & outputs.keys()
    ):
        raise SynthesizeError(
            "inserted buffers around "
            f"{_examples({tree.original})} are not one tree below a single net"
        )
    # An output port is a load: only an instance output or an input (or inout)
    # port drives a net.
    drivers = {
        end
        for end in tree.original
        if (
            _pin_drives(library, after.cells[end[0]], end[1])
            if end[0]
            else after.directions.get(end[1]) in ("input", "inout")
        )
    }
    root = nets[roots[0]]
    tie_off = roots[0] in CONST_NETS and any(not end[0] for end in root)
    if not drivers <= root or not (drivers or tie_off):
        raise SynthesizeError(
            f"the driver of the net joining {_examples({tree.original})} "
            "is not at the root of its inserted buffers"
        )


def _require_same_drivers(
    before: FlatNetlist, after: FlatNetlist, added: list[str], library: Library
) -> None:
    """No load may lose a driver to a reversed or missing assignment."""
    buffers = {
        name: library.buffer_pins(after.cells[name]) or ("", "") for name in added
    }
    now = after.reaching_drivers(buffers)
    for load, drivers in sorted(before.reaching_drivers().items()):
        if lost := drivers - now.get(load, set()):
            raise SynthesizeError(
                f"preplacement repair left '{_name(load)}' undriven by "
                f"'{_name(min(lost))}'"
            )


def _violating(
    before: FlatNetlist, library: Library, names: list[str]
) -> set[Endpoint]:
    found: set[Endpoint] = set()
    for name in names:
        instance, _, pin = name.rpartition("/")
        member = (
            library.liberty_pin_name(before.cells[instance], pin)
            if instance in before.cells
            else pin
        )
        end = (instance, member)
        if member in before.pins.get(instance, {}) and before.sta_name(end) == name:
            found.add(end)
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
    opaque_resizes: list[dict[str, str]]  # no output function to compare
    sinks: list[str]
    original_sinks: list[str]


def _driver_resizes(
    before: FlatNetlist,
    after: FlatNetlist,
    library: Library,
    violating: set[frozenset[Endpoint]],
) -> tuple[list[dict[str, str]], set[frozenset[Endpoint]]]:
    named = set().union(*violating)
    resizes = []
    resized_outputs: set[Endpoint] = set()
    for instance in sorted(before.cells):
        old_cell, new_cell = before.cells[instance], after.cells[instance]
        if old_cell == new_cell:
            continue
        drives = {
            (instance, pin)
            for pin in before.pins[instance]
            if (instance, pin) in named and library.is_output(old_cell, pin)
        }
        if not drives or not library.same_function(old_cell, new_cell):
            raise SynthesizeError(
                f"preplacement repair changed '{instance}' from {old_cell} to "
                f"{new_cell}, which is not a resize of a violating net's driver"
            )
        resizes.append({"instance": instance, "from": old_cell, "to": new_cell})
        resized_outputs.update(drives)
    return resizes, {net for net in violating if net & resized_outputs}


def check_repair(
    before: FlatNetlist,
    after: FlatNetlist,
    library: Library,
    violations: list[str],
) -> RepairDiff:
    """Raise unless ``after`` is ``before`` plus buffers and resized drivers
    on the nets ``violations`` name; otherwise describe what changed."""
    added = _inserted(before, after, library)
    _require_same_directions(before, after)
    original_nets = before.nets()
    trees, nets = _trees(after, added, library)
    _require_same_nets(original_nets, trees)
    _require_same_constants(original_nets, trees)

    flagged = _violating(before, library, violations)
    violating = {net for net in original_nets.values() if net & flagged}
    buffered = set()
    for tree in trees:
        if not tree.buffers:
            continue
        _require_buffer_tree(tree, after, nets, library)
        if tree.original not in violating:
            raise SynthesizeError(
                f"preplacement repair buffered the net joining "
                f"{_examples({tree.original})}, which no violation names"
            )
        buffered.add(tree.original)
    resizes, resized_nets = _driver_resizes(before, after, library, violating)
    _require_same_drivers(before, after, added, library)
    repaired = buffered | resized_nets

    sinks = [
        end
        for net in repaired
        for end in net
        if end[0] and library.is_input(after.cells[end[0]], end[1])
    ]
    repaired_endpoints = set().union(*repaired)
    return RepairDiff(
        summary={
            "connectivity": {
                "status": "passed",
                "repaired_nets": len(repaired),
                "inserted_buffers": len(added),
                "sinks": len(sinks),
                "unchanged_endpoints": sum(map(len, original_nets.values()))
                - len(repaired_endpoints),
            },
            "scope": {
                "status": "passed",
                "violating_nets": len(violating),
                "inserted_buffers": len(added),
                "resized_drivers": len(resizes),
            },
        },
        resizes=resizes,
        opaque_resizes=[
            resize
            for resize in resizes
            if not library.describes_outputs(resize["from"])
        ],
        sinks=sorted(after.sta_name(end) for end in sinks),
        original_sinks=sorted(before.sta_name(end) for end in sinks),
    )
