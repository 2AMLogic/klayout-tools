"""Connectivity and scope checks of a pre-placement repair export (#9773).

Both netlists are OpenROAD ``write_verilog`` output, which is flat, so the
existing gate-level reader parses them as written. Net names are never
compared: the original hierarchy and the export name internal nets
differently. A net is the set of pins and top-level ports it joins, including
any constant value it carries. The repair may only split a net across buffers.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .liberty_parse import Group, LibertyParseError, bus_bit_indices, parse_liberty
from .synthesize_abc_stages import SynthesizeError
from .verilog_cell_models import CONST_NETS
from .verilog_netlist import VerilogNetlistError, parse_gate_level_verilog

#: ``(instance, pin)``, or ``("", name)`` for a top-level port bit.
Endpoint = tuple[str, str]

_VIOLATION_ROW = re.compile(r"^\s*(\S.*?)\s+\S+\s+\S+\s+\S+\s+\(VIOLATED\)\s*$")


@dataclass
class _CellPins:
    pins: dict[str, tuple[str, str]] = field(default_factory=dict)
    buses: dict[str, tuple[str, ...]] = field(default_factory=dict)


def _pin_info(group: Group, default: tuple[str, str] = ("", "")) -> tuple[str, str]:
    return (
        group.attributes.get("direction", default[0]),
        "".join(group.attributes.get("function", default[1]).split()),
    )


#: Liberty's default ``bus_naming_style``.
_DEFAULT_BUS_STYLE = "%s[%d]"
#: The literal text before ``%s``, between ``%s`` and ``%d``, and after ``%d``.
_BUS_STYLE = re.compile(r"([^%]*)%s([^%]*)%d([^%]*)")


def _bus_style(tree: Group, cell: str) -> tuple[str, str, str]:
    """``(head, separator, tail)``, which name bit ``i`` of bus ``b`` as
    ``head + b + separator + i + tail``; the library's style, else the default."""
    style = tree.attributes.get("bus_naming_style", _DEFAULT_BUS_STYLE)
    match = _BUS_STYLE.fullmatch(style)
    if match is None:
        raise SynthesizeError(
            f"cannot read bus_naming_style '{style}' (needed for the buses of "
            f"cell '{cell}'): expected '%s' then '%d' with optional literal "
            f"text around them, like '{_DEFAULT_BUS_STYLE}'"
        )
    return match[1], match[2], match[3]


def _read_bus(
    bus: Group, types: dict[str, Group], style: tuple[str, str, str], data: _CellPins
) -> None:
    name = bus.args[0]
    head, separator, tail = style
    indices = bus_bit_indices(types.get(bus.attributes.get("bus_type", "")))
    members = {
        index: f"{head}{name}{separator}{index}{tail}" for index in indices or ()
    }
    data.buses[name] = tuple(members.values())
    info = _pin_info(bus)
    data.pins.update(dict.fromkeys(members.values(), info))

    prefix = re.escape(head + name + separator)
    suffix = re.escape(tail)
    for pin in bus.children("pin"):
        for selector in pin.args:
            if selector in data.pins:
                data.pins[selector] = _pin_info(pin, data.pins[selector])
            elif match := re.fullmatch(rf"{prefix}(-?\d+):(-?\d+){suffix}", selector):
                low, high = sorted((int(match[1]), int(match[2])))
                for index, member in members.items():
                    if low <= index <= high:
                        data.pins[member] = _pin_info(pin, data.pins[member])


class Library:
    """Pin directions and output functions of the request's Liberty cells."""

    def __init__(self, paths: list[str]) -> None:
        self._cells: dict[str, tuple[Group, Group]] = {}
        self._pin_data: dict[str, _CellPins] = {}
        for path in paths:
            try:
                tree = parse_liberty(path)
            except LibertyParseError as exc:
                raise SynthesizeError(f"cannot read Liberty '{path}': {exc}") from exc
            for cell in tree.children("cell"):
                self._cells.setdefault(cell.args[0], (tree, cell))

    def _cell_pins(self, cell: str) -> _CellPins:
        if cell not in self._pin_data:
            data = _CellPins()
            if definition := self._cells.get(cell):
                tree, group = definition
                types = {spec.args[0]: spec for spec in tree.children("type")}
                types.update({spec.args[0]: spec for spec in group.children("type")})
                # Only a cell with buses depends on the style, so a library whose
                # style is unreadable still serves the cells that have none.
                if buses := group.children("bus"):
                    style = _bus_style(tree, cell)
                    for bus in buses:
                        _read_bus(bus, types, style, data)
                data.pins.update(
                    {pin.args[0]: _pin_info(pin) for pin in group.children("pin")}
                )
            self._pin_data[cell] = data
        return self._pin_data[cell]

    def pins(self, cell: str) -> dict[str, tuple[str, str]]:
        """``{pin: (direction, function)}``; empty for a cell no Liberty names."""
        return self._cell_pins(cell).pins

    def bus_pins(self, cell: str, bus: str) -> tuple[str, ...] | None:
        """Names in connection order, or ``None`` for an undeclared bus."""
        return self._cell_pins(cell).buses.get(bus)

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


def _connected_pins(
    instance: str, cell: str, connections: dict[str, str | list[str]], library: Library
) -> dict[str, str]:
    joined: dict[str, str] = {}
    for port, net in connections.items():
        bits = library.bus_pins(cell, port)
        if bits is None and isinstance(net, str):
            joined[port] = net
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
        joined.update(zip(bits, nets, strict=True))
    return joined


def read_flat_netlist(path: Path, library: Library) -> FlatNetlist:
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
        name, cell = instance["name"], instance["cell"]
        cells[name] = cell
        pins[name] = _connected_pins(name, cell, instance["connections"], library)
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
    original_nets = before.nets()
    trees, nets = _trees(after, added, library)
    _require_same_nets(original_nets, trees)
    _require_same_constants(original_nets, trees)

    flagged = _violating(before, violations)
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
    repaired = buffered | resized_nets

    sinks = sorted(
        f"{end[0]}/{end[1]}"
        for net in repaired
        for end in net
        if end[0] and library.is_input(after.cells[end[0]], end[1])
    )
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
        sinks=sinks,
    )
