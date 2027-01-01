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
snapshot (:mod:`klayout_tools.lvs_combine_replay`), keeping the membership only
where the replay reproduces what KLayout did.

:mod:`klayout_tools.lvs_combine_evidence` turns a lineage into the
``details.constituents`` / ``details.combined_parameters`` a finding carries.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from .lvs_combine_origin import DeviceKey, stamp_origin
from .lvs_combine_replay import (
    FoldCircuit,
    FoldClass,
    FoldDevice,
    FoldNet,
    ResistorUnit,
    pure_parallel,
    pure_series,
    replay,
)
from .lvs_device_identity import device_members, record_fold_members

#: ``(surviving device) -> the devices folded into it``, each named as in the
#: netlist the combine started from (:mod:`~klayout_tools.lvs_combine_origin`):
#: the survivor first, then the absorbed devices sorted by name. Only folds
#: appear.
Lineage = dict[DeviceKey, tuple[DeviceKey, ...]]
ParallelResistorFolds = dict[DeviceKey, tuple[ResistorUnit, ...]]
#: ``(surviving resistor) -> N``, the devices of its pure series chain.
SeriesResistorFolds = dict[DeviceKey, int]


class SideLineage(NamedTuple):
    """One side's lineage: its folds, and the circuits whose replay reproduced
    KLayout's own result. A device of a verified circuit that is not in
    ``folds`` is known not to have folded; elsewhere nothing is known.
    ``parallel_resistors`` holds the original unit parameters for each
    verified pure parallel resistor fold, in the same order as ``folds``;
    ``series_resistors`` counts each verified pure series resistor chain."""

    folds: Lineage
    verified: frozenset[str]
    parallel_resistors: ParallelResistorFolds
    series_resistors: SeriesResistorFolds


_SIDES = ("layout", "reference")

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
) -> dict[str, FoldCircuit]:
    """Every circuit of ``netlist`` (or ``circuit_name`` alone) as
    ``combine_devices()`` is about to see it, keyed by circuit name;
    ``name_device`` gives each device's origin. Devices of a class the fold
    cannot act on are kept (they still occupy their nets) and never fold."""
    import klayout.db as kdb

    classes = _combinable_classes(netlist, device_classes)
    combiners = {cls.name: combiner for cls, combiner in classes}
    resistors = {
        cls.name for cls, _ in classes if isinstance(cls, kdb.DeviceClassResistor)
    }
    circuits: dict[str, FoldCircuit] = {}
    for circuit in netlist.each_circuit():
        if circuit_name is not None and circuit.name != circuit_name:
            continue
        state = FoldCircuit(circuit.name)
        by_id: dict[int, FoldDevice] = {}
        on_net = _terminal_nets(circuit)
        for device in circuit.each_device():
            device_class = device.device_class()
            is_mos = combiners.get(device_class.name) in ("mos3", "mos4")
            entry = FoldDevice(
                device.id(),
                (circuit.name, device_class.name, device.expanded_name()),
                name_device(device),
                _terminals_of(device, device_class, on_net),
                device.parameter("L")
                if is_mos and device_class.has_parameter("L")
                else 0.0,
                sum(1 for _ in device.each_combined_abstract()),
                device_members(device),
            )
            state.devices.append(entry)
            by_id[entry.id] = entry
            # Capture units on this attempt. A separate Netlist.dup() compacts
            # ids after ignored cells are removed, so $3 can name another unit.
            if device_class.name in resistors:
                state.resistors[entry.id] = ResistorUnit(
                    device.parameter("R"), device.parameter("L"), device.parameter("W")
                )
        for net in circuit.each_net():
            attached = FoldNet(net.pin_count(), net.subcircuit_pin_count())
            for terminal in net.each_terminal():
                attached.terminals.append(
                    (by_id[terminal.device().id()], terminal.terminal_id())
                )
            state.nets.append(attached)
        present = {device.class_name for device in state.devices}
        state.classes = [
            FoldClass(cls.name, combiner, len(cls.terminal_definitions()))
            for cls, combiner in classes
            if cls.name in present
        ]
        circuits[circuit.name] = state
    return circuits


def _terminal_nets(circuit: Any) -> dict[tuple[int, int], int]:
    """``(device id, terminal id) -> net`` for every connected terminal of
    ``circuit``, a net being its position in ``each_net()``. The fold empties
    nets but neither removes nor reorders them, so the position names the same
    net before and after it. Neither the name nor ``cluster_id`` does: two
    placements of a labelled cell flatten to two nets of one name, and
    ``Netlist.flatten()`` leaves every net it copies at cluster 0."""
    return {
        (terminal.device().id(), terminal.terminal_id()): index
        for index, net in enumerate(circuit.each_net())
        for terminal in net.each_terminal()
    }


def _terminals_of(
    device: Any, device_class: Any, on_net: dict[tuple[int, int], int]
) -> list[int | None]:
    return [
        on_net.get((device.id(), terminal.id()))
        for terminal in device_class.terminal_definitions()
    ]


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
        self._input: dict[str, FoldCircuit] = {}
        self.discard()

    def before(self, candidate: Any, device_classes: list[str] | None) -> None:
        self._input = capture_fold_input(candidate, device_classes)

    def after(self, side: str, candidate: Any) -> None:
        self.sides[side] = fold_lineage(self._input, candidate)
        record_fold_members(self._input, candidate, self.sides[side].verified)

    def discard(self) -> None:
        self.sides = {side: SideLineage({}, frozenset(), {}, {}) for side in _SIDES}


def fold_lineage(fold_input: dict[str, FoldCircuit], combined: Any) -> SideLineage:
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
    parallel_resistors: ParallelResistorFolds = {}
    series_resistors: SeriesResistorFolds = {}
    verified = set()
    for state in fold_input.values():
        replay(state)
        if not _reproduced(state, circuits.get(state.name)):
            continue
        verified.add(state.name)
        for device in state.devices:
            if not device.alive or not device.absorbed:
                continue
            key = device.reported()
            group = (device, *sorted(device.absorbed, key=lambda d: d.origin))
            folds[key] = tuple(member.reported() for member in group)
            if device.id not in state.resistors:
                continue
            if pure_parallel(device):
                parallel_resistors[key] = tuple(
                    state.resistors[member.id] for member in group
                )
            elif pure_series(device):
                series_resistors[key] = len(group)
    return SideLineage(folds, frozenset(verified), parallel_resistors, series_resistors)


def _reproduced(state: FoldCircuit, circuit: Any) -> bool:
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
    on_net = _terminal_nets(circuit)
    for device in actual:
        expected = survivors[device.id()]
        absorbed = sum(1 for _ in device.each_combined_abstract())
        if (
            device.device_class().name != expected.class_name
            or device.expanded_name() != expected.key[2]
            or absorbed != expected.prior + len(expected.absorbed)
            or _terminals_of(device, device.device_class(), on_net)
            != expected.terminals
        ):
            return False
    return True
