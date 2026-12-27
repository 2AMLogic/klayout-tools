"""The units behind the ``options.parameter_tolerance`` pairing recovery.

Issue #11339. The end-to-end behaviour is pinned by
``tests/test_lvs_tolerance_pairing.py``; these are the pieces underneath,
each driven on its own: the connectivity refinement read over devices, the
value route that finds an off-value block among identical siblings and leaves
parallel devices alone, and the refinement's deadline. The confirm / restore /
re-compare decisions of a trial are in
``tests/test_lvs_tolerance_confirm.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from klayout_tools import lvs, lvs_timeout
from klayout_tools import lvs_tolerance_pairing as pairing
from klayout_tools.lvs_timeout import CompareTimeout

# --------------------------------------------------------------------------- #
# The refinement read over devices
# --------------------------------------------------------------------------- #


def _circuit(netlist, name, pins, devices):
    """A circuit of ``devices`` -- ``(device class, name, net per terminal)``
    -- with a pin on every name in ``pins``."""
    import klayout.db as kdb

    circuit = kdb.Circuit()
    circuit.name = name
    netlist.add(circuit)
    nets = {pin: circuit.create_net(pin) for pin in pins}
    for pin in pins:
        circuit.create_pin(pin)
        circuit.connect_pin(circuit.pin_by_name(pin), nets[pin])
    for device_class, device_name, terminals in devices:
        for net in terminals:
            nets.setdefault(net, circuit.create_net(net))
        device = circuit.create_device(device_class, device_name)
        for terminal, net in zip(
            device_class.terminal_definitions(), terminals, strict=True
        ):
            device.connect_terminal(terminal.id(), nets[net])
    return circuit


def _issue_shape(netlist, *, bipolar):
    """The reproduction's topology with generic classes and the same device
    names on both sides. ``DeviceClassMOS4Transistor`` terminals are S, G, D,
    B; ``bipolar`` adds ``Q1``, the device only the reference side draws."""
    import klayout.db as kdb

    resistor = kdb.DeviceClassResistorWithBulk()
    resistor.name = "rppd"
    mos = kdb.DeviceClassMOS4Transistor()
    mos.name = "sg13_lv_nmos"
    netlist.add(resistor)
    netlist.add(mos)
    devices = [
        (mos, "M1", ["d", "d", "a", "b"]),
        (mos, "M2", ["s", "g", "a", "b"]),
        (mos, "M3", ["d", "g", "c", "b"]),
        (resistor, "$1", ["a", "x", "b"]),
        (resistor, "$2", ["c", "d", "b"]),
    ]
    if bipolar:
        npn = kdb.DeviceClassBJT3Transistor()
        npn.name = "npn"
        netlist.add(npn)
        devices.append((npn, "Q1", ["x", "g", "s"]))
    return _circuit(netlist, "top", "dgsb", devices)


def _parallel_resistors(netlist, name_prefix):
    """Two identical resistors across the same two pins."""
    import klayout.db as kdb

    resistor = kdb.DeviceClassResistorWithBulk()
    resistor.name = "r"
    netlist.add(resistor)
    return _circuit(
        netlist,
        "top",
        "ab",
        [(resistor, f"{name_prefix}{index}", ["a", "b", "b"]) for index in (1, 2)],
    )


def test_unique_device_pairs_follows_the_refinement():
    """On the issue's shape the refinement pairs every device the comparer
    could not: the three MOS transistors and the two resistors, the latter
    although the far net of one also touches a device the other side lacks.
    The bipolar pairs with nothing, and neither does a resistor drawn in
    parallel with an identical one."""
    import klayout.db as kdb

    layout_netlist, reference_netlist = kdb.Netlist(), kdb.Netlist()
    pairs = pairing.unique_device_pairs(
        _issue_shape(layout_netlist, bipolar=False),
        _issue_shape(reference_netlist, bipolar=True),
        hints={},
        check=lambda: None,
    )
    assert sorted((a.name, b.name) for a, b in pairs) == [
        ("$1", "$1"),
        ("$2", "$2"),
        ("M1", "M1"),
        ("M2", "M2"),
        ("M3", "M3"),
    ]
    assert not any("Q1" in (a.name, b.name) for a, b in pairs)

    left_netlist, right_netlist = kdb.Netlist(), kdb.Netlist()
    symmetric = pairing.unique_device_pairs(
        _parallel_resistors(left_netlist, "$"),
        _parallel_resistors(right_netlist, "R"),
        hints={},
        check=lambda: None,
    )
    assert symmetric == []


def _sibling_blocks(netlist, *, off_block=None, bipolar_block=None):
    """Three structurally identical blocks of the issue's motif sharing the
    pins. ``off_block``'s two resistors read 0.05 % high; ``bipolar_block``
    carries ``Q``, the device the other side never draws."""
    import klayout.db as kdb

    resistor = kdb.DeviceClassResistorWithBulk()
    resistor.name = "rppd"
    mos = kdb.DeviceClassMOS4Transistor()
    mos.name = "sg13_lv_nmos"
    for device_class in (resistor, mos):
        netlist.add(device_class)
    devices = []
    for block in range(3):
        a, x, c = f"a{block}", f"x{block}", f"c{block}"
        devices += [
            (mos, f"M1_{block}", ["d", "d", a, "b"]),
            (mos, f"M2_{block}", ["s", "g", a, "b"]),
            (mos, f"M3_{block}", ["d", "g", c, "b"]),
            (resistor, f"$1_{block}", [a, x, "b"]),
            (resistor, f"$2_{block}", [c, "d", "b"]),
        ]
    if bipolar_block is not None:
        bipolar = kdb.DeviceClassBJT3Transistor()
        bipolar.name = "npn"
        netlist.add(bipolar)
        devices.append((bipolar, "Q", [f"x{bipolar_block}", "g", "s"]))
    circuit = _circuit(netlist, "top", "dgsb", devices)
    for device in circuit.each_device():
        if device.device_class().name == "rppd":
            base = 1000.0 if device.name.startswith("$1") else 500.0
            factor = 1.0005 if device.name.endswith(f"_{off_block}") else 1.0
            device.set_parameter(resistor.PARAM_R, base * factor)
    return circuit


def _compared(layout_circuit, reference_circuit):
    """Run ``NetlistComparer`` on the two circuits and return the logger."""
    import klayout.db as kdb

    logger = lvs._make_compare_logger(layout_circuit, reference_circuit)
    comparer = kdb.NetlistComparer(logger)
    comparer.same_circuits(layout_circuit, reference_circuit)
    comparer.compare(layout_circuit.netlist(), reference_circuit.netlist())
    return logger


def _proposed(logger, tolerance=0.01):
    pairs, _budget = pairing._cascade_pairs(
        logger,
        tolerance,
        excluded_parameters=None,
        equivalent_classes=None,
        hints={},
        compare_timeout_s=None,
    )
    return sorted((p.layout_device.name, p.reference_device.name) for p in pairs)


def test_value_route_finds_an_off_value_block_among_identical_siblings():
    """The shape the issue was reported from: everything pairs except the
    resistors of one block that has identical siblings, so no device is
    unique in its circuit and the refinement alone proposes nothing. Within
    the handful of unmatched devices the class and the value settle it."""
    import klayout.db as kdb

    layout_netlist, reference_netlist = kdb.Netlist(), kdb.Netlist()
    layout = _sibling_blocks(layout_netlist, off_block=1)
    reference = _sibling_blocks(reference_netlist, bipolar_block=1)
    logger = _compared(layout, reference)

    assert len(logger.device_matches) == 12
    assert (
        pairing.unique_device_pairs(layout, reference, hints={}, check=lambda: None)
        == []
    )
    assert _proposed(logger) == [("$1_1", "$1_1"), ("$2_1", "$2_1")]
    assert _proposed(logger, tolerance=0.0001) == []


def test_value_route_leaves_parallel_devices_to_their_documented_limit():
    """Three resistors across the same nets with distinct values would pair
    by value -- but they are interchangeable, so the comparer would pick
    among them arbitrarily: that is issue #3023's limit and its anchor
    workaround, and the route proposes nothing for it."""
    import klayout.db as kdb

    def parallel(netlist, factor):
        resistor = kdb.DeviceClassResistorWithBulk()
        resistor.name = "r"
        netlist.add(resistor)
        circuit = _circuit(
            netlist,
            "top",
            "ab",
            [(resistor, f"R{index}", ["a", "b", "b"]) for index in ("1", "2", "3")],
        )
        for index, device in enumerate(circuit.each_device()):
            device.set_parameter(resistor.PARAM_R, (index + 1) * 1000.0 * factor)
        return circuit

    layout_netlist, reference_netlist = kdb.Netlist(), kdb.Netlist()
    logger = _compared(
        parallel(layout_netlist, 1.0004), parallel(reference_netlist, 1.0)
    )

    assert not logger.device_matches
    assert _proposed(logger) == []


def test_cascade_refinement_obeys_the_pass_budget():
    """The refinement runs under the re-pass's budget: one that cannot be
    met raises the pass's timeout before anything is proposed."""
    import klayout.db as kdb

    layout_netlist, reference_netlist = kdb.Netlist(), kdb.Netlist()
    logger = _compared(
        _sibling_blocks(layout_netlist, off_block=1),
        _sibling_blocks(reference_netlist, bipolar_block=1),
    )

    with pytest.raises(CompareTimeout):
        pairing._cascade_pairs(
            logger,
            0.01,
            excluded_parameters=None,
            equivalent_classes=None,
            hints={},
            compare_timeout_s=1e-9,
        )


@pytest.mark.parametrize("slow", ["_refine", "_value_pairs"])
def test_cascade_budget_is_checked_after_the_last_of_the_work(monkeypatch, slow):
    """Time spent after the refinement's last round started, or collecting
    proposals that come to nothing, still counts against the pass."""
    import klayout.db as kdb

    layout_netlist, reference_netlist = kdb.Netlist(), kdb.Netlist()
    logger = _compared(
        _sibling_blocks(layout_netlist, off_block=1),
        _sibling_blocks(reference_netlist, bipolar_block=1),
    )
    clock = [0.0]
    monkeypatch.setattr(
        lvs_timeout, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    real = getattr(pairing, slow)

    def overrun(*args, **kwargs):
        result = real(*args, **kwargs)
        clock[0] += 10.0
        return result

    monkeypatch.setattr(pairing, slow, overrun)
    if slow == "_value_pairs":
        # No refinement and, below every delta, no proposal either.
        monkeypatch.setattr(pairing, "_circuit_pair", lambda a, b: None)

    with pytest.raises(CompareTimeout):
        pairing._cascade_pairs(
            logger,
            0.01 if slow == "_refine" else 1e-6,
            excluded_parameters=None,
            equivalent_classes=None,
            hints={},
            compare_timeout_s=5.0,
        )
