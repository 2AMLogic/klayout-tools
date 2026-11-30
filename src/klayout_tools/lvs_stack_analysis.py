"""Netlist analysis behind ``options.normalize_stacks`` (issue #8191).

:mod:`klayout_tools.lvs_stack_normalise` rewires series chains, folds
parallel stacks and permutes series stages; everything here is the read-only
half it runs on: which nets are reducible nodes, which devices form chains,
how a net without a stable name is keyed, and how a circuit *draws* its
stacks (its plan, the name-independent description that decides whether the
two sides of a circuit pair need reconciling at all).

The vocabulary, in one place:

* *pinned* -- a net with a pin, a subcircuit pin or a non-MOS terminal. Never
  rewired, so a tap, a gate, a pin or a subcircuit pin on a node takes it
  out of every reduction.
* *pure* -- a pinned-free net whose terminals are all source/drain of MOS
  devices of one device class. Candidate node.
* *strict* -- a pure net with exactly two such terminals, on two devices: a
  *chain node*. Nothing else attaches to it, so the order of the devices
  around it cannot matter.
* *chain* -- a path of devices joined through chain nodes between two
  non-chain nodes; the bundle of chains between two nodes is a *bundle*; a
  pure node touched by exactly two bundles is a *series cut*.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterator, Mapping
from math import gcd
from typing import Any, cast

#: Refinement rounds for the signature of a net that has no stable name.
MAX_REFINEMENT_ROUNDS = 16

#: Terminal role per MOS terminal name. S and D share one role because the
#: comparer treats them as interchangeable.
_ROLE = {"S": "SD", "D": "SD", "G": "G", "B": "B"}

_Bundles = dict[tuple[int, int], list["_Chain"]]


class _Dev:
    """One MOS device: its S/D terminal ids and, once the analysis has
    indexed the nets, the net index of each of S/D/G/B (``None`` when the
    terminal is unconnected)."""

    __slots__ = ("obj", "cls", "s_term", "d_term", "nets")

    def __init__(self, obj: Any, cls: Any) -> None:
        self.obj = obj
        self.cls = cls
        self.s_term = cls.terminal_id("S")
        self.d_term = cls.terminal_id("D")
        self.nets: dict[str, int | None] = {name: None for name in _ROLE}

    @property
    def uid(self) -> int:
        return self.obj.id()

    @property
    def eligible(self) -> bool:
        """Both S/D connected, to distinct nets."""
        source, drain = self.nets["S"], self.nets["D"]
        return source is not None and drain not in (None, source)

    def role(self, terminal: int) -> str:
        for name, role in _ROLE.items():
            if self.cls.has_terminal(name) and self.cls.terminal_id(name) == terminal:
                return role
        return "?"

    def term_on(self, net: int) -> int:
        if self.nets["S"] == net:
            return self.s_term
        if self.nets["D"] == net:
            return self.d_term
        raise AssertionError("device is not on that net")


class _Chain:
    """``devs[i]`` joins ``nets[i]`` to ``nets[i+1]`` through ``prev[i]``
    and ``next[i]``, its two S/D terminal ids in that orientation."""

    __slots__ = ("devs", "nets", "prev", "next")

    def __init__(
        self, devs: list[_Dev], nets: list[int], prev: list[int], nxt: list[int]
    ) -> None:
        self.devs = devs
        self.nets = nets
        self.prev = prev
        self.next = nxt

    def reversed(self) -> _Chain:
        return _Chain(
            self.devs[::-1], self.nets[::-1], self.next[::-1], self.prev[::-1]
        )


class _Analysis:
    """Chains, node classes and net keys of one circuit at one instant.

    Nets are identified by an index assigned in one enumeration of the
    circuit: ``Net.cluster_id`` is ``0`` for every net of a netlist KLayout
    has not clustered yet (a SPICE-read reference), and ``kdb.Net`` wrappers
    are not comparable across iterations, so neither is an identity.
    ``net_obj[i]`` is the handle used for rewiring."""

    def __init__(self, circuit: Any, labelled_nets_are_ports: bool = False) -> None:
        """``labelled_nets_are_ports`` (the layout side): a labelled net of a
        cell placed under a top carries its pin label as its name but no
        pin object, so it is keyed by that name like the reference's pin of
        the same name. A SPICE-read reference names every internal net, so
        there only real pins are keyed by name."""
        import klayout.db as kdb

        self.circuit = circuit
        self.devices: dict[int, _Dev] = {}
        for device in circuit.each_device():
            cls = device.device_class()
            if isinstance(cls, kdb.DeviceClassMOS3Transistor):
                self.devices[device.id()] = _Dev(device, cls)
        self._index_nets(labelled_nets_are_ports)
        self.pure = {
            key
            for key, terminals in self.terms.items()
            if len(terminals) >= 2
            and key not in self.pinned
            and all(role == "SD" for _, role in terminals)  # no gate or bulk on it
            and len({dev.cls.name for dev, _ in terminals}) == 1
            and all(dev.eligible for dev, _ in terminals)
            and not any(dev.nets["S"] == key == dev.nets["D"] for dev, _ in terminals)
        }
        self.strict = {
            key
            for key in self.pure
            if len(self.terms[key]) == 2
            and self.terms[key][0][0] is not self.terms[key][1][0]
        }
        self.keys = _net_keys(self.terms, self.pin_names, len(self.net_obj))
        self.chains = self._walk()

    def _index_nets(self, labelled_nets_are_ports: bool) -> None:
        """Number the circuit's nets once, record every net's MOS terminals
        and the names it is a port under, and map each device terminal to
        its net."""
        self.net_obj: list[Any] = []
        self.pinned: set[int] = set()
        self.pin_names: dict[int, list[str]] = {}
        self.terms: dict[int, list[tuple[_Dev, str]]] = {}
        net_of: dict[tuple[int, int], int] = {}
        for net in self.circuit.each_net():
            key = len(self.net_obj)
            self.net_obj.append(net)
            names = self._port_names(net, labelled_nets_are_ports)
            if names:
                self.pin_names[key] = names
                self.pinned.add(key)
            terminals: list[tuple[_Dev, str]] = []
            if net.subcircuit_pin_count():
                self.pinned.add(key)
            for term in net.each_terminal():
                dev = self.devices.get(term.device().id())
                if dev is None:
                    self.pinned.add(key)  # a non-MOS terminal: never a node
                    continue
                terminals.append((dev, dev.role(term.terminal_id())))
                net_of[(dev.uid, term.terminal_id())] = key
            self.terms[key] = terminals
        for dev in self.devices.values():
            for name in _ROLE:
                if dev.cls.has_terminal(name):
                    dev.nets[name] = net_of.get((dev.uid, dev.cls.terminal_id(name)))

    @staticmethod
    def _port_names(net: Any, labelled_nets_are_ports: bool) -> list[str]:
        """The upper-cased names ``net`` is a port under; ``[]`` when it is
        an internal node."""
        if net.pin_count():
            return [(ref.pin().name() or "").strip().upper() for ref in net.each_pin()]
        if labelled_nets_are_ports and (net.name or "").strip():
            return [net.name.strip().upper()]
        return []

    def net(self, key: int) -> Any:
        return self.net_obj[key]

    def _walk(self) -> list[_Chain]:
        """Every eligible MOS device, grouped into the chain it belongs to."""
        visited: set[int] = set()
        chains: list[_Chain] = []
        for dev in self.devices.values():
            if dev.uid in visited or not dev.eligible:
                continue
            visited.add(dev.uid)
            forward = self._extend(dev, dev.nets["D"], visited)
            backward = self._extend(dev, dev.nets["S"], visited)
            if forward is None or backward is None:
                continue  # a ring of chain nodes: no end to order the ring from
            chains.append(self._chain(dev, backward[::-1], forward))
        return chains

    @staticmethod
    def _chain(dev: _Dev, back: list, forward: list) -> _Chain:
        """The chain through ``dev``, read from the far end of the ``back``
        steps (outermost first) to the far end of the ``forward`` steps. A
        step is ``(device, near net, far net)`` with ``near`` the end closer
        to ``dev``."""
        devs = [step[0] for step in back] + [dev] + [step[0] for step in forward]
        nets = (
            [step[2] for step in back]
            + [dev.nets["S"], dev.nets["D"]]
            + [step[2] for step in forward]
        )
        prev = (
            [step[0].term_on(step[2]) for step in back]
            + [dev.s_term]
            + [step[0].term_on(step[1]) for step in forward]
        )
        nxt = (
            [step[0].term_on(step[1]) for step in back]
            + [dev.d_term]
            + [step[0].term_on(step[2]) for step in forward]
        )
        return _Chain(devs, nets, prev, nxt)

    def _extend(
        self, dev: _Dev, net: int | None, visited: set[int]
    ) -> list[tuple[_Dev, int, int]] | None:
        """Steps ``(device, near net, far net)`` walked away from ``dev``
        through chain nodes; ``None`` when the walk closes a ring."""
        steps: list[tuple[_Dev, int, int]] = []
        while net in self.strict:
            first, second = (entry[0] for entry in self.terms[net])
            other = second if first is dev else first
            if other.uid in visited:
                return None
            visited.add(other.uid)
            far = other.nets["D"] if other.nets["S"] == net else other.nets["S"]
            # A chain node's devices are all `eligible`, so `far` is a net.
            steps.append((other, net, cast(int, far)))
            dev, net = other, far
        return steps


def _other_terminals(dev: _Dev, net: int, role: str) -> list[tuple[str, int | None]]:
    """``(role, net)`` of every terminal of ``dev`` but the one it has on
    ``net`` in ``role``."""
    entries = [
        (_ROLE[name], dev.nets[name])
        for name in _ROLE
        if name != "B" or dev.cls.has_terminal("B")
    ]
    entries.remove((role, net))
    return entries


def _hash(value: Any) -> str:
    return hashlib.blake2b(repr(value).encode(), digest_size=8).hexdigest()


def _net_keys(
    terms: Mapping[int, list[tuple[_Dev, str]]],
    pin_names: Mapping[int, list[str]],
    net_count: int,
) -> dict[int, tuple]:
    """``{net index: key}``. A pin net keys by its pin names (a pin that
    KLayout's ``join_nets`` renamed to ``"VSS,vsubs"`` keys by the first);
    a net with no stable name by a refinement signature of its
    neighbourhood, iterated until the partition stops splitting.

    In that signature a neighbouring pin contributes only ``("pin",)``, never
    its names: the two sides legitimately disagree about pin names (the
    FinFET bulk policy leaves the layout substrate pin aliased onto ``VSS``),
    and letting a renamed pin cascade through every net next to it would give
    corresponding internal nets different keys. Without the names the
    signature is isomorphism-invariant, so corresponding nets on the two
    sides always receive the same key; at worst two different nets tie, which
    leaves their chain in its drawn order."""
    keys: dict[int, tuple] = {}
    context: dict[int, tuple] = {}
    for key in range(net_count):
        if key in pin_names:
            names = tuple(sorted({pin.split(",")[0] for pin in pin_names[key] if pin}))
            keys[key], context[key] = ("pin", names), ("pin",)
        else:
            context[key] = keys[key] = (
                "net",
                _hash(
                    tuple(
                        sorted((dev.cls.name, role) for dev, role in terms.get(key, ()))
                    )
                ),
            )
    for _ in range(MAX_REFINEMENT_ROUNDS):
        refined: dict[int, tuple] = {}
        context_refined: dict[int, tuple] = {}
        for key in keys:
            if key in pin_names:
                refined[key], context_refined[key] = keys[key], ("pin",)
                continue
            items = []
            for dev, role in terms.get(key, ()):
                others = sorted(
                    (r2, context[n2])
                    for r2, n2 in _other_terminals(dev, key, role)
                    if n2 is not None
                )
                items.append((dev.cls.name, role, tuple(others)))
            context_refined[key] = refined[key] = (
                "net",
                _hash(tuple(sorted(items))),
            )
        if len(set(context_refined.values())) == len(set(context.values())):
            return refined
        keys, context = refined, context_refined
    return keys


def _net_key(analysis: _Analysis, net: int | None) -> tuple:
    return analysis.keys[net] if net is not None else ("unconnected",)


def _dev_key(analysis: _Analysis, dev: _Dev) -> tuple:
    """Class, gate key and the compared parameters -- parameters rounded,
    because the reference's ``l=20n`` reaches um through a float rescale that
    differs from the extractor's value by float noise."""
    params = tuple(
        round(dev.obj.parameter(name), 6) if dev.cls.has_parameter(name) else 0.0
        for name in ("L", "NFIN")
    )
    return (dev.cls.name, _net_key(analysis, dev.nets["G"]), *params)


def _end_keys(analysis: _Analysis, chain: _Chain) -> tuple[tuple, tuple]:
    lo, hi = (analysis.keys[net] for net in (chain.nets[0], chain.nets[-1]))
    return (lo, hi) if lo <= hi else (hi, lo)


def _orient(analysis: _Analysis, chain: _Chain) -> _Chain:
    """The chain read from its canonical end: the end net with the smaller
    key, else the orientation whose device keys sort first."""
    lo, hi = (analysis.keys[net] for net in (chain.nets[0], chain.nets[-1]))
    if lo != hi:
        return chain if lo < hi else chain.reversed()
    forward = [_dev_key(analysis, dev) for dev in chain.devs]
    return chain if forward <= forward[::-1] else chain.reversed()


def _fin_ratio(chain: _Chain) -> tuple[int, ...]:
    """Parallel branches share midpoint voltages only when their fin counts
    are proportional at every position. An empty ratio forbids a fold."""
    fins = []
    for dev in chain.devs:
        if not dev.cls.has_parameter("NFIN"):
            return ()
        width = dev.obj.parameter("NFIN")
        if width <= 0 or not width.is_integer():
            return ()
        fins.append(int(width))
    divisor = gcd(*fins)
    return tuple(width // divisor for width in fins)


def _fold_groups(analysis: _Analysis) -> dict[tuple, list[_Chain]]:
    """Chains with at least one internal node, grouped into parallel copies:
    same two end nets, same device class and ``L`` per position, and the same
    gate and bulk *net* per position (never merely the same key: two nets
    with equal signatures can still carry different signals, as the two
    cross-coupled nodes of a latch do)."""
    groups: dict[tuple, list[_Chain]] = {}
    for chain in analysis.chains:
        if len(chain.devs) < 2:
            continue
        oriented = _orient(analysis, chain)
        ratio = _fin_ratio(oriented)
        if not ratio:
            continue
        signature = (
            ratio,
            oriented.nets[0],
            oriented.nets[-1],
            tuple(
                (dev.cls.name, _dev_key(analysis, dev)[2], dev.nets["G"], dev.nets["B"])
                for dev in oriented.devs
            ),
        )
        groups.setdefault(signature, []).append(oriented)
    return groups


def _bundle_key(analysis: _Analysis, bundle: list[_Chain]) -> tuple:
    return tuple(
        sorted(
            tuple(_dev_key(analysis, dev) for dev in _orient(analysis, chain).devs)
            for chain in bundle
        )
    )


def _stage_paths(
    analysis: _Analysis,
) -> Iterator[tuple[list[int], list[tuple[int, int]], _Bundles]]:
    """``(path nodes, bundles along it, every bundle)`` for each path that
    runs from one non-cut node through one or more series cuts to another,
    read from its canonical end (the end net with the smaller key, else the
    end from which the bundle keys sort first)."""
    bundles: _Bundles = {}
    neighbours: dict[int, set[int]] = {}
    for chain in analysis.chains:
        lo, hi = chain.nets[0], chain.nets[-1]
        bundles.setdefault((lo, hi) if lo < hi else (hi, lo), []).append(chain)
        neighbours.setdefault(lo, set()).add(hi)
        neighbours.setdefault(hi, set()).add(lo)
    cuts = {
        key
        for key, near in neighbours.items()
        if key in analysis.pure - analysis.strict and len(near) == 2
    }
    seen: set[tuple] = set()
    for start in sorted(neighbours):
        if start in cuts:
            continue
        for first in sorted(neighbours[start]):
            path = [start]
            sequence: list[tuple[int, int]] = []
            prev, current = start, first
            while True:
                sequence.append((prev, current) if prev < current else (current, prev))
                if current not in cuts:
                    break
                (nxt,) = [n for n in neighbours[current] if n != prev]
                path.append(current)
                prev, current = current, nxt
            path.append(current)
            if current is start or len(path) < 3:
                continue
            ends = (analysis.keys[path[0]], analysis.keys[path[-1]])
            keys = [_bundle_key(analysis, bundles[b]) for b in sequence]
            if ends[::-1] < ends or (ends[0] == ends[1] and keys[::-1] < keys):
                path, sequence = path[::-1], sequence[::-1]
            if tuple(sequence) not in seen:
                seen.add(tuple(sequence))
                yield path, sequence, bundles


def _plan(analysis: _Analysis) -> tuple:
    """How the circuit draws its stacks, in name-independent terms: every
    multi-device chain with its end keys and the device keys in drawn order,
    every group of parallel copies, and every series-stage path with its
    bundles in drawn order. Corresponding circuits of two isomorphic
    netlists get equal plans; a plan differs exactly where the normalisation
    has something to reconcile."""
    chains: Counter = Counter()
    for chain in analysis.chains:
        if len(chain.devs) >= 2:
            oriented = _orient(analysis, chain)
            drawn = tuple(_dev_key(analysis, dev) for dev in oriented.devs)
            chains[(_end_keys(analysis, oriented), drawn)] += 1
    groups: Counter = Counter()
    for copies in _fold_groups(analysis).values():
        if len(copies) > 1:
            first = copies[0]
            shape = tuple(
                (
                    dev.cls.name,
                    _dev_key(analysis, dev)[2],
                    _net_key(analysis, dev.nets["G"]),
                    _net_key(analysis, dev.nets["B"]),
                )
                for dev in first.devs
            )
            groups[(_end_keys(analysis, first), shape, len(copies))] += 1
    stages = sorted(
        (
            tuple(sorted(_bundle_key(analysis, bundles[b]) for b in sequence)),
            tuple(_bundle_key(analysis, bundles[b]) for b in sequence),
        )
        for _, sequence, bundles in _stage_paths(analysis)
    )
    return (tuple(sorted(chains.items())), tuple(sorted(groups.items())), tuple(stages))
