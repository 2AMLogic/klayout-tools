"""Where every MOS body lands, across a circuit hierarchy, for ``klt lvs``'s
body check (issue #12083).

:func:`body_net_placements` answers, for each device placement under a
circuit, "which net does the body terminal reach?" with the connectivity and
net naming ``Netlist.flatten()`` would produce, without flattening or copying
the netlist. Each circuit definition is summarised once and the summary is
replayed per instance, so the cost does not grow with the number of devices a
repeated definition holds. (``Netlist.dup()`` plus ``flatten()`` would answer
the same question, but ``dup()`` alone takes minutes on a circuit with 100,000
subcircuit instances.)

The rules, matching flatten's:

- a net reaching a circuit pin is replaced by the instantiating circuit's net,
  and takes that net's name;
- one net carrying several pins joins the parent nets wired to them (KLayout
  0.30.14's flatten can also disconnect the body in that case; this does not);
- a pin-connected body whose pins the instance leaves open reaches no net.

The one deliberate difference is naming: flatten prefixes a subcircuit's
internal net names with the instance path (``VDD`` becomes ``$1.VDD``,
``vsubs`` becomes ``$1.vsubs``), which would hide both the label and the
substrate net from the body rules. Names are reported without that prefix,
including on a netlist that was already flattened.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any, NamedTuple

# The instance path ``Netlist.flatten()`` puts in front of an internal net's
# name, for the ``$<n>`` instance names extraction produces and ``klt extract``
# writes out.
_INSTANCE_PATH = re.compile(r"^(?:\$\d+\.)+")


class _Port(NamedTuple):
    """Bodies whose net leaves the circuit, so the instantiating circuit
    decides which net they are on. ``name`` applies only when nothing
    instantiates the circuit (the selected top)."""

    pin_ids: tuple[int, ...]
    name: str
    bodies: Counter[str]


class _Summary(NamedTuple):
    """One circuit definition: ``settled`` counts ``(class, net name)`` pairs
    that no instantiating circuit can change."""

    settled: Counter[tuple[str, str | None]]
    ports: list[_Port]


def _body_terminal_id(device_class: Any) -> int | None:
    """KLayout's ``DeviceExtractorMOS4Transistor`` names the body terminal
    ``"B"`` -- the same ``terminal.name.lower()`` convention
    ``extract_report.py``'s ``nets[]`` uses."""
    for terminal in device_class.terminal_definitions():
        if terminal.name.lower() == "b":
            return terminal.id()
    return None


def _device_body_net(device: Any) -> Any | None:
    """``device``'s body/bulk terminal net, or ``None`` if the device class
    declares no such terminal, or the terminal reaches no net at all."""
    terminal_id = _body_terminal_id(device.device_class())
    return None if terminal_id is None else device.net_for_terminal(terminal_id)


def _net_key(net: Any) -> int | tuple[int, int]:
    """An identity for a connected net, which its Python proxy lacks: one of
    its pins (an ``int``), else one of its subcircuit pins (a pair)."""
    for pin in net.each_pin():
        return pin.pin_id()
    ref = next(iter(net.each_subcircuit_pin()))
    return ref.subcircuit().id(), ref.pin_id()


def _joined_name(nets: list[Any]) -> str:
    """The name of the one net ``nets`` become: their distinct labels,
    comma-joined as KLayout does, else an anonymous ``"$<n>"``."""
    labels = {
        _INSTANCE_PATH.sub("", label)
        for net in nets
        if net.name
        for label in net.name.split(",")
    }
    return ",".join(sorted(labels)) if labels else nets[0].expanded_name()


class _Level:
    """The nets of one circuit that carry a body or can be joined, merged as
    its instances require."""

    def __init__(self) -> None:
        self.settled: Counter[tuple[str, str | None]] = Counter()
        self._nets: dict[Any, Any] = {}
        self._bodies: dict[Any, Counter[str]] = {}
        self._parent: dict[Any, Any] = {}

    def add(self, net: Any) -> Any:
        key = _net_key(net)
        self._nets[key] = net
        return key

    def bodies(self, key: Any) -> Counter[str]:
        """The class counts on the net ``key`` identifies, for adding to."""
        found = self._bodies.get(key)
        if found is None:
            found = self._bodies[key] = Counter()
        return found

    def _root(self, key: Any) -> Any:
        while key in self._parent:
            key = self._parent[key]
        return key

    def join(self, keys: list[Any]) -> None:
        for other in keys[1:]:
            first, second = self._root(keys[0]), self._root(other)
            if first != second:
                self._parent[second] = first

    def summary(self) -> _Summary:
        members: dict[Any, list[Any]] = {}
        bodies: dict[Any, Counter[str]] = {}
        for key, net in self._nets.items():
            root = self._root(key)
            members.setdefault(root, []).append(net)
            bodies.setdefault(root, Counter()).update(self._bodies.get(key, {}))
        ports = []
        for root, nets in members.items():
            pins = tuple(pin.pin_id() for net in nets for pin in net.each_pin())
            name = _joined_name(nets)
            if pins:
                ports.append(_Port(pins, name, bodies[root]))
            else:
                for class_name, count in bodies[root].items():
                    self.settled[class_name, name] += count
        return _Summary(self.settled, ports)


def _add_devices(level: _Level, circuit: Any, eligible: Callable[[str], bool]) -> None:
    for device in circuit.each_device():
        class_name = device.device_class().name
        if not eligible(class_name):
            continue
        net = _device_body_net(device)
        if net is None:
            level.settled[class_name, None] += 1
        elif net.pin_count() or net.subcircuit_pin_count():
            level.bodies(level.add(net))[class_name] += 1
        else:
            level.settled[class_name, _joined_name([net])] += 1


def _add_instance(level: _Level, instance: Any, child: _Summary) -> None:
    level.settled.update(child.settled)
    for port in child.ports:
        reached = [
            level.add(net)
            for pin_id in port.pin_ids
            if (net := instance.net_for_pin(pin_id)) is not None
        ]
        if reached:
            level.join(reached)
            level.bodies(reached[0]).update(port.bodies)
        else:
            for class_name, count in port.bodies.items():
                level.settled[class_name, None] += count


def _summarise(
    circuit: Any, eligible: Callable[[str], bool], memo: dict[str, _Summary]
) -> _Summary:
    """The :class:`_Summary` of ``circuit`` and everything beneath it."""
    if circuit.name in memo:
        return memo[circuit.name]
    level = _Level()
    _add_devices(level, circuit, eligible)
    # A multi-pin net matters even with no body on it: it joins parent nets.
    for pin in circuit.each_pin():
        net = circuit.net_for_pin(pin.id())
        if net is not None and net.pin_count() > 1:
            level.add(net)
    for instance in circuit.each_subcircuit():
        child = _summarise(instance.circuit_ref(), eligible, memo)
        _add_instance(level, instance, child)
    memo[circuit.name] = level.summary()
    return memo[circuit.name]


def body_net_placements(
    top: Any, eligible: Callable[[str], bool]
) -> Counter[tuple[str, str | None]]:
    """``{(device class, body net name): placement count}`` over every device
    of an ``eligible`` class that ``top`` holds or instantiates at any depth.

    A definition placed N times counts N times; one that ``top`` does not reach
    is not counted. The net name is ``None`` for a body that reaches no net.
    """
    summary = _summarise(top, eligible, {})
    placements = Counter(summary.settled)
    for port in summary.ports:
        for class_name, count in port.bodies.items():
            placements[class_name, port.name] += count
    return placements
