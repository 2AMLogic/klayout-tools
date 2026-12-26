"""Fold lineage for the whole-netlist ``options.combine_devices`` (issue #9208).

A ``klt lvs`` report made with ``options.combine_devices: true`` names a
device in ``device.unmatched`` / ``device.property`` by its **post-combine**
id: the survivor of a ``klayout.db.Netlist.combine_devices()`` fold. The
survivor keeps its own pre-combine name while the devices folded into it are
deleted, so one reported id stands for every device the fold absorbed, and
that id names a different device in ``klt extract``'s netlist for the same
layout or in the netlist ``options.keep_extracted`` retained. KLayout counts
each fold on the survivor (``Device.each_combined_abstract()``) but stores no
name there, and ``Netlist.assign()`` drops the record, so the lineage is
collected here from the accepted attempt before it is adopted.

:class:`FoldLineage` is that attempt's record. ``before`` snapshots every
circuit as the fold is about to see it and ``after`` replays the fold on the
snapshot, keeping the membership only where the replay reproduces what
KLayout did. The replay (:func:`_replay`) follows KLayout's
``Circuit::combine_devices()`` and the combiners of
``dbNetlistDeviceClasses.cc`` (0.30.13) and tracks connectivity alone: no
built-in combiner lets a parameter steer the *structure* of a fold (MOS gate
length is the one parameter a combiner reads, and none changes it).

:mod:`klayout_tools.lvs_combine_evidence` turns a lineage into the
``details.constituents`` / ``details.combined_parameters`` a finding carries.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from .lvs_combine_origin import DeviceKey, stamp_origin
from .lvs_device_identity import device_members, record_fold_members

#: ``(surviving device) -> the devices folded into it``, each named as in the
#: netlist the combine started from (:mod:`~klayout_tools.lvs_combine_origin`):
#: the survivor first, then the absorbed devices sorted by name. Only folds
#: appear.
Lineage = dict[DeviceKey, tuple[DeviceKey, ...]]


class SideLineage(NamedTuple):
    """One side's lineage: its folds, and the circuits whose replay reproduced
    KLayout's own result. A device of a verified circuit that is not in
    ``folds`` is known not to have folded; elsewhere nothing is known."""

    folds: Lineage
    verified: frozenset[str]


_SIDES = ("layout", "reference")

#: ``abs(L_a - L_b)`` below this is KLayout's "gate lengths are identical".
_MOS_LENGTH_TOLERANCE = 1e-6

#: The built-in device classes a fold can involve, most specific first (the
#: Python bindings subclass: ``DeviceClassMOS4Transistor`` is a
#: ``DeviceClassMOS3Transistor``). The string names the combiner a replay applies.
_COMBINERS: tuple[tuple[str, str], ...] = (
    ("DeviceClassResistorWithBulk", "bulk"),
    ("DeviceClassCapacitorWithBulk", "bulk"),
    ("DeviceClassResistor", "two_terminal"),
    ("DeviceClassCapacitor", "two_terminal"),
    ("DeviceClassInductor", "two_terminal"),
    ("DeviceClassDiode", "diode"),
    ("DeviceClassMOS4Transistor", "mos4"),
    ("DeviceClassMOS3Transistor", "mos3"),
    ("DeviceClassBJT4Transistor", "bjt4"),
    ("DeviceClassBJT3Transistor", "bjt3"),
)


class _Class(NamedTuple):
    """A device class the fold may act on: its name, its combiner and the
    number of terminals it declares."""

    name: str
    combiner: str
    terminals: int


class _Device:
    """One device through the replay: its KLayout ``Device.id()`` (stable for
    a survivor across the fold), its key, its ``origin`` name, ``terminals``,
    the net on each terminal id (``None`` for an unconnected one; a series fold
    reroutes it), ``prior``, how many devices it had absorbed before the capture
    (KLayout counts them but keeps no name), and its ``device_members`` then."""

    __slots__ = (
        "id",
        "key",
        "class_name",
        "origin",
        "terminals",
        "length",
        "prior",
        "members",
        "alive",
        "absorbed",
    )

    def __init__(
        self,
        device_id: int,
        key: DeviceKey,
        origin: str,
        terminals: list[str | None],
        length: float,
        prior: int,
        members: list[dict[str, Any]] | None,
    ) -> None:
        self.id = device_id
        self.key = key
        self.class_name = key[1]
        self.origin = origin
        self.terminals = terminals
        self.length = length
        self.prior = prior
        self.members = members
        self.alive = True
        self.absorbed: list[_Device] = []

    def reported(self) -> DeviceKey:
        return (self.key[0], self.key[1], self.origin)


class _Net:
    """One net: its pin counts and its terminals in connection order -- the
    order KLayout's ``attached_two_devices`` reads the two devices of an
    internal node from. A fold appends a rerouted terminal and erases the
    absorbed device's."""

    __slots__ = ("pins", "subcircuit_pins", "terminals")

    def __init__(self, pins: int, subcircuit_pins: int) -> None:
        self.pins = pins
        self.subcircuit_pins = subcircuit_pins
        self.terminals: list[tuple[_Device, int]] = []

    def is_internal(self) -> bool:
        return not self.pins and not self.subcircuit_pins and len(self.terminals) == 2


class _Circuit:
    """One circuit before the fold: the classes it instantiates in netlist
    order, and every device and net in the order KLayout iterates them."""

    __slots__ = ("name", "devices", "nets", "classes")

    def __init__(self, name: str) -> None:
        self.name = name
        self.devices: list[_Device] = []
        self.nets: dict[str, _Net] = {}
        self.classes: list[_Class] = []


def _combiner_of(device_class: Any, kdb: Any) -> str | None:
    for class_name, combiner in _COMBINERS:
        if isinstance(device_class, getattr(kdb, class_name)):
            return combiner
    return None


def _combinable_classes(
    netlist: Any, device_classes: list[str] | None
) -> list[tuple[Any, str]]:
    """``[(device class, combiner)]`` the fold may act on, in the netlist's
    own class order -- the order the replay must follow. A list-valued
    ``options.combine_devices`` has had both combination flags of every class
    it leaves out cleared, so those are dropped; so are classes with no
    built-in combiner, which never fold."""
    import klayout.db as kdb

    wanted = (
        None if device_classes is None else {name.lower() for name in device_classes}
    )
    classes = []
    for device_class in netlist.each_device_class():
        combiner = _combiner_of(device_class, kdb)
        if combiner is None or (
            wanted is not None and device_class.name.lower() not in wanted
        ):
            continue
        classes.append((device_class, combiner))
    return classes


def capture_fold_input(
    netlist: Any,
    device_classes: list[str] | None,
    circuit_name: str | None = None,
    name_device: Callable[[Any], str] = stamp_origin,
) -> dict[str, _Circuit]:
    """Every circuit of ``netlist`` (or ``circuit_name`` alone) as
    ``combine_devices()`` is about to see it, keyed by circuit name;
    ``name_device`` gives each device's origin. Devices of a class the fold
    cannot act on are kept (they still occupy their nets) and never fold."""
    classes = _combinable_classes(netlist, device_classes)
    combiners = {cls.name: combiner for cls, combiner in classes}
    circuits: dict[str, _Circuit] = {}
    for circuit in netlist.each_circuit():
        if circuit_name is not None and circuit.name != circuit_name:
            continue
        state = _Circuit(circuit.name)
        by_id: dict[int, _Device] = {}
        for device in circuit.each_device():
            device_class = device.device_class()
            is_mos = combiners.get(device_class.name) in ("mos3", "mos4")
            entry = _Device(
                device.id(),
                (circuit.name, device_class.name, device.expanded_name()),
                name_device(device),
                _terminals_of(device, device_class),
                device.parameter("L")
                if is_mos and device_class.has_parameter("L")
                else 0.0,
                sum(1 for _ in device.each_combined_abstract()),
                device_members(device),
            )
            state.devices.append(entry)
            by_id[device.id()] = entry
        for net in circuit.each_net():
            state.nets[net.expanded_name()] = _Net(
                net.pin_count(), net.subcircuit_pin_count()
            )
        for net in circuit.each_net():
            for terminal in net.each_terminal():
                state.nets[net.expanded_name()].terminals.append(
                    (by_id[terminal.device().id()], terminal.terminal_id())
                )
        present = {device.class_name for device in state.devices}
        state.classes = [
            _Class(cls.name, combiner, len(cls.terminal_definitions()))
            for cls, combiner in classes
            if cls.name in present
        ]
        circuits[circuit.name] = state
    return circuits


def _terminals_of(device: Any, device_class: Any) -> list[str | None]:
    terminals = []
    for terminal in device_class.terminal_definitions():
        net = device.net_for_terminal(terminal.id())
        terminals.append(net.expanded_name() if net is not None else None)
    return terminals


class FoldLineage:
    """The fold lineage of one ``klt lvs`` run, one :class:`Lineage` per side.

    ``before`` is called for each combine attempt on the candidate about to
    fold; ``after`` on the attempt that succeeded, before its result is
    adopted. A failed attempt's snapshot is simply overwritten, and the
    symmetric degrade (issue #1370) discards the whole record through
    :meth:`discard`.
    """

    def __init__(self) -> None:
        self.sides: dict[str, SideLineage] = {}
        self._input: dict[str, _Circuit] = {}
        self.discard()

    def before(self, candidate: Any, device_classes: list[str] | None) -> None:
        self._input = capture_fold_input(candidate, device_classes)

    def after(self, side: str, candidate: Any) -> None:
        self.sides[side] = fold_lineage(self._input, candidate)
        record_fold_members(self._input, candidate, self.sides[side].verified)

    def discard(self) -> None:
        self.sides = {side: SideLineage({}, frozenset()) for side in _SIDES}


def fold_lineage(fold_input: dict[str, _Circuit], combined: Any) -> SideLineage:
    """The fold ``combined`` just underwent, read against ``fold_input``
    (captured from the same object before the fold and before any
    ``Netlist.assign()``).

    Each circuit is replayed from its captured state. Where the replay's
    survivors, each survivor's absorbed count (on top of the fold history it
    arrived with) and each survivor's terminal connectivity equal KLayout's
    own result, the replay's membership is that fold's and the circuit is
    ``verified``; any other circuit contributes nothing, so a fold is
    reported only when it is known and never guessed.
    """
    circuits = {circuit.name: circuit for circuit in combined.each_circuit()}
    folds: Lineage = {}
    verified = set()
    for state in fold_input.values():
        _replay(state)
        if _reproduced(state, circuits.get(state.name)):
            verified.add(state.name)
            for device in state.devices:
                if device.alive and device.absorbed:
                    absorbed = sorted(device.absorbed, key=lambda d: d.origin)
                    folds[device.reported()] = (
                        device.reported(),
                        *(other.reported() for other in absorbed),
                    )
    return SideLineage(folds, frozenset(verified))


def _replay(state: _Circuit) -> None:
    """Fold ``state`` in place the way ``Circuit::combine_devices()`` does:
    per class, a parallel then a serial pass, repeated until neither folds."""
    for cls in state.classes:
        folded = True
        while folded:
            folded = _parallel_pass(state, cls)
            folded = _serial_pass(state, cls) or folded


def _parallel_pass(state: _Circuit, cls: _Class) -> bool:
    """``Circuit::combine_parallel_devices``: same-class devices on the same
    nets are candidates in device order, and each survivor folds every later
    candidate it can."""
    groups: dict[tuple[str, ...], list[_Device]] = {}
    for device in state.devices:
        if device.alive and device.class_name == cls.name:
            key = tuple(sorted({net for net in device.terminals if net is not None}))
            groups.setdefault(key, []).append(device)
    folded = False
    for candidates in groups.values():
        i = 0
        while i < len(candidates) - 1:
            j = i + 1
            while j < len(candidates):
                if _folds(cls.combiner, candidates[i], candidates[j], state.nets):
                    _absorb(state, candidates[i], candidates[j])
                    del candidates[j]
                    folded = True
                else:
                    j += 1
            i += 1
    return folded


def _serial_pass(state: _Circuit, cls: _Class) -> bool:
    """``Circuit::combine_serial_devices``: two same-class devices alone on
    an internal node are candidates, read in the node's own terminal order."""
    folded = False
    for net in state.nets.values():
        pair = _attached_pair(net, cls.name)
        if pair is None or len(_other_nets(pair, state)) > cls.terminals:
            continue
        if _folds(cls.combiner, pair[0], pair[1], state.nets):
            _absorb(state, pair[0], pair[1])
            folded = True
    return folded


def _attached_pair(net: _Net, class_name: str) -> tuple[_Device, _Device] | None:
    """``attached_two_devices``: the two devices on an internal node of
    ``class_name``, in terminal order, or ``None`` when the node is anything
    else."""
    if net.pins or len(net.terminals) != 2:
        return None
    first, second = (device for device, _ in net.terminals)
    if (
        first is second
        or first.class_name != class_name
        or second.class_name != class_name
    ):
        return None
    return first, second


def _other_nets(pair: tuple[_Device, _Device], state: _Circuit) -> set[str]:
    """``other_nets``: the candidate pair's nets other than their own shared
    internal nodes -- the serial pass folds only while they fit the class's
    terminals."""
    names = set()
    for device in pair:
        for name in device.terminals:
            if name is None:
                continue
            attached = _attached_pair(state.nets[name], device.class_name)
            if attached != pair and attached != pair[::-1]:
                names.add(name)
    return names


def _folds(
    combiner: str, survivor: _Device, other: _Device, nets: dict[str, _Net]
) -> bool:
    """Whether the combiner folds ``other`` into ``survivor``, applying the
    terminal reroutes KLayout makes on the survivor."""
    if combiner == "diode":
        return survivor.terminals[:2] == other.terminals[:2]
    if combiner in ("mos3", "mos4"):
        return _mos_folds(combiner, survivor, other)
    if combiner in ("bjt3", "bjt4"):
        same = survivor.terminals[:3] == other.terminals[:3]
        return same and (
            combiner == "bjt3" or survivor.terminals[3] == other.terminals[3]
        )
    return _two_terminal_folds(combiner, survivor, other, nets)


def _mos_folds(combiner: str, survivor: _Device, other: _Device) -> bool:
    source, gate, drain = survivor.terminals[:3]
    other_source, other_gate, other_drain = other.terminals[:3]
    parallel = (source == other_source and drain == other_drain) or (
        source == other_drain and drain == other_source
    )
    common = gate == other_gate and (
        combiner == "mos3" or survivor.terminals[3] == other.terminals[3]
    )
    return (
        parallel
        and common
        and abs(survivor.length - other.length) < _MOS_LENGTH_TOLERANCE
    )


def _two_terminal_folds(
    combiner: str, survivor: _Device, other: _Device, nets: dict[str, _Net]
) -> bool:
    """``TwoTerminalDeviceCombiner`` (resistors, capacitors, inductors and
    the with-bulk flavours): parallel first, then series through either
    internal node, which reroutes the survivor's terminal on that node."""
    a1, a2 = survivor.terminals[0], survivor.terminals[1]
    b1, b2 = other.terminals[0], other.terminals[1]
    if combiner == "bulk" and survivor.terminals[2] != other.terminals[2]:
        return False
    if (a1 == b1 and a2 == b2) or (a1 == b2 and a2 == b1):
        return True
    if a2 is not None and (a2 == b1 or a2 == b2) and nets[a2].is_internal():
        _reroute(survivor, 1, b2 if a2 == b1 else b1, nets)
        return True
    if a1 is not None and (a1 == b1 or a1 == b2) and nets[a1].is_internal():
        _reroute(survivor, 0, b2 if a1 == b1 else b1, nets)
        return True
    return False


def _reroute(
    survivor: _Device, terminal_id: int, name: str | None, nets: dict[str, _Net]
) -> None:
    """``Device.reroute_terminal``: the survivor's terminal takes over the
    absorbed device's other net, moving to the end of that net's terminals
    (``connect_terminal`` leaves a terminal already on the net in place)."""
    previous = survivor.terminals[terminal_id]
    if previous == name:
        return
    if previous is not None:
        nets[previous].terminals.remove((survivor, terminal_id))
    if name is not None:
        nets[name].terminals.append((survivor, terminal_id))
    survivor.terminals[terminal_id] = name


def _absorb(state: _Circuit, survivor: _Device, other: _Device) -> None:
    """``join_device`` plus deletion: the survivor takes over the absorbed
    device's own absorbed list, and the absorbed device leaves its nets."""
    survivor.absorbed.append(other)
    survivor.absorbed.extend(other.absorbed)
    survivor.prior += other.prior
    other.absorbed = []
    other.prior = 0
    other.alive = False
    for terminal_id, name in enumerate(other.terminals):
        if name is not None:
            state.nets[name].terminals.remove((other, terminal_id))
    other.terminals = [None] * len(other.terminals)


def _reproduced(state: _Circuit, circuit: Any) -> bool:
    """Whether the replay of ``state`` equals the fold KLayout performed on
    ``circuit``: the same surviving devices, each with the same absorbed
    count (its prior history included) and the same net on every terminal.
    Devices whose names collide (one class naming two devices alike) fail the
    check: a lineage keyed by such a name could name the wrong device."""
    if circuit is None:
        return False
    survivors = {device.id: device for device in state.devices if device.alive}
    actual = list(circuit.each_device())
    keys = [device.key for device in survivors.values()]
    named = {device.reported() for device in state.devices}
    if (
        len(actual) != len(survivors)
        or len(set(keys)) != len(keys)
        or len(named) != len(state.devices)
    ):
        return False
    if {device.id() for device in actual} != set(survivors):
        return False
    for device in actual:
        expected = survivors[device.id()]
        absorbed = sum(1 for _ in device.each_combined_abstract())
        if (
            device.device_class().name != expected.class_name
            or device.expanded_name() != expected.key[2]
            or absorbed != expected.prior + len(expected.absorbed)
            or _terminals_of(device, device.device_class()) != expected.terminals
        ):
            return False
    return True
