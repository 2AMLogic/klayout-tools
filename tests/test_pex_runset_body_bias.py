"""``klt pex --engine klayout-runset`` assesses device-body bias (issue #11088).

The runset leg has no curated floating-PMOS-body check, so its ``body_bias``
is read off the runset's own ``devices[]``/``nets[]``/``device_class_kinds``:
a body is biased when its net is named, or reaches a named net through a
resistor-class device (an extracted well tap); it is ``unbiased`` when
nothing does; and it is ``not_assessed`` where the netlist cannot decide.
The DC-path rule is pinned on synthetic reports, and the end-to-end cases
ride the faked-subprocess layer of ``tests/test_extract_runset.py`` with a
fake runset that writes a real ``.lvsdb`` holding whatever device set each
case needs. No PDK, no ngspice and no fleet is involved.
"""

from __future__ import annotations

import re

import klayout.db as kdb
import pytest

import test_extract_runset
from klayout_tools.extract_runset import _device_class_kinds
from klayout_tools.extract_runset_flags import RUNSET_ENGINE
from klayout_tools.pex_body_bias import (
    BODY_BIAS_REASON_HIERARCHICAL,
    BODY_BIAS_REASON_NO_DEVICES,
    BODY_BIAS_REASON_UNKNOWN_CLASS,
    _body_bias_report,
    _combine_body_bias,
)
from test_extract_runset import fake_klayout as fake_klayout
from test_pex_runset import _extract_only

BODY = "\\$4"
PMOS = {"s": "\\$1", "g": "\\$2", "d": "\\$3", "b": BODY}
KINDS = {
    "PMOS": "mos4",
    "NMOS": "mos4",
    "MOS3": "mos3",
    "BJT": "bjt3",
    "NTAP": "resistor",
    "RES": "resistor_with_bulk",
    "DIODE": "diode",
}
BIASED = {
    "status": "biased",
    "unbiased_device_count": 0,
    "unbiased_nets": [],
    "unbiased_pmos_body_nets": [],
}


def _not_assessed(reason):
    return {
        "status": "not_assessed",
        "reason": reason,
        "unbiased_device_count": None,
        "unbiased_nets": None,
        "unbiased_pmos_body_nets": None,
    }


def _unbiased(count):
    """A per-top block: ``count`` floating bodies on the net ``\\$<count>``."""
    return {
        "status": "unbiased",
        "unbiased_device_count": count,
        "unbiased_nets": [f"\\${count}"],
        "unbiased_pmos_body_nets": [
            {"device": f"${i}", "net": f"\\${count}"} for i in range(count)
        ],
    }


def _net(name):
    anonymous = re.fullmatch(r"\\\$\d+", name) is not None
    return {
        "name": name,
        "pin": False,
        "device_count": 1,
        "structural_id": "$anon<$1.b>" if anonymous else None,
    }


def _report(devices, kinds=None, *, nets=None, extra=()):
    """A runset extract report reduced to what the body-bias check reads."""
    names = sorted(
        {
            net
            for _, _, terminals in devices
            for net in terminals.values()
            if net is not None
        }
    )
    return {
        "engine": RUNSET_ENGINE,
        "devices": [
            {"name": name, "class": cls, "nets": dict(terminals), "params": {}}
            for name, cls, terminals in devices
        ],
        "nets": [_net(name) for name in names] if nets is None else nets,
        "device_class_kinds": KINDS if kinds is None else kinds,
        "extra_circuits": list(extra),
    }


def _floating(name="$1", cls="PMOS"):
    return (name, cls, dict(PMOS))


def _labelled():
    return ("$1", "PMOS", {**PMOS, "b": "VDD"})


# The DC-path rule
# --------------------------------------------------------------------------- #


def test_a_floating_body_is_unbiased_with_its_count_and_net():
    report = _body_bias_report(_report([_floating()]))

    assert report == {
        "status": "unbiased",
        "unbiased_device_count": 1,
        "unbiased_nets": [BODY],
        "unbiased_pmos_body_nets": [{"device": "$1", "net": BODY}],
    }


def test_a_labelled_body_net_is_biased():
    assert _body_bias_report(_report([_labelled()])) == BIASED


def test_a_body_is_biased_through_an_extracted_tap_device():
    """A tapped well is an anonymous net that reaches a labelled rail through
    the tap device; anonymity alone would call it `unbiased`."""
    tap = ("$2", "NTAP", {"tie": "VDD", "well": BODY})

    assert _body_bias_report(_report([_floating(), tap])) == BIASED


def test_a_tap_chain_is_followed_to_the_first_named_net():
    taps = [
        ("$2", "NTAP", {"tie": "\\$5", "well": BODY}),
        ("$3", "NTAP", {"tie": "VDD", "well": "\\$5"}),
    ]

    assert _body_bias_report(_report([_floating(), *taps])) == BIASED


def test_a_tap_to_an_unlabelled_net_leaves_the_body_unbiased():
    tap = ("$2", "NTAP", {"tie": "\\$5", "well": BODY})

    assert _body_bias_report(_report([_floating(), tap]))["status"] == "unbiased"


def test_a_junction_diode_to_a_rail_is_not_a_dc_path():
    diode = ("$2", "DIODE", {"a": BODY, "c": "VDD"})

    assert _body_bias_report(_report([_floating(), diode]))["status"] == "unbiased"


def test_a_resistor_conducts_between_its_terminals_not_its_bulk():
    """`a`/`b` are the path; a body parked on the substrate terminal `w`
    reaches nothing through the resistor."""
    beside = ("$2", "RES", {"a": "VDD", "b": "VSS", "w": BODY})
    through = ("$2", "RES", {"a": "VDD", "b": BODY, "w": "VSS"})

    assert _body_bias_report(_report([_floating(), beside]))["status"] == "unbiased"
    assert _body_bias_report(_report([_floating(), through])) == BIASED


def test_an_anonymous_pin_is_not_a_bias_source():
    """KLayout's ``make_top_level_pins`` marks unnamed nets as ports -- a
    comparer technicality, not a net anything drives."""
    nets = [_net(name) for name in ("\\$1", "\\$2", "\\$3", BODY)]
    nets[-1]["pin"] = True

    assert _body_bias_report(_report([_floating()], nets=nets))["status"] == "unbiased"


def test_a_drawn_numbered_label_is_a_name_not_a_placeholder():
    """A label `$4` is spelled like KLayout's own placeholder; ``nets[]``
    tells them apart (``structural_id`` is set only for the placeholder)."""
    nets = [_net(name) for name in ("\\$1", "\\$2", "\\$3", BODY)]
    nets[-1]["structural_id"] = None

    assert _body_bias_report(_report([_floating()], nets=nets)) == BIASED


# What is assessed
# --------------------------------------------------------------------------- #


def test_both_polarities_are_counted_and_a_base_is_not_a_body():
    devices = [
        _floating("$1", "PMOS"),
        ("$2", "NMOS", {"s": "\\$5", "g": "\\$6", "d": "\\$7", "b": "\\$8"}),
        ("$3", "BJT", {"c": "VDD", "b": "\\$9", "e": "VSS"}),
    ]
    report = _body_bias_report(_report(devices))

    assert report["status"] == "unbiased"
    assert report["unbiased_device_count"] == 2
    assert report["unbiased_nets"] == [BODY, "\\$8"]
    assert [entry["device"] for entry in report["unbiased_pmos_body_nets"]] == [
        "$1",
        "$2",
    ]


def test_a_three_terminal_mos_has_no_body_to_assess():
    mos3 = ("$1", "MOS3", {"s": "\\$1", "g": "\\$2", "d": "\\$3"})

    assert _body_bias_report(_report([mos3])) == BIASED


def test_a_dangling_body_terminal_is_unbiased_and_names_no_net():
    report = _body_bias_report(_report([("$1", "PMOS", {**PMOS, "b": None})]))

    assert report["status"] == "unbiased"
    assert report["unbiased_nets"] == []
    assert report["unbiased_pmos_body_nets"] == [{"device": "$1", "net": None}]


# Where the netlist cannot decide
# --------------------------------------------------------------------------- #


def test_an_untyped_device_on_the_floating_net_leaves_it_not_assessed():
    mystery = ("$2", "MYSTERY", {"p": BODY, "q": "VDD"})

    assert _body_bias_report(_report([_floating(), mystery])) == _not_assessed(
        BODY_BIAS_REASON_UNKNOWN_CLASS
    )


def test_an_untyped_device_elsewhere_does_not_block_a_verdict():
    mystery = ("$2", "MYSTERY", {"p": "EN", "q": "VDD"})

    assert _body_bias_report(_report([_floating(), mystery]))["status"] == "unbiased"
    assert _body_bias_report(_report([_labelled(), mystery])) == BIASED


def test_a_gate_marks_an_untyped_device_as_a_transistor():
    """A class the report does not type but that has a `g` terminal is a
    transistor: none of its terminals is a DC path to another."""
    mos_like = ("$2", "MYSTERY", {"g": "\\$5", "b": BODY})

    assert _body_bias_report(_report([_floating(), mos_like]))["status"] == "unbiased"


def test_a_report_without_class_kinds_decides_only_what_needs_no_kind():
    tap = ("$2", "NTAP", {"tie": "VDD", "well": BODY})

    assert _body_bias_report(_report([_labelled()], kinds={})) == BIASED
    assert _body_bias_report(_report([_floating()], kinds={}))["status"] == "unbiased"
    assert _body_bias_report(_report([_floating(), tap], kinds={})) == _not_assessed(
        BODY_BIAS_REASON_UNKNOWN_CLASS
    )


def test_a_hierarchical_netlist_is_not_assessed_unless_a_body_is_known_unbiased():
    hierarchical = _not_assessed(BODY_BIAS_REASON_HIERARCHICAL)

    assert _body_bias_report(_report([], extra=["LEAF"])) == hierarchical
    assert _body_bias_report(_report([_labelled()], extra=["LEAF"])) == hierarchical
    assert _body_bias_report(_report([_floating()], extra=["LEAF"]))["status"] == (
        "unbiased"
    )


def test_a_report_without_devices_is_not_assessed():
    assert _body_bias_report({"engine": RUNSET_ENGINE}) == _not_assessed(
        BODY_BIAS_REASON_NO_DEVICES
    )


def test_a_curated_report_is_untouched_by_the_runset_rules():
    curated = {"unbiased_pmos_body_nets": [{"device": "$1", "net": "\\$8"}]}

    assert _body_bias_report(curated)["status"] == "unbiased"


# Several tops: never cleaner than the worst top
# --------------------------------------------------------------------------- #

HIERARCHICAL = _not_assessed("hierarchical_netlist")
UNKNOWN = _not_assessed("unknown_device_class")


@pytest.mark.parametrize(
    ("blocks", "expected"),
    [
        ([BIASED, _unbiased(2)], "unbiased"),
        ([_unbiased(2), BIASED], "unbiased"),
        ([BIASED, HIERARCHICAL], "not_assessed"),
        ([HIERARCHICAL, BIASED], "not_assessed"),
        ([BIASED, BIASED], "biased"),
    ],
)
def test_a_combined_verdict_is_never_cleaner_than_the_worst_top(blocks, expected):
    assert _combine_body_bias(blocks)["status"] == expected


def test_a_combined_unbiased_verdict_sums_the_tops_that_were_assessed():
    combined = _combine_body_bias([_unbiased(2), HIERARCHICAL])

    assert combined == _unbiased(2)


def test_a_combined_not_assessed_verdict_names_every_top_s_reason():
    combined = _combine_body_bias([HIERARCHICAL, UNKNOWN, HIERARCHICAL])

    assert combined == _not_assessed("hierarchical_netlist, unknown_device_class")


def test_a_combined_biased_verdict_carries_no_reason():
    assert _combine_body_bias([BIASED, BIASED]) == BIASED


# `klt extract --engine klayout-runset`: the class kinds the check reads
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("attribute", "kind"),
    [
        ("DeviceClassMOS4Transistor", "mos4"),
        ("DeviceClassMOS3Transistor", "mos3"),
        ("DeviceClassBJT4Transistor", "bjt4"),
        ("DeviceClassBJT3Transistor", "bjt3"),
        ("DeviceClassResistorWithBulk", "resistor_with_bulk"),
        ("DeviceClassResistor", "resistor"),
        ("DeviceClassCapacitorWithBulk", "capacitor_with_bulk"),
        ("DeviceClassCapacitor", "capacitor"),
        ("DeviceClassDiode", "diode"),
        ("DeviceClassInductor", "inductor"),
        ("DeviceClass", "other"),
    ],
)
def test_every_klayout_device_class_type_reports_its_own_kind(attribute, kind):
    netlist = kdb.Netlist()
    device_class = getattr(kdb, attribute)()
    device_class.name = "CLASS"
    netlist.add(device_class)

    assert _device_class_kinds(netlist) == {"CLASS": kind}


def test_class_kinds_cover_the_whole_netlist_and_are_sorted_by_name():
    netlist = kdb.Netlist()
    for name in ("zeta", "alpha"):
        device_class = kdb.DeviceClassDiode()
        device_class.name = name
        netlist.add(device_class)

    assert _device_class_kinds(netlist) == {"alpha": "diode", "zeta": "diode"}


# End to end: a fake runset writing a real .lvsdb with the bodies at issue
# --------------------------------------------------------------------------- #


def _fake_runset(monkeypatch, build):
    """Make the shared fake runset write whatever ``build`` adds to a netlist
    holding only the circuits ``build`` creates."""

    def write(gds, schem, out, extract=True, extra_circuit=False):
        layout = kdb.Layout()
        layout.read(gds)
        l2n = kdb.LayoutVsSchematic(
            kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
        )
        l2n.connect(l2n.make_layer(layout.layer(1, 0), "act"))
        l2n.extract_netlist()
        netlist = l2n.netlist()
        for circuit in list(netlist.each_circuit()):
            netlist.purge_circuit(circuit)
        build(netlist)
        l2n.write(out)

    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", write)


def _circuit(netlist, name="TOP"):
    circuit = kdb.Circuit()
    circuit.name = name
    netlist.add(circuit)
    return netlist.circuit_by_name(name)


def _device(netlist, circuit, attribute, name, terminals, **nets):
    """One device of the class ``attribute`` with the given terminals; a net
    is created on first use, so one name is one node."""
    device_class = getattr(kdb, attribute)()
    device_class.clear_terminals()
    for terminal in terminals:
        device_class.add_terminal(kdb.DeviceTerminalDefinition(terminal))
    device_class.name = name
    netlist.add(device_class)
    device = circuit.create_device(netlist.device_class_by_name(name))
    for terminal in terminals:
        net_name = nets.get(terminal.lower())
        if net_name is not None:
            net = circuit.net_by_name(net_name) or circuit.create_net(net_name)
            device.connect_terminal(terminal, net)
    return device


def _well(*, body="$4", tap=None, top="TOP"):
    """One PMOS over a well net ``body`` in circuit ``top``, tied to ``tap``
    by an ntap1 device when ``tap`` is given."""

    def build(netlist):
        if top != "TOP":
            _circuit(netlist)
        circuit = _circuit(netlist, top)
        _device(
            netlist,
            circuit,
            "DeviceClassMOS4Transistor",
            "PMOS",
            ("S", "G", "D", "B"),
            s="$1",
            g="$2",
            d="$3",
            b=body,
        )
        if tap is not None:
            _device(
                netlist,
                circuit,
                "DeviceClassResistor",
                "ntap1",
                ("TIE", "WELL"),
                tie=tap,
                well=body,
            )

    return build


@pytest.mark.parametrize(
    ("build", "status"),
    [
        (_well(), "unbiased"),
        (_well(body="VDD"), "biased"),
        (_well(tap="VDD"), "biased"),
        (_well(tap="$5"), "unbiased"),
    ],
)
def test_extract_only_reads_the_body_off_the_runset_leg(
    tmp_path, fake_klayout, monkeypatch, build, status
):
    _fake_runset(monkeypatch, build)
    report = _extract_only(tmp_path)

    assert report["body_bias"]["status"] == status
    text = open(str(tmp_path / "out.spice")).read()
    for entry in report["body_bias"]["unbiased_pmos_body_nets"]:
        assert entry["net"] in text


def test_extract_only_reports_a_tapped_well_without_any_unbiased_entry(
    tmp_path, fake_klayout, monkeypatch
):
    _fake_runset(monkeypatch, _well(tap="VDD"))
    report = _extract_only(tmp_path)

    assert report["body_bias"] == BIASED
    assert report["extraction"]["device_counts"] == {"PMOS": 1, "ntap1": 1}


def test_extract_only_keeps_a_hierarchical_leg_not_assessed(
    tmp_path, fake_klayout, monkeypatch
):
    """The well sits in a cell beside the top: `devices[]` describes the top
    alone, so nothing was seen and nothing is claimed."""
    _fake_runset(monkeypatch, _well(top="LEAF"))
    report = _extract_only(tmp_path)

    assert report["body_bias"] == _not_assessed(BODY_BIAS_REASON_HIERARCHICAL)
    assert report["extraction"]["extra_circuits"] == ["LEAF"]
