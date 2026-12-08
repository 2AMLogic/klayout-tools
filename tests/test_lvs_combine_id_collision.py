"""KLayout's ``combine_devices()`` acting on another device class's devices
because the two classes carry the same id (issue #9451).

``Circuit::combine_devices()`` runs one pass per device class of the netlist
and selects each pass's candidates by ``tl::id_of``, Python's
``DeviceClass.id()``. A copy-constructed class never initialises that id, so
two copied classes can share one -- and a pass then folds the other class's
devices with its own combiner. The extractors' classes are copies, which is
how the empty ``nfet`` class of the gf180mcu deck came to fold four parallel
``sc_diode`` devices with the MOS combiner, ``1 failed, 85 passed`` on one
run of a five-file set and ``86 passed`` on the next.

Kept apart from ``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``), which does not let that file grow;
the ``#3019`` fold tests it complements stay there and in
``tests/test_lvs_combine_cross_class.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_combine, lvs_combine_ids
from test_lvs import _FakeLogger

#: How many copies the helper below makes to find one whose uninitialised id
#: is ``0``. A copied class lands on untouched, zero-filled memory often
#: enough that a few dozen suffice; the bound only keeps a heap that never
#: yields one (a KLayout that initialises the id on copy) from hanging.
_COPY_ATTEMPTS = 400

_CIRCUIT = "BIAS"


def _copied_class(cls, name):
    """A copy-constructed ``cls`` named ``name`` whose uninitialised id is
    ``0`` -- the collision the extractors' classes produce by accident."""
    keep = []
    for _ in range(_COPY_ATTEMPTS):
        copy = cls().dup()
        keep.append(copy)
        if copy.id() == 0:
            copy.name = name
            return copy
    pytest.skip("klayout.db gave no copied class an id of 0 on this heap")


def _circuit_with_pins(netlist, names):
    circuit = kdb.Circuit()
    circuit.name = _CIRCUIT
    netlist.add(circuit)
    nets = []
    for name in names:
        net = circuit.create_net(name)
        circuit.connect_pin(circuit.create_pin(name), net)
        nets.append(net)
    return circuit, nets


def _add_devices(circuit, device_class, count, nets, values):
    for _ in range(count):
        device = circuit.create_device(device_class)
        for terminal, net in zip(
            device_class.terminal_definitions(), nets, strict=False
        ):
            device.connect_terminal(terminal.name, net)
        for parameter, value in zip(
            device_class.parameter_definitions(), values, strict=False
        ):
            device.set_parameter(parameter.name, value)


def _empty_mos_and_diode_array():
    """The issue's shape: an empty MOS class ahead of four parallel diodes,
    both classes carrying id ``0`` as the extraction's copies sometimes do."""
    netlist = kdb.Netlist()
    netlist.add(_copied_class(kdb.DeviceClassMOS4Transistor, "nfet"))
    diode = _copied_class(kdb.DeviceClassDiode, "sc_diode")
    netlist.add(diode)
    circuit, nets = _circuit_with_pins(netlist, ("A", "K"))
    _add_devices(circuit, diode, 4, nets, (12.4, 41.24))
    assert netlist.device_class_by_name("nfet").id() == diode.id()
    return netlist


def _capacitor_and_diode_arrays():
    """Two device-carrying classes, both on id ``0``, four devices each on
    the same two nets."""
    netlist = kdb.Netlist()
    capacitor = _copied_class(kdb.DeviceClassCapacitor, "cap_one")
    netlist.add(capacitor)
    diode = _copied_class(kdb.DeviceClassDiode, "sc_diode")
    netlist.add(diode)
    circuit, nets = _circuit_with_pins(netlist, ("A", "K"))
    _add_devices(circuit, capacitor, 4, nets, (1e-12, 1.0, 2.0))
    _add_devices(circuit, diode, 4, nets, (12.4, 41.24))
    return netlist


def _series_diodes_beside_a_resistor():
    """A diode class ahead of a resistor class, both on id ``0``, with two
    diodes in series through the internal net ``MID``. The diode class is the
    survivor of the pair and its own combiner refuses a series fold; the
    resistor class, second of the pair, is the one rebuilt, and its retired
    original carries a serial combiner that would accept the fold."""
    netlist = kdb.Netlist()
    diode = _copied_class(kdb.DeviceClassDiode, "sc_diode")
    netlist.add(diode)
    resistor = _copied_class(kdb.DeviceClassResistor, "res_one")
    netlist.add(resistor)
    circuit, (anode, cathode) = _circuit_with_pins(netlist, ("A", "K"))
    middle = circuit.create_net("MID")
    _add_devices(circuit, diode, 1, [anode, middle], (12.4, 41.24))
    _add_devices(circuit, diode, 1, [middle, cathode], (12.4, 41.24))
    _add_devices(circuit, resistor, 1, [anode, cathode], (100.0,))
    return netlist


def _two_capacitor_classes(second_nets):
    """A netlist with two capacitor classes of two devices each; the second
    class's devices go on ``second_nets(nets)`` of the four pinned nets."""
    netlist = kdb.Netlist()
    classes = []
    for name in ("cap_one", "cap_two"):
        device_class = kdb.DeviceClassCapacitor()
        device_class.name = name
        netlist.add(device_class)
        classes.append(device_class)
    circuit, nets = _circuit_with_pins(netlist, ("A", "K", "N1", "N2"))
    _add_devices(circuit, classes[0], 2, nets[:2], (1e-12, 1.0, 2.0))
    _add_devices(circuit, classes[1], 2, second_nets(nets), (1e-12, 1.0, 2.0))
    return netlist, classes


def _devices(netlist):
    return sorted(
        (
            device.device_class().name,
            tuple(
                float(f"{device.parameter(parameter.name):.12g}")
                for parameter in device.device_class().parameter_definitions()
            ),
        )
        for device in netlist.circuit_by_name(_CIRCUIT).each_device()
    )


def _class_names(netlist):
    return sorted(device_class.name for device_class in netlist.each_device_class())


def test_an_empty_class_sharing_an_id_folds_the_other_class_with_its_combiner():
    """The defect, on the real engine: the empty MOS class's pass selects the
    diodes by id and its parallel combiner reads ``A`` as a gate length (kept)
    and ``P`` as a gate width (summed) -- the ``a: 12.4`` against ``49.6`` the
    issue's failure reported."""
    netlist = _empty_mos_and_diode_array()

    netlist.combine_devices()

    assert _devices(netlist) == [("sc_diode", (12.4, 164.96))]


def test_deviceless_classes_have_their_combination_passes_switched_off():
    """Issue #9451: a class without devices has nothing to combine, so its
    pass is switched off and the diodes fold with the diode combiner."""
    netlist = _empty_mos_and_diode_array()

    assert lvs_combine_ids._disable_combination_on_deviceless_classes(netlist) == 1
    netlist.combine_devices()

    assert _devices(netlist) == [("sc_diode", (49.6, 164.96))]


def test_deviceless_count_covers_every_empty_class_and_no_other():
    netlist = kdb.Netlist()
    netlist.add(_copied_class(kdb.DeviceClassMOS4Transistor, "nfet"))
    netlist.add(_copied_class(kdb.DeviceClassMOS4Transistor, "pfet"))
    diode = _copied_class(kdb.DeviceClassDiode, "sc_diode")
    netlist.add(diode)
    circuit, nets = _circuit_with_pins(netlist, ("A", "K"))
    _add_devices(circuit, diode, 2, nets, (12.4, 41.24))

    assert lvs_combine_ids._disable_combination_on_deviceless_classes(netlist) == 2
    netlist.combine_devices()

    assert _devices(netlist) == [("sc_diode", (24.8, 82.48))]


def test_a_class_sharing_its_id_with_an_empty_class_is_not_rebuilt():
    """Only two device-carrying classes that share an id need a rebuild; the
    empty partner's pass is switched off instead, so no class is added to the
    netlist in the shape the issue reported."""
    netlist = kdb.Netlist()
    diode = _copied_class(kdb.DeviceClassDiode, "sc_diode")
    netlist.add(diode)
    netlist.add(_copied_class(kdb.DeviceClassMOS4Transistor, "nfet"))
    circuit, nets = _circuit_with_pins(netlist, ("A", "K"))
    _add_devices(circuit, diode, 4, nets, (12.4, 41.24))

    lvs_combine_ids._disarm_device_class_id_collisions(netlist)

    assert netlist.device_class_by_name("sc_diode") is diode
    assert _class_names(netlist) == ["nfet", "sc_diode"]
    netlist.combine_devices()
    assert _devices(netlist) == [("sc_diode", (49.6, 164.96))]


def test_two_device_classes_sharing_an_id_are_rebuilt_apart():
    """A capacitor and a diode class that both carry id ``0``: the capacitor
    pass selects the diodes too and folds all eight devices into one capacitor
    whose ``C`` carries the diodes' ``A`` total. The diode class, second of
    the pair, is rebuilt on a fresh class, which no copied id can equal, and
    its emptied original is retired under the ``__renewed`` name."""
    netlist = _capacitor_and_diode_arrays()

    unguarded = _capacitor_and_diode_arrays()
    unguarded.combine_devices()
    assert _devices(unguarded) == [("cap_one", (49.6, 168.96, 8.0))]

    diode = netlist.device_class_by_name("sc_diode")
    assert lvs_combine_ids._renew_conflicting_device_classes(netlist) == 1
    rebuilt = netlist.device_class_by_name("sc_diode")
    assert rebuilt is not diode
    assert rebuilt.id() != netlist.device_class_by_name("cap_one").id()
    assert netlist.device_class_by_name("sc_diode__renewed") is diode
    netlist.combine_devices()
    assert _devices(netlist) == [
        ("cap_one", (4e-12, 4.0, 8.0)),
        ("sc_diode", (49.6, 164.96)),
    ]


def test_a_retired_original_does_not_fold_the_survivors_devices():
    """The rebuild leaves the retired original in the netlist with no devices
    but still carrying the colliding id, so its passes are switched off like
    any other empty class's. Left on, the retired resistor class's serial
    combiner selects the surviving diode class's devices by id and folds two
    series diodes into one -- which ``DeviceClassDiode`` refuses to do itself
    -- with no warning, because both merged devices are ``sc_diode`` and
    nothing looks cross-class."""
    netlist = _series_diodes_beside_a_resistor()
    before = _devices(netlist)
    assert [name for name, _ in before].count("sc_diode") == 2

    assert lvs_combine._combine_devices_safely(netlist, "layout") is None

    assert netlist.device_class_by_name("res_one__renewed") is not None
    assert _devices(netlist) == before


def test_renewal_is_keyed_on_ids_rather_than_on_shared_nets(monkeypatch):
    """Two classes with devices on the same nets but distinct ids are left
    alone (the issue #3019 criterion rebuilt all but one of them); two that
    share an id are rebuilt wherever their devices sit (that criterion missed
    them)."""
    same_nets, same_classes = _two_capacitor_classes(lambda nets: nets[:2])
    apart, apart_classes = _two_capacitor_classes(lambda nets: nets[2:])
    real_id = lvs_combine_ids._device_class_id
    colliding = set(apart_classes)
    monkeypatch.setattr(
        lvs_combine_ids,
        "_device_class_id",
        lambda device_class: 0 if device_class in colliding else real_id(device_class),
    )

    assert lvs_combine_ids._renew_conflicting_device_classes(same_nets) == 0
    assert same_nets.device_class_by_name("cap_two") is same_classes[1]

    assert lvs_combine_ids._renew_conflicting_device_classes(apart) == 1
    assert apart.device_class_by_name("cap_two") is not apart_classes[1]
    assert _class_names(apart) == ["cap_one", "cap_two", "cap_two__renewed"]


def test_combine_devices_safely_disarms_the_collision_on_its_first_attempt(
    monkeypatch,
):
    """Through the ``options.combine_devices`` wrapper the attempt-0 netlist
    itself is combined cleanly, so no retry and no resample is needed."""
    netlist = _capacitor_and_diode_arrays()
    attempts = []
    real_combine = kdb.Netlist.combine_devices

    def counting(self):
        attempts.append(self)
        return real_combine(self)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", counting)

    assert lvs_combine._combine_devices_safely(netlist, "layout") is None

    assert attempts == [netlist]
    assert _devices(netlist) == [
        ("cap_one", (4e-12, 4.0, 8.0)),
        ("sc_diode", (49.6, 164.96)),
    ]


def test_combine_circuit_devices_safely_disarms_the_collision_on_the_netlist():
    """``options.combine_devices_per_circuit`` reaches the same
    ``Circuit::combine_devices()`` and gets the same guard, on the netlist its
    single attempt combines."""
    netlist = _empty_mos_and_diode_array()

    warnings, combined = lvs_combine._combine_circuit_devices_safely(
        netlist, "layout", [_CIRCUIT], max_attempts=1
    )

    assert warnings == []
    assert combined == [_CIRCUIT]
    assert _devices(netlist) == [("sc_diode", (49.6, 164.96))]


def test_report_leaves_a_rebuilt_class_retired_original_out():
    """The emptied original of a rebuilt class is not a class the layout
    extracted, so it is not reported: whether a run needed a rebuild depends
    on the heap, and the report must not."""

    class _Class:
        def __init__(self, name):
            self.name = name

    logger = _FakeLogger()
    logger.device_class_mismatches.append((_Class("cap_two__renewed"), None))
    logger.device_class_mismatches.append((_Class("cap_two__renewed_"), None))
    logger.device_class_mismatches.append((_Class("nfet"), None))

    lvs_combine_ids.drop_renewed_device_class_mismatches(logger)
    (entry,) = lvs._build_mismatches(logger, layout_netlist=kdb.Netlist())

    assert entry["device"]["class"] == "nfet"
    assert entry["description"].endswith(": 'nfet'")


def test_is_renewed_device_class_name():
    assert lvs_combine_ids.is_renewed_device_class_name("cap_two__renewed")
    assert lvs_combine_ids.is_renewed_device_class_name("cap_two__renewed_")
    assert not lvs_combine_ids.is_renewed_device_class_name("cap_two")
    assert not lvs_combine_ids.is_renewed_device_class_name("cap_two__renewed__nvt")
    assert not lvs_combine_ids.is_renewed_device_class_name("__renewedcap_two")
    assert not lvs_combine_ids.is_renewed_device_class_name("")
