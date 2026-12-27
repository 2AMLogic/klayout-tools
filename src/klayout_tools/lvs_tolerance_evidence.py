"""Connectivity evidence for a proposed tolerance pair (issue #11339).

A trial pair (:mod:`klayout_tools.lvs_tolerance_pairing`) that the re-run
``compare()`` matched is not yet evidence that only its *values* differed:
``NetlistComparer`` can match two devices while reporting their nets as
conflicting -- a resistor moved to another net, paired once the values agree
at the expense of the device it was moved off. So each terminal of the two
devices must also sit on nets that correspond:

* the comparer matched the two nets; or
* it identified neither with another net, they carry the same shared pin
  names, and they connect the same things: every device the comparer paired,
  in the same terminal role, and every subcircuit pin. A device it did not
  pair counts for neither side -- one only that side has is why such a net
  goes unmatched, and the comparer's guess at the counterpart of an
  unmatched one is not an identification.

Terminals the comparer exchanges freely may correspond in either order.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from itertools import permutations
from typing import Any

from .lvs_derived_anchors import _terminal_role
from .lvs_tolerance_pairing import _CascadePair, _device_key, _pair_key

_DeviceKey = tuple[str, int]
_NetKey = tuple[str, str]


def _net_key(net: Any) -> _NetKey | None:
    """``(circuit name, net name)`` of a net with a device on it. A logger's
    const net does not expose its circuit, so a device of the net does."""
    for terminal in net.each_terminal():
        return terminal.device().circuit().name, net.expanded_name()
    return None


def _role_nets(device: Any) -> dict[str, list[Any]]:
    """The nets on ``device``'s terminals, grouped by terminal role."""
    device_class = device.device_class()
    nets: dict[str, list[Any]] = {}
    for terminal in device_class.terminal_definitions():
        role = _terminal_role(device_class, terminal)
        nets.setdefault(role, []).append(device.net_for_terminal(terminal.id()))
    return nets


def _connections(net: Any, counterparts: dict[_DeviceKey, _DeviceKey]) -> Counter[Any]:
    """What ``net`` connects, in reference-side terms: ``counterparts`` maps
    each paired device to the reference device's key, and an unpaired device
    is left out."""
    found: Counter[Any] = Counter()
    for terminal in net.each_terminal():
        device = terminal.device()
        key = _device_key(device)
        if key is None or key not in counterparts:
            continue
        device_class = device.device_class()
        definition = device_class.terminal_definitions()[terminal.terminal_id()]
        found[counterparts[key], _terminal_role(device_class, definition)] += 1
    for pin in net.each_subcircuit_pin():
        cell = pin.subcircuit().circuit_ref().name.upper()
        found[cell, pin.pin().name().upper()] += 1
    return found


def _pin_names(circuit: Any, shared: set[str], net: Any) -> set[str]:
    from .lvs_pin_anchors import _pin_nets_by_name

    pins = _pin_nets_by_name(circuit)[0]
    return {
        name for name in shared if pins[name].expanded_name() == net.expanded_name()
    }


class _Evidence:
    """One compare's net and device correspondence, as its logger saw it."""

    def __init__(self, logger: Any) -> None:
        pairs = [
            (_net_key(a), _net_key(b))
            for _scope, a, b in logger.net_matches
            if a is not None and b is not None
        ]
        self.nets = {(a, b) for a, b in pairs if a is not None and b is not None}
        self.layout_nets = {a for a, _ in self.nets}
        self.reference_nets = {b for _, b in self.nets}
        self.counterparts: dict[_DeviceKey, _DeviceKey] = {}
        for events in (
            logger.device_matches,
            logger.param_mismatches,
            logger.class_mismatches,
        ):
            for a, b in events:
                key = _pair_key(a, b)
                if key is not None:
                    self.counterparts[key[0]] = key[1]
        self.reference_keys = {key: key for key in self.counterparts.values()}
        self.matched = {
            key
            for a, b in logger.device_matches
            if (key := _pair_key(a, b)) is not None
        }
        # Per unmatched net pair: a supply net is asked about once per pair on
        # it, and reading its connections walks every terminal.
        self._corroborated: dict[tuple[_NetKey | None, _NetKey | None], bool] = {}

    def _nets_correspond(self, a: Any, b: Any, circuits: tuple[Any, Any]) -> bool:
        if a is None or b is None:
            return a is None and b is None
        key_a, key_b = _net_key(a), _net_key(b)
        if (key_a, key_b) in self.nets:
            return True
        if key_a in self.layout_nets or key_b in self.reference_nets:
            return False
        if (key_a, key_b) not in self._corroborated:
            self._corroborated[key_a, key_b] = self._alike(a, b, circuits)
        return self._corroborated[key_a, key_b]

    def _alike(self, a: Any, b: Any, circuits: tuple[Any, Any]) -> bool:
        """Whether two nets the comparer identified with nothing carry the
        same shared pin names and connect the same things."""
        from .lvs_pin_anchors import _pin_nets_by_name

        shared = set(_pin_nets_by_name(circuits[0])[0]) & set(
            _pin_nets_by_name(circuits[1])[0]
        )
        return _pin_names(circuits[0], shared, a) == _pin_names(
            circuits[1], shared, b
        ) and _connections(a, self.counterparts) == _connections(b, self.reference_keys)

    def confirms(self, pair: _CascadePair) -> bool:
        """Whether the compare matched ``pair``'s two devices and every
        terminal of one corresponds to a terminal of the other."""
        a, b = pair.layout_device, pair.reference_device
        if _pair_key(a, b) not in self.matched:
            return False
        circuits = (a.circuit(), b.circuit())
        layout, reference = _role_nets(a), _role_nets(b)
        return layout.keys() == reference.keys() and all(
            any(
                all(
                    self._nets_correspond(x, y, circuits)
                    for x, y in zip(nets, order, strict=True)
                )
                for order in permutations(reference[role])
            )
            for role, nets in layout.items()
        )


def _confirmed_pairs(trial: Sequence[_CascadePair], logger: Any) -> list[_CascadePair]:
    """The pairs of ``trial`` the compare behind ``logger`` confirms."""
    evidence = _Evidence(logger)
    return [pair for pair in trial if evidence.confirms(pair)]
