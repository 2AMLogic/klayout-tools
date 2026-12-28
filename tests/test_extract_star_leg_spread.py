"""Lumped-star leg-resistance spread across matched devices (issue #9407).

`--parasitics` gives every device terminal on a net its own star leg, sized
by the terminal's layout position -- so two devices a schematic would call
matched (same model, W, L) get different leg resistances whenever they sit
at different distances from the net's terminal centroid. The report now
groups a lumped net's leg terminals by (model, W, L, terminal role), flags
any group whose max/min leg R exceeds `LEG_RESISTANCE_SPREAD_RATIO`, and
names `--distributed-rc --critical-net <net>` as the cross-check -- without
changing a single extracted number.

This module pins the pure helper and the attach step with hand-built
`nets[]` dictionaries and an in-memory circuit; the `_inject_parasitics`
and sky130 end-to-end cases live in
`tests/test_extract_star_leg_spread_report.py`.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.extract_star_leg_spread import (
    LEG_RESISTANCE_SPREAD_RATIO,
    attach_star_leg_spread,
    circuit_device_match_keys,
    device_match_key,
    format_star_leg_spread_warning,
    star_leg_resistance_spread,
)
from test_extract_text import _base_report, _parasitics, _render

NFET = ("sky130_fd_pr__nfet_01v8", 1.0, 0.15)
PFET = ("sky130_fd_pr__pfet_01v8", 1.0, 0.15)
WIDE_NFET = ("sky130_fd_pr__nfet_01v8", 2.0, 0.15)
KEYS = {"M1": NFET, "M2": NFET, "M3": PFET, "M4": WIDE_NFET, "M5": NFET}


def _terminal(device, terminal, ohm, index=0):
    return {
        "device": device,
        "terminal": terminal,
        "leg_net": "VGND" if ohm == 0.0 else f"VGND__t{index}",
        "resistance_ohm": ohm,
    }


def _net(terminals, *, name="VGND", net_id=7, rc_model="lumped"):
    return {"net": name, "net_id": net_id, "rc_model": rc_model, "terminals": terminals}


def _record(**overrides):
    record = {
        "net": "VGND",
        "net_id": 7,
        "group": {
            "model": NFET[0],
            "w_um": 1.0,
            "l_um": 0.15,
            "terminal": "S",
        },
        "min_resistance_ohm": 0.5,
        "max_resistance_ohm": 1.0,
        "ratio": 2.0,
        "threshold_ratio": 1.5,
        "terminals": [
            {"device": "M1", "terminal": "S", "resistance_ohm": 0.5},
            {"device": "M2", "terminal": "S", "resistance_ohm": 1.0},
        ],
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------------------
# Pure helper: grouping and threshold
# ---------------------------------------------------------------------------


def test_threshold_is_a_module_constant():
    assert LEG_RESISTANCE_SPREAD_RATIO == 1.5


def test_equal_legs_are_not_flagged():
    net = _net([_terminal("M1", "S", 0.5), _terminal("M2", "S", 0.5)])
    assert star_leg_resistance_spread([net], KEYS) == []


def test_two_x_spread_is_flagged_with_group_key_min_max_and_ratio():
    net = _net([_terminal("M1", "S", 0.5, 0), _terminal("M2", "S", 1.0, 1)])
    assert star_leg_resistance_spread([net], KEYS) == [_record()]


def test_single_member_group_is_not_flagged():
    net = _net([_terminal("M1", "S", 5.0), _terminal("M3", "S", 0.1)])
    assert star_leg_resistance_spread([net], KEYS) == []


def test_hub_only_zero_resistance_terminals_are_skipped():
    drop_r = _net([_terminal("M1", "S", 0.0), _terminal("M2", "S", 0.0)], name="A")
    drop_r_body = _net(
        [
            _terminal("M1", "B", 0.0),
            _terminal("M2", "B", 0.0),
            _terminal("M1", "S", 9.0, 0),
            _terminal("M2", "S", 9.0, 1),
        ],
        name="B",
    )
    assert star_leg_resistance_spread([drop_r, drop_r_body], KEYS) == []


def test_different_model_w_l_or_role_are_not_grouped():
    nets = [
        _net([_terminal("M1", "S", 0.5), _terminal("M4", "S", 2.0)], name="A"),
        _net([_terminal("M1", "S", 0.5), _terminal("M3", "S", 2.0)], name="B"),
        _net([_terminal("M1", "S", 0.5), _terminal("M2", "D", 2.0)], name="C"),
    ]
    assert star_leg_resistance_spread(nets, KEYS) == []


def test_ratio_at_threshold_is_not_flagged_and_above_it_is():
    at_threshold = _net([_terminal("M1", "S", 1.0), _terminal("M2", "S", 1.5)])
    assert star_leg_resistance_spread([at_threshold], KEYS) == []
    above = _net([_terminal("M1", "S", 1.0), _terminal("M2", "S", 1.5001)])
    (record,) = star_leg_resistance_spread([above], KEYS)
    assert record["ratio"] == 1.5001


def test_distributed_and_reduced_nets_are_skipped():
    ladder = _net(
        [
            {
                "device": "M1",
                "terminal": "S",
                "leg_net": "VGND",
                "order": 0,
                "capacitance_ff": 1.0,
            },
            {
                "device": "M2",
                "terminal": "S",
                "leg_net": "VGND__t1",
                "order": 1,
                "capacitance_ff": 1.0,
            },
        ],
        rc_model="distributed",
    )
    reduced = _net(
        [_terminal("M1", "S", 0.5), _terminal("M2", "S", 2.0)], rc_model="reduced"
    )
    assert star_leg_resistance_spread([ladder, reduced], KEYS) == []


def test_three_device_group_reports_extremes_in_emission_order():
    net = _net(
        [
            _terminal("M5", "S", 3.0, 0),
            _terminal("M1", "S", 1.0, 1),
            _terminal("M2", "S", 2.0, 2),
        ]
    )
    (record,) = star_leg_resistance_spread([net], KEYS)
    assert [t["device"] for t in record["terminals"]] == ["M5", "M1", "M2"]
    assert record["min_resistance_ohm"] == 1.0
    assert record["max_resistance_ohm"] == 3.0
    assert record["ratio"] == 3.0


def test_one_record_per_flagged_group_in_nets_order():
    flagged = [_terminal("M1", "S", 0.5), _terminal("M2", "S", 1.2)]
    quiet = _net([_terminal("M1", "S", 0.5), _terminal("M2", "S", 0.5)], name="Q")
    records = star_leg_resistance_spread(
        [_net(flagged, name="A"), quiet, _net(flagged, name="B")], KEYS
    )
    assert [r["net"] for r in records] == ["A", "B"]


def test_two_flagged_groups_on_one_net_each_get_a_record():
    net = _net(
        [
            _terminal("M1", "S", 0.5, 0),
            _terminal("M2", "S", 1.2, 1),
            _terminal("M1", "B", 0.5, 2),
            _terminal("M2", "B", 1.2, 3),
        ]
    )
    records = star_leg_resistance_spread([net], KEYS)
    assert [r["group"]["terminal"] for r in records] == ["S", "B"]


def test_terminal_whose_device_is_unknown_is_skipped():
    net = _net([_terminal("MX", "S", 0.5), _terminal("M1", "S", 2.0)])
    assert star_leg_resistance_spread([net], KEYS) == []


def test_net_without_terminals_is_skipped():
    gamma_shunt = _net([], name="G")
    assert star_leg_resistance_spread([gamma_shunt], KEYS) == []


# ---------------------------------------------------------------------------
# Device match key (in-memory circuit, no GDS deck needed)
# ---------------------------------------------------------------------------


class _Circuit:
    """An in-memory netlist with one circuit. The netlist must outlive every
    device handed out (KLayout owns the C++ objects; a device whose netlist
    is garbage-collected is a dangling wrapper)."""

    def __init__(self):
        self.netlist = kdb.Netlist()
        self.circuit = kdb.Circuit()
        self.circuit.name = "TOP"
        self.netlist.add(self.circuit)

    def add(self, cls, class_name, device_name, params):
        device_class = cls()
        device_class.name = class_name
        self.netlist.add(device_class)
        device = self.circuit.create_device(device_class, device_name)
        for parameter, value in params.items():
            device.set_parameter(parameter, value)
        return device


def test_device_match_key_reads_model_w_l():
    built = _Circuit()
    mos = built.add(kdb.DeviceClassMOS4Transistor, "nfet", "M1", {"W": 1.0, "L": 0.15})
    assert device_match_key(mos) == ("nfet", 1.0, 0.15)


def test_device_match_key_is_none_for_a_class_without_w_or_l():
    built = _Circuit()
    diode = built.add(kdb.DeviceClassDiode, "diode", "D1", {"A": 0.5})
    assert device_match_key(diode) == ("diode", None, None)


def test_device_match_key_falls_back_to_the_class_type_when_unnamed():
    built = _Circuit()
    mos3 = built.add(kdb.DeviceClassMOS3Transistor, "", "M3", {"W": 2.0, "L": 0.15})
    assert device_match_key(mos3) == ("DeviceClassMOS3Transistor", 2.0, 0.15)


def test_circuit_device_match_keys_are_indexed_by_expanded_name():
    built = _Circuit()
    built.add(kdb.DeviceClassMOS4Transistor, "nfet", "M1", {"W": 1.0, "L": 0.15})
    built.add(kdb.DeviceClassDiode, "diode", "D1", {"A": 0.5})
    anonymous = built.add(kdb.DeviceClassResistor, "r", "", {"R": 1.0})
    keys = circuit_device_match_keys(built.circuit)
    assert keys == {
        "M1": ("nfet", 1.0, 0.15),
        "D1": ("diode", None, None),
        anonymous.expanded_name(): ("r", 0.0, 0.0),
    }
    assert anonymous.expanded_name() == "$3"


# ---------------------------------------------------------------------------
# Warning text and the attach step
# ---------------------------------------------------------------------------


def test_warning_names_net_legs_artifact_and_cross_check():
    text = format_star_leg_spread_warning(_record())
    assert "'VGND'" in text
    assert "2.00x" in text
    assert "M1.S 0.5 ohm" in text
    assert "M2.S 1.0 ohm" in text
    assert f"device model {NFET[0]}, W=1.0 um, L=0.15 um, terminal S" in text
    assert "no schematic" in text
    assert "lumped-star modelling artifact" in text
    assert "--distributed-rc --critical-net 'VGND'" in text
    assert "Leg-resistance spread across matched devices" in text


def test_warning_omits_w_l_for_a_class_without_them():
    record = _record(
        group={"model": "diode", "w_um": None, "l_um": None, "terminal": "A"}
    )
    text = format_star_leg_spread_warning(record)
    assert "device model diode, terminal A" in text
    assert "W=" not in text
    assert "L=" not in text


def test_attach_leaves_report_byte_identical_when_nothing_is_flagged():
    report = {"r_count": 1, "nets": [_net([_terminal("M1", "S", 0.5)])]}
    before = json.dumps(report, sort_keys=True)
    warnings = ["existing warning"]
    built = _Circuit()
    built.add(kdb.DeviceClassMOS4Transistor, "nfet", "M1", {"W": 1.0, "L": 0.15})
    attach_star_leg_spread(report, warnings, built.circuit)
    assert "leg_resistance_spread" not in report
    assert json.dumps(report, sort_keys=True) == before
    assert warnings == ["existing warning"]


def test_attach_adds_the_field_and_one_warning_per_record():
    report = {
        "r_count": 2,
        "nets": [_net([_terminal("M1", "S", 0.5), _terminal("M2", "S", 1.0)])],
    }
    built = _Circuit()
    built.add(kdb.DeviceClassMOS4Transistor, "nfet", "M1", {"W": 1.0, "L": 0.15})
    built.add(kdb.DeviceClassMOS4Transistor, "nfet", "M2", {"W": 1.0, "L": 0.15})
    warnings = ["existing warning"]
    attach_star_leg_spread(report, warnings, built.circuit)
    expected = _record(
        group={"model": "nfet", "w_um": 1.0, "l_um": 0.15, "terminal": "S"}
    )
    assert report["leg_resistance_spread"] == [expected]
    assert warnings == ["existing warning", format_star_leg_spread_warning(expected)]


def test_text_mode_shows_the_warning_through_the_existing_warnings_path(capsys):
    warning = format_star_leg_spread_warning(_record())
    lines = _render(
        _base_report(
            warnings=[warning],
            parasitics=_parasitics(leg_resistance_spread=[_record()]),
        ),
        capsys,
    )
    assert "warnings:" in lines
    assert f"  {warning}" in lines
