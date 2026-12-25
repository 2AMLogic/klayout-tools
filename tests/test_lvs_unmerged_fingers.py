"""Diagnostics for unmerged fingers and mis-selected flavours (issue #4729)."""

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from klayout_tools.lvs import run_lvs

_REF = ".subckt top d g s b\nM1 d g s b nfet L=0.5u W=40u\n.ends top\n"


def _fingers(*widths_lengths):
    body = "".join(
        f"M{i} d g s b nfet L={length}u W={width}u\n"
        for i, (width, length) in enumerate(widths_lengths, 1)
    )
    return f".subckt top d g s b\n{body}.ends top\n"


def _run(tmp_path: Path, layout: str, ref: str = _REF, options=None, **layout_extra):
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "ref.spice").write_text(ref)
    request = {
        "layout": {
            "netlist": str(tmp_path / "layout.spice"),
            "top": "top",
            **layout_extra,
        },
        "reference": {"netlist": str(tmp_path / "ref.spice"), "top": "top"},
    }
    if options:
        request["options"] = options
    (tmp_path / "req.json").write_text(json.dumps(request))
    return run_lvs(str(tmp_path / "req.json"))


def _cats(report, category):
    return [m for m in report["mismatches"] if m["category"] == category]


def test_unmerged_fingers_grouped_into_one_finding(tmp_path):
    report = _run(tmp_path, _fingers(*[(10, 0.5)] * 4))
    assert report["status"] == "mismatch"
    [entry] = _cats(report, "device.unmerged_fingers")
    assert entry["severity"] == "error"
    assert entry["details"]["finger_count"] == 4
    assert entry["details"]["summed_w_um"] == 40.0
    assert "combine_devices" in entry["description"]
    assert _cats(report, "device.unmatched") == []


def test_combine_devices_true_matches_unchanged(tmp_path):
    report = _run(
        tmp_path, _fingers(*[(10, 0.5)] * 4), options={"combine_devices": True}
    )
    assert report["status"] == "match"
    assert _cats(report, "device.unmerged_fingers") == []


def test_unequal_summed_width_is_not_grouped(tmp_path):
    report = _run(tmp_path, _fingers(*[(10, 0.5)] * 3))
    assert _cats(report, "device.unmerged_fingers") == []
    assert _cats(report, "device.unmatched")


def test_fingers_with_different_length_are_not_grouped(tmp_path):
    report = _run(tmp_path, _fingers((10, 0.5), (10, 0.5), (10, 0.5), (10, 0.6)))
    assert _cats(report, "device.unmerged_fingers") == []


def test_flavour_warning_names_selected_and_reference_class(tmp_path):
    layout = ".subckt top a b\nR1 a b 1k ppolyf_u_1k L=10u W=1u\n.ends top\n"
    ref = ".subckt top a b\nR1 a b 3k PPOLYF_U_3K L=10u W=1u\n.ends top\n"
    report = _run(tmp_path, layout, ref, deck="gf180mcu")
    [entry] = _cats(report, "device.flavour_mismatch")
    assert entry["severity"] == "warning"
    assert entry["details"]["suggested_value"] == "3k"
    assert "ppolyf_u_1k" in entry["description"]
    assert "PPOLYF_U_3K" in entry["description"]


def test_flavour_warning_absent_when_option_selects_reference_class(tmp_path):
    layout = ".subckt top a b\nR1 a b 3k ppolyf_u_3k L=10u W=1u\n.ends top\n"
    ref = ".subckt top a b\nR1 a b 3k PPOLYF_U_3K L=10u W=1u\n.ends top\n"
    report = _run(
        tmp_path, layout, ref, deck="gf180mcu", deck_options={"poly_res": "3k"}
    )
    assert _cats(report, "device.flavour_mismatch") == []


def test_finfet_unmerged_fingers_never_suggest_combine_devices():
    import klayout.db as kdb

    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    for finfet in (False, True):
        nl = kdb.Netlist()
        cls = kdb.DeviceClassMOS3Transistor()
        cls.name = "nfet"
        if finfet:
            cls.add_parameter(kdb.DeviceParameterDefinition("NFIN", "fins", 0.0))
        nl.add(cls)
        top = kdb.Circuit()
        top.name = "top"
        nl.add(top)
        nets = {n: top.create_net(n) for n in "dgs"}
        devs = []
        for name, w in (("M0", 10.0), ("M1", 10.0), ("R", 20.0)):
            dev = top.create_device(cls, name)
            dev.set_parameter("W", w)
            dev.set_parameter("L", 0.5)
            for t, n in (("S", "s"), ("G", "g"), ("D", "d")):
                dev.connect_terminal(t, nets[n])
            devs.append(dev)
        unmatched = [(devs[0], None), (devs[1], None), (None, devs[2])]
        [entry] = _group_unmerged_fingers(unmatched, []).entries
        if finfet:
            assert "combine_devices" not in entry["description"]
            assert entry["details"]["suggested_option"] is None
        else:
            assert "combine_devices" in entry["description"]
            assert entry["details"]["suggested_option"] == "options.combine_devices"


def test_reference_class_name_differing_only_in_case_is_grouped():
    import klayout.db as kdb

    from klayout_tools.lvs_mismatch import _make_compare_logger
    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    def netlist(class_name, widths):
        nl = kdb.Netlist()
        top = kdb.Circuit()
        top.name = "top"
        nl.add(top)
        nets = {n: top.create_net(n) for n in "dgsb"}
        cls = kdb.DeviceClassMOS4Transistor()
        cls.name = class_name
        nl.add(cls)
        for i, w in enumerate(widths):
            dev = top.create_device(cls, f"M{i}")
            dev.set_parameter("W", w)
            dev.set_parameter("L", 0.5)
            for t, n in (("S", "s"), ("G", "g"), ("D", "d"), ("B", "b")):
                dev.connect_terminal(t, nets[n])
        return nl

    layout = netlist("nfet", [20.0, 20.0])
    reference = netlist("NFET", [40.0])
    logger = _make_compare_logger(layout.top_circuit(), reference.top_circuit())
    comparer = kdb.NetlistComparer(logger)
    comparer.same_circuits(layout.top_circuit(), reference.top_circuit())
    assert not comparer.compare(layout, reference, logger)
    one_sided = [(a, b) for a, b in logger.device_mismatches if a is None or b is None]
    assert len(one_sided) == 3
    result = _group_unmerged_fingers(one_sided, list(logger.param_mismatches))
    [entry] = result.entries
    assert entry["severity"] == "error"
    assert entry["device"] == {"layout": "M0", "reference": "M0", "class": "nfet"}
    assert entry["details"]["fingers"] == ["M0", "M1"]
    assert entry["details"]["finger_count"] == 2
    assert entry["details"]["summed_w_um"] == 40.0
    assert entry["details"]["reference_w_um"] == 40.0
    assert "combine_devices" in entry["description"]
    assert len(result.consumed) == 3


class _Scenario(NamedTuple):
    """Devices of one real circuit, plus the netlist that owns them: it is
    held here so the device objects handed to the grouping outlive it."""

    netlist: Any
    unmatched: list
    references: list


def _fingers_and_references(*reference_widths):
    """Two W=10 fingers and one standalone reference-side device per width --
    the ``unmatched`` shape ``_group_unmerged_fingers`` reads after a
    compare."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    cls = kdb.DeviceClassMOS3Transistor()
    cls.name = "nfet"
    netlist.add(cls)
    top = kdb.Circuit()
    top.name = "top"
    netlist.add(top)
    nets = {n: top.create_net(n) for n in "dgs"}

    def device(name, w):
        dev = top.create_device(cls, name)
        dev.set_parameter("W", w)
        dev.set_parameter("L", 0.5)
        for t, n in (("S", "s"), ("G", "g"), ("D", "d")):
            dev.connect_terminal(t, nets[n])
        return dev

    fingers = [device("F0", 10.0), device("F1", 10.0)]
    references = [device(f"R{i}", w) for i, w in enumerate(reference_widths)]
    unmatched = [(f, None) for f in fingers] + [(None, r) for r in references]
    return _Scenario(netlist, unmatched, references)


def test_one_unambiguous_candidate_names_the_reference_instance():
    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    scenario = _fingers_and_references(20.0)
    [entry] = _group_unmerged_fingers(scenario.unmatched, []).entries
    assert entry["device"]["reference"] == "R0"
    assert "the width of one reference device" in entry["description"]


def test_two_equal_width_candidates_are_not_attributed():
    """Issue #10817: with two reference devices fitting the summed width, no
    one of them can be named as the device the fingers came from -- and both
    keep their own ``device.unmatched`` entry (neither is consumed)."""
    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    scenario = _fingers_and_references(20.00001, 20.0)
    result = _group_unmerged_fingers(scenario.unmatched, [])
    [entry] = result.entries
    assert entry["device"]["reference"] is None
    assert "2 reference devices fit equally" in entry["description"]
    assert entry["details"]["reference_w_um"] == 20.00001
    assert all(id(r) not in result.consumed for r in scenario.references)


def test_flattened_compare_does_not_name_a_reference_instance():
    """Issue #10817: after a flatten nothing ties the fingers to one of the
    equally wide reference devices, even when only one is left unmatched."""
    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    scenario = _fingers_and_references(20.0)
    result = _group_unmerged_fingers(scenario.unmatched, [], flattened=True)
    [entry] = result.entries
    assert entry["device"]["reference"] is None
    assert "flattened compare" in entry["description"]
    assert all(id(r) not in result.consumed for r in scenario.references)


def test_flattened_run_leaves_the_reference_instance_unnamed(tmp_path):
    """Issue #10817, end to end: ``options.flatten_layout`` makes the entry
    name no reference instance, and that instance keeps its own
    ``device.unmatched`` entry."""
    report = _run(
        tmp_path, _fingers(*[(10, 0.5)] * 4), options={"flatten_layout": True}
    )
    [entry] = _cats(report, "device.unmerged_fingers")
    assert entry["device"]["reference"] is None
    assert "flattened compare" in entry["description"]
    [unmatched] = _cats(report, "device.unmatched")
    assert [unmatched["device"][k] for k in ("layout", "reference")] == [None, "1"]


def test_two_fitting_reference_devices_leave_both_unmatched(tmp_path):
    """Issue #10817, end to end: two reference devices of the summed width
    are both kept as ``device.unmatched`` and the entry names neither."""
    ref = (
        ".subckt top d g s b\nM1 d g s b nfet L=0.5u W=40u\n"
        "M2 d g s b nfet L=0.5u W=40u\n.ends top\n"
    )
    report = _run(tmp_path, _fingers(*[(10, 0.5)] * 4), ref)
    [entry] = _cats(report, "device.unmerged_fingers")
    assert entry["device"]["reference"] is None
    assert sorted(
        m["device"]["reference"] for m in _cats(report, "device.unmatched")
    ) == [
        "1",
        "2",
    ]


@pytest.mark.parametrize("flatten_option", ["flatten_layout", "flatten_reference"])
def test_flattened_paired_reference_keeps_its_own_entry(tmp_path, flatten_option):
    """The comparer pairs one finger with M1 and reports a width mismatch."""
    ref = _fingers((2, 0.5))
    report = _run(
        tmp_path,
        _fingers((1, 0.5), (1, 0.5)),
        ref,
        options={flatten_option: True, "anchor_top_level_pins": True},
    )
    assert report["status"] == "mismatch"
    [entry] = _cats(report, "device.unmerged_fingers")
    assert entry["device"]["reference"] is None
    assert "flattened compare" in entry["description"]
    [unmatched] = _cats(report, "device.unmatched")
    assert unmatched["side"] == "reference"
    assert unmatched["severity"] == "error"
    assert unmatched["device"]["layout"] is None
    assert unmatched["device"]["reference"] == "1"
    assert "paired" in unmatched["description"]
    assert "unmatched reference" not in entry["description"]


def test_named_reference_cannot_be_used_for_another_group():
    from klayout_tools.lvs_unmerged_fingers import _group_unmerged_fingers

    first = _fingers_and_references(20.0)
    second = _fingers_and_references()
    second.netlist.top_circuit().name = "other"
    result = _group_unmerged_fingers(first.unmatched + second.unmatched, [])
    [entry] = result.entries
    assert entry["device"]["reference"] == "R0"
    assert all(id(f) not in result.consumed for f, _ in second.unmatched)
