"""Class-level `topology` rows come out in class-name order (issue #10234).

`_build_mismatches` builds the "device class could not be mapped to a
counterpart" rows, and their zero-instance `warning` twin, with
`device.layout`/`device.reference` `null` and no net. Those rows therefore
tied on every field `_sort_key` had and kept the comparer's own event order,
which varies with `PYTHONHASHSEED` -- so `klt lvs --format json` was not
byte-reproducible across processes for a layout with two or more device
classes the reference could not map. `device.class` is now the key's final
tie-break.
"""

from __future__ import annotations

import pytest

from klayout_tools import lvs


class _Logger:
    def __init__(self):
        self.net_mismatches = []
        self.device_mismatches = []
        self.param_mismatches = []
        self.class_mismatches = []
        self.pin_mismatches = []
        self.circuit_mismatches = []
        self.subcircuit_mismatches = []
        self.device_class_mismatches = []
        self.ambiguous_net_matches = []


def _netlist_with_devices(instances_by_class):
    """A real `kdb.Netlist` whose one circuit holds the given number of
    resistor devices per named class, so `_build_mismatches`' instance count
    separates a class with devices (`error`) from one without (`warning`)."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "top"
    netlist.add(circuit)
    net = circuit.create_net("n")
    classes = {}
    for name, instances in instances_by_class.items():
        device_class = kdb.DeviceClassResistor()
        device_class.name = name
        netlist.add(device_class)
        classes[name] = device_class
        for _ in range(instances):
            circuit.create_device(
                device_class, [net] * len(device_class.terminal_definitions())
            )
    return netlist, classes


def _class_rows(mismatches):
    return [e for e in mismatches if e["device"] is not None]


def test_sort_key_ends_on_device_class_and_sorts_a_missing_class_first():
    """`device.class` is the last field of the key. Rows that agree on every
    earlier field are ordered by class name, and a row that carries no class
    -- an unmatched circuit, or a nameless stand-in -- sorts first, like any
    other missing field."""

    def row(device):
        return lvs._mismatch(
            lvs.CATEGORY_TOPOLOGY, "error", "d", "layout", device=device
        )

    classless = row(None)
    nameless = row({"layout": None, "reference": None, "class": None})
    res_a = row({"layout": None, "reference": None, "class": "res_a"})
    res_b = row({"layout": None, "reference": None, "class": "res_b"})

    assert lvs._sort_key(res_a) == ("topology", "layout", "", "", "", "", "res_a")
    assert lvs._sort_key(nameless) == lvs._sort_key(classless)
    assert sorted([res_b, nameless, res_a, classless], key=lvs._sort_key) == [
        nameless,
        classless,
        res_a,
        res_b,
    ]


@pytest.mark.parametrize("side", ["layout", "reference"])
def test_build_mismatches_class_rows_do_not_depend_on_event_order(side):
    """The same one-sided classes, handed to `_build_mismatches` in several
    orders, give the same rows -- sorted by class name, the error rows for a
    class with devices and the warning rows for a class without alike, on
    either side."""

    netlist, classes = _netlist_with_devices({"res_c": 1, "pnp_b": 0, "res_a": 2})

    def event(name):
        return (classes[name], None) if side == "layout" else (None, classes[name])

    events = [event(name) for name in ("res_c", "pnp_b", "res_a")]
    orders = (events, events[::-1], [events[1], events[2], events[0]])

    reports = []
    for order in orders:
        logger = _Logger()
        logger.device_class_mismatches.extend(order)
        reports.append(
            lvs._build_mismatches(
                logger,
                netlist if side == "layout" else None,
                netlist if side == "reference" else None,
            )
        )

    for entries in reports:
        assert [e["device"]["class"] for e in _class_rows(entries)] == [
            "pnp_b",
            "res_a",
            "res_c",
        ]
        assert [e["severity"] for e in _class_rows(entries)] == [
            "warning",
            "error",
            "error",
        ]
        assert {e["side"] for e in entries} == {side}
        assert all(e["category"] == lvs.CATEGORY_TOPOLOGY for e in entries)
    assert reports[0] == reports[1] == reports[2]


def test_build_mismatches_reports_a_nameless_class_before_the_named_ones():
    """A class object without a name yields `device.class: null`; that row is
    reported ahead of every named class on its side instead of wherever the
    comparer happened to emit it."""

    class _Cls:
        def __init__(self, name):
            self.name = name

    netlist, _ = _netlist_with_devices({"res_a": 0, "res_b": 0})
    logger = _Logger()
    logger.device_class_mismatches.append((None, _Cls("res_b")))
    logger.device_class_mismatches.append((None, object()))
    logger.device_class_mismatches.append((None, _Cls("res_a")))

    entries = _class_rows(lvs._build_mismatches(logger, None, netlist))

    assert [e["device"]["class"] for e in entries] == [None, "res_a", "res_b"]
    assert all(e["side"] == "reference" for e in entries)
    assert entries[0]["description"] == (
        "device class has no counterpart on the other side, but no devices of "
        "this class were extracted either -- not a real topology mismatch"
    )
