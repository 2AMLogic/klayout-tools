"""The structure of a ``combine_devices()`` fold, replayed on a snapshot.

:mod:`klayout_tools.lvs_combine_lineage` snapshots each circuit as a
:class:`FoldCircuit`, calls :func:`replay` and compares the result with
KLayout's own. The replay follows KLayout's ``Circuit::combine_devices()`` and
the combiners of ``dbNetlistDeviceClasses.cc`` (0.30.13) and tracks
connectivity alone: no built-in combiner lets a parameter steer the
*structure* of a fold (MOS gate length is the one parameter a combiner reads,
and none changes it). A net is its position in ``Circuit.each_net()``, never
its name: a flattened layout holds one net per placement of a labelled cell,
all with the same name.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from .lvs_combine_origin import DeviceKey

#: ``abs(L_a - L_b)`` below this is KLayout's "gate lengths are identical".
_MOS_LENGTH_TOLERANCE = 1e-6


class FoldClass(NamedTuple):
    """A device class the fold may act on: its name, its combiner and the
    number of terminals it declares."""

    name: str
    combiner: str
    terminals: int


class FoldDevice:
    """One device through the replay: its KLayout ``Device.id()`` (stable for
    a survivor across the fold), its key, its ``origin`` name, ``terminals``,
    the net on each terminal id (``None`` for an unconnected one; a series fold
    reroutes it and sets ``series``, a parallel fold of a two-terminal class
    sets ``parallel``), ``prior``, how many devices it had absorbed before the
    capture (KLayout counts them but keeps no name), and its ``device_members``
    then."""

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
        "series",
        "parallel",
    )

    def __init__(
        self,
        device_id: int,
        key: DeviceKey,
        origin: str,
        terminals: list[int | None],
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
        self.absorbed: list[FoldDevice] = []
        self.series = False
        self.parallel = False

    def reported(self) -> DeviceKey:
        return (self.key[0], self.key[1], self.origin)


class FoldNet:
    """One net: its pin counts and its terminals in connection order -- the
    order KLayout's ``attached_two_devices`` reads the two devices of an
    internal node from. A fold appends a rerouted terminal and erases the
    absorbed device's."""

    __slots__ = ("pins", "subcircuit_pins", "terminals")

    def __init__(self, pins: int, subcircuit_pins: int) -> None:
        self.pins = pins
        self.subcircuit_pins = subcircuit_pins
        self.terminals: list[tuple[FoldDevice, int]] = []

    def is_internal(self) -> bool:
        return not self.pins and not self.subcircuit_pins and len(self.terminals) == 2


class ResistorUnit(NamedTuple):
    """One resistor as it entered the fold, retained for the layout warning."""

    r_ohm: float
    l_um: float
    w_um: float


class FoldCircuit:
    """One circuit before the fold: the classes it instantiates in netlist
    order, and every device and net in the order KLayout iterates them. A net's
    index in ``nets`` is its identity."""

    __slots__ = ("name", "devices", "nets", "classes", "resistors")

    def __init__(self, name: str) -> None:
        self.name = name
        self.devices: list[FoldDevice] = []
        self.nets: list[FoldNet] = []
        self.classes: list[FoldClass] = []
        self.resistors: dict[int, ResistorUnit] = {}


def replay(state: FoldCircuit) -> None:
    """Fold ``state`` in place the way ``Circuit::combine_devices()`` does:
    per class, a parallel then a serial pass, repeated until neither folds."""
    for cls in state.classes:
        folded = True
        while folded:
            folded = _parallel_pass(state, cls)
            folded = _serial_pass(state, cls) or folded


def _parallel_pass(state: FoldCircuit, cls: FoldClass) -> bool:
    """``Circuit::combine_parallel_devices``: same-class devices on the same
    nets are candidates in device order, and each survivor folds every later
    candidate it can."""
    groups: dict[tuple[int, ...], list[FoldDevice]] = {}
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


def _serial_pass(state: FoldCircuit, cls: FoldClass) -> bool:
    """``Circuit::combine_serial_devices``: two same-class devices alone on
    an internal node are candidates, read in the node's own terminal order."""
    folded = False
    for net in state.nets:
        pair = _attached_pair(net, cls.name)
        if pair is None or len(_other_nets(pair, state)) > cls.terminals:
            continue
        if _folds(cls.combiner, pair[0], pair[1], state.nets):
            _absorb(state, pair[0], pair[1])
            folded = True
    return folded


def _attached_pair(
    net: FoldNet, class_name: str
) -> tuple[FoldDevice, FoldDevice] | None:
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


def _other_nets(pair: tuple[FoldDevice, FoldDevice], state: FoldCircuit) -> set[int]:
    """``other_nets``: the candidate pair's nets other than their own shared
    internal nodes -- the serial pass folds only while they fit the class's
    terminals."""
    others = set()
    for device in pair:
        for net in device.terminals:
            if net is None:
                continue
            attached = _attached_pair(state.nets[net], device.class_name)
            if attached != pair and attached != pair[::-1]:
                others.add(net)
    return others


def _folds(
    combiner: str, survivor: FoldDevice, other: FoldDevice, nets: list[FoldNet]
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


def _mos_folds(combiner: str, survivor: FoldDevice, other: FoldDevice) -> bool:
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
    combiner: str, survivor: FoldDevice, other: FoldDevice, nets: list[FoldNet]
) -> bool:
    """``TwoTerminalDeviceCombiner`` (resistors, capacitors, inductors and
    the with-bulk flavours): parallel first, then series through either
    internal node, which reroutes the survivor's terminal on that node."""
    a1, a2 = survivor.terminals[0], survivor.terminals[1]
    b1, b2 = other.terminals[0], other.terminals[1]
    if combiner == "bulk" and survivor.terminals[2] != other.terminals[2]:
        return False
    if (a1 == b1 and a2 == b2) or (a1 == b2 and a2 == b1):
        survivor.parallel = True
        return True
    if a2 is not None and (a2 == b1 or a2 == b2) and nets[a2].is_internal():
        _reroute(survivor, 1, b2 if a2 == b1 else b1, nets)
        return True
    if a1 is not None and (a1 == b1 or a1 == b2) and nets[a1].is_internal():
        _reroute(survivor, 0, b2 if a1 == b1 else b1, nets)
        return True
    return False


def _reroute(
    survivor: FoldDevice, terminal_id: int, net: int | None, nets: list[FoldNet]
) -> None:
    """``Device.reroute_terminal``: the survivor's terminal takes over the
    absorbed device's other net, moving to the end of that net's terminals
    (``connect_terminal`` leaves a terminal already on the net in place)."""
    survivor.series = True
    previous = survivor.terminals[terminal_id]
    if previous == net:
        return
    if previous is not None:
        nets[previous].terminals.remove((survivor, terminal_id))
    if net is not None:
        nets[net].terminals.append((survivor, terminal_id))
    survivor.terminals[terminal_id] = net


def _absorb(state: FoldCircuit, survivor: FoldDevice, other: FoldDevice) -> None:
    """``join_device`` plus deletion: the survivor takes over the absorbed
    device's own absorbed list, and the absorbed device leaves its nets."""
    survivor.absorbed.append(other)
    survivor.absorbed.extend(other.absorbed)
    survivor.prior += other.prior
    survivor.series = survivor.series or other.series
    survivor.parallel = survivor.parallel or other.parallel
    other.absorbed = []
    other.prior = 0
    other.alive = False
    for terminal_id, net in enumerate(other.terminals):
        if net is not None:
            state.nets[net].terminals.remove((other, terminal_id))
    other.terminals = [None] * len(other.terminals)


def pure_parallel(survivor: FoldDevice) -> bool:
    """Whether every device folded into ``survivor``, of a two-terminal class,
    sat on the survivor's own two nets. Only a series fold moves a terminal,
    so without one in the group nobody was anywhere else. A device with both
    terminals on one net, or with an open one, is in parallel with nothing."""
    first, second = survivor.terminals[:2]
    return (
        not survivor.series
        and first is not None
        and second is not None
        and first != second
    )


def pure_series(survivor: FoldDevice) -> bool:
    """Whether ``survivor``, of a two-terminal class, stands for one series
    chain: a series fold is in its group and no parallel one is."""
    return survivor.series and not survivor.parallel
