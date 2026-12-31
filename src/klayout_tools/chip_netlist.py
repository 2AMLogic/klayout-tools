"""The structural netlist of the pad ring (issue #11568): one instance per
placed cell, named after its slot, as Verilog and as SPICE.

Rail pins take the nets of :mod:`.chip_rails`; a signal pad's terminal takes
its chip port net and each core terminal ``<slot>_<terminal>`` (the request's
``connects`` and mode ties are wired at assembly, not here). The SPICE file
carries a pin-only ``.SUBCKT`` per cell used; no foundry device netlist is
referenced.

A leaf of the ``klt chip`` verb group: pure data in, text out.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .chip_assign import Pad
from .chip_place import Item
from .chip_rails import RailNets
from .io_library_description import finding

_WRAP = 78


@dataclass(frozen=True)
class Instance:
    name: str
    cell: str
    pins: tuple[tuple[str, str], ...]  # (pin, net), in LEF pin order


@dataclass
class Ring:
    """The netlist of the ring: instances in ring order, ports as ``{net:
    (direction, use)}`` and, per pad slot, ``{terminal: net}``."""

    instances: list[Instance]
    ports: dict[str, tuple[str, str]]
    terminals: dict[str, dict[str, str]]


def _pin_facts(cell: dict) -> dict[str, tuple[str, str]]:
    return {
        pin["name"]: (pin["direction"] or "INOUT", pin["use"] or "SIGNAL")
        for pin in cell["pins"]
    }


def _pad_nets(pad: Pad, cell: dict) -> tuple[dict[str, str], list[str]]:
    """``({terminal: net}, ports)`` of a pad's non-rail pins. A supply pad's
    terminal is a rail pin, so it needs none."""
    nets: dict[str, str] = {}
    ports: list[str] = []
    terminal = cell.get("pad_terminal")
    if pad.rail is not None:
        return nets, ports
    if terminal:
        nets[terminal] = pad.net
        if pad.assigned:
            ports.append(terminal)
    for core in cell.get("core_terminals", ()):
        name = core["name"]
        if name != terminal:
            nets[name] = f"{pad.slot}_{name}"
            ports.append(name)
    return nets, ports


class _Names:
    """Net names in use; SPICE ignores case, so two names that differ only in
    case are one collision."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}
        self.findings: list[dict[str, Any]] = []

    def take(self, net: str, owner: str) -> None:
        previous = self.seen.setdefault(net.lower(), owner)
        if previous != owner:
            self.findings.append(
                finding(
                    "chip.net_name_collision",
                    f"net name '{net}' is used by both {previous} and {owner}",
                    ("net", net),
                )
            )


def _connections(
    index: int,
    item: Item,
    cell: dict,
    pad: Pad | None,
    rails: RailNets,
    ring: Ring,
    names: _Names,
) -> tuple[tuple[str, str], ...]:
    """``(pin, net)`` of one instance, registering the nets and ports it adds."""
    own, ports = _pad_nets(pad, cell) if pad is not None else ({}, [])
    for terminal, own_net in own.items():
        names.take(own_net, f"pad {item.name} pin {terminal}")
    connections = []
    for pin, (direction, use) in _pin_facts(cell).items():
        net = rails.nets.get((index, pin))
        if net is not None:
            if net in ring.ports:
                ring.ports[net] = ("INOUT", use)
        elif pin in own:
            net = own[pin]
            if pin in ports:
                ring.ports[net] = (direction, use)
        else:  # a rail this breaker cuts, or a pin nothing describes
            net = f"{item.name}_{pin}_nc"
            names.take(net, f"instance {item.name} pin {pin}")
        connections.append((pin, net))
    return tuple(connections)


def ring_netlist(
    items: list[Item], cells: dict, pads: dict[str, Pad], rails: RailNets
) -> tuple[Ring, list[dict[str, Any]]]:
    """``(netlist, findings)`` of the placed ring."""
    names = _Names()
    for net in rails.nets.values():
        names.take(net, f"supply net {net}")
    ring = Ring([], {net: ("INOUT", "SIGNAL") for net in rails.supply_nets}, {})
    instance_names: set[str] = set()
    for index, item in enumerate(items):
        pad = pads.get(item.name) if item.kind == "pad" else None
        connections = _connections(
            index, item, cells[item.cell], pad, rails, ring, names
        )
        if item.name.lower() in instance_names:
            names.findings.append(
                finding(
                    "chip.net_name_collision",
                    f"instance name '{item.name}' is used twice",
                    ("slot", item.name),
                )
            )
        instance_names.add(item.name.lower())
        ring.instances.append(Instance(item.name, item.cell, connections))
        if item.kind == "pad":
            ring.terminals[item.name] = dict(connections)
    return ring, names.findings


def verilog(module: str, ring: Ring) -> str:
    """The ring as a structural Verilog module with named connections."""
    lines = ["// klt chip ring: structural pad ring", f"module {module} ("]
    ports = list(ring.ports)
    lines.append(",\n".join(f"  {net}" for net in ports))
    lines.append(");")
    directions = {"INPUT": "input", "OUTPUT": "output"}
    for net, (direction, _) in ring.ports.items():
        lines.append(f"  {directions.get(direction, 'inout')} {net};")
    wires = dict.fromkeys(
        net for inst in ring.instances for _, net in inst.pins if net not in ring.ports
    )
    lines += [f"  wire {net};" for net in wires]
    for inst in ring.instances:
        connections = ",\n".join(f"    .{pin}({net})" for pin, net in inst.pins)
        lines.append(f"  {inst.cell} {inst.name} (\n{connections}\n  );")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def _card(head: str, tokens: list[str], tail: str = "") -> str:
    """One SPICE card, continued with ``+`` lines."""
    lines, current = [], head
    for token in [*tokens, *([tail] if tail else [])]:
        if len(current) + 1 + len(token) > _WRAP:
            lines.append(current)
            current = "+"
        current += f" {token}"
    return "\n".join([*lines, current])


def spice(circuit: str, ring: Ring, cells: dict) -> str:
    """The ring as a SPICE ``.SUBCKT`` over pin-only cell stubs."""
    lines = ["* klt chip ring: structural pad ring; the cells are pin-only stubs"]
    for name in sorted({inst.cell for inst in ring.instances}):
        lines.append(
            _card(f".SUBCKT {name}", [pin["name"] for pin in cells[name]["pins"]])
        )
        lines.append(".ENDS")
    lines.append(_card(f".SUBCKT {circuit}", list(ring.ports)))
    for inst in ring.instances:
        lines.append(_card(f"X{inst.name}", [net for _, net in inst.pins], inst.cell))
    lines.append(f".ENDS {circuit}")
    return "\n".join(lines) + "\n"


__all__ = ["Instance", "Ring", "ring_netlist", "spice", "verilog"]
