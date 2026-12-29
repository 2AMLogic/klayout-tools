"""Edge-case behaviour of the operating-point lint (issue #11752): netlist
cards the parser must skip or classify, rail declarations, log parsing,
per-corner diagnostics and request refusals. Split out of test_op_sanity.py
for the file-size ratchet."""

from __future__ import annotations

import pytest

from klayout_tools import op_sanity
from test_op_sanity import (
    _GOOD_NETLIST,
    _SATURATED_NMOS,
    _SATURATED_PMOS,
    _install_fake_ngspice,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_GOOD_VALUES = {"XM1": _SATURATED_NMOS, "XM2": _SATURATED_PMOS}

# --------------------------------------------------------------------------- #
# Netlist parsing
# --------------------------------------------------------------------------- #


def test_param_that_is_not_a_plain_number_is_not_recorded():
    parsed = op_sanity.parse_netlist(
        ".param empty={}\n.param expr={1+2}\n.param vdd=1.8\n", {}
    )
    assert parsed.params == {"vdd": 1.8}


def test_voltage_source_without_a_value_has_an_unknown_value():
    parsed = op_sanity.parse_netlist("Vx a 0\n", {})
    assert list(parsed.sources.values()) == [("a", "0", None)]


def test_model_card_of_another_device_type_does_not_give_a_mos_kind():
    parsed = op_sanity.parse_netlist(".model dmod d is=1e-14\nM1 a b c 0 dmod\n", {})

    (device,) = parsed.devices
    assert device.kind is None
    assert parsed.unresolved == ["M1"]


def test_plain_m_element_uses_its_op_point_element_override():
    parsed = op_sanity.parse_netlist(
        "M1 d g s b nch\n", {"nch": {"op_point_element": "mcustom"}}
    )
    assert parsed.devices[0].op_candidates == ["mcustom"]


@pytest.mark.parametrize("card", ["X9 lonely", "K1 L1 L2 0.9"])
def test_cards_without_known_terminals_add_no_nodes(card):
    parsed = op_sanity.parse_netlist(f"R1 a b 1k\n{card}\n", {})

    assert parsed.nodes == {"a", "b"}
    assert parsed.unexpanded == []


def test_subckt_params_keyword_is_not_taken_as_a_port():
    parsed = op_sanity.parse_netlist(
        ".subckt cell d g params: w=1\n"
        "M1 d g 0 0 nmos_demo w={w}\n"
        ".ends\n"
        "Xdut out in cell\n",
        {},
    )
    (device,) = parsed.devices
    assert device.name == "Xdut.M1"
    assert device.nodes["drain"] == "out"
    assert device.nodes["gate"] == "in"


def test_unmatched_ends_card_is_ignored():
    parsed = op_sanity.parse_netlist(".ends\nM1 d g s b nmos_demo\n", {})
    assert [device.name for device in parsed.devices] == ["M1"]


def test_included_subckt_does_not_replace_the_body_definition(tmp_path):
    (tmp_path / "lib.spice").write_text(
        ".subckt cell d g\nM1 d g vdd vdd pmos_demo\n.ends\n"
    )
    parsed = op_sanity.parse_netlist(
        ".subckt cell d g\n"
        "M1 d g 0 0 nmos_demo\n"
        ".ends\n"
        ".include lib.spice\n"
        "Xdut out in cell\n",
        {},
        str(tmp_path),
    )
    assert [device.kind for device in parsed.devices] == ["nmos"]


# --------------------------------------------------------------------------- #
# Rails, thresholds and log parsing
# --------------------------------------------------------------------------- #


def test_zero_volt_ties_and_declared_rails_shape_the_report(tmp_path, monkeypatch):
    netlist = (
        _GOOD_NETLIST + "Vsub sub 0 DC 0\nVtap 0 tap DC 0\nVshort isle_a isle_b DC 0\n"
    )
    request = _write_request(
        tmp_path,
        netlist,
        op_lint={"rails": {"ground": ["AGND"], "supply": ["VHI", "sub"]}},
    )
    _install_fake_ngspice(monkeypatch, _GOOD_VALUES)

    rails = op_sanity.run_op_sanity(str(request))["rails"]

    # A 0 V source extends ground from either terminal, but two nodes that
    # touch no ground stay unclassified. Ground wins over a declared supply.
    assert set(rails["ground"]) == {"0", "agnd", "sub", "tap"}
    assert set(rails["supply"]) == {"vdd", "vhi"}


def test_unknown_device_kind_is_diagnosed(tmp_path, monkeypatch):
    request = _write_request(tmp_path, "Vdd vdd 0 DC 1.8\nM1 vdd vdd 0 0 mystery\n")
    _install_fake_ngspice(monkeypatch, {"M1": _SATURATED_NMOS})

    report = op_sanity.run_op_sanity(str(request))

    (diagnostic,) = [
        d for d in report["diagnostics"] if d["code"] == "device_kind_unknown"
    ]
    assert diagnostic["severity"] == "warning"
    assert "M1" in diagnostic["message"]


def test_non_numeric_off_current_falls_back_to_the_default(tmp_path, monkeypatch):
    request = _write_request(
        tmp_path,
        _GOOD_NETLIST,
        op_lint={"thresholds": {"off_current_a": "tiny"}},
    )
    _install_fake_ngspice(monkeypatch, _GOOD_VALUES)

    report = op_sanity.run_op_sanity(str(request))

    assert report["thresholds"]["off_current_a"] == 1e-9


def test_op_log_skips_blank_lines_and_unreported_parameters():
    (device,) = op_sanity.parse_netlist("M1 d g s b nmos_demo\n", {}).devices

    resolved, voltages = op_sanity._parse_op_log(
        "KLT_OP_DEVICE 0 M1\n\n@m1[vgs] = 9.0e-01\n@m1[gm] = 1.0e-03\n"
        "KLT_OP_NODES\n\nv(d) = 1.2\n",
        [device],
    )

    assert resolved == {0: "m1"}
    assert voltages == {"d": 1.2}
    assert device.values == {
        "vgs_v": 0.9,
        "vth_v": None,
        "vds_v": None,
        "vdsat_v": None,
        "id_a": None,
    }


# --------------------------------------------------------------------------- #
# Diagnostics on a run that produced values
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("narration", "error_codes", "status"),
    [
        ("Warning: singular matrix:  check node out", [], "clean"),
        (
            "Warning: singular matrix:  check node out\nError: unknown subckt: x9",
            ["netlist"],
            "error",
        ),
    ],
)
def test_every_corner_downgrades_only_recovered_solver_narration(
    tmp_path, monkeypatch, narration, error_codes, status
):
    request = _write_request(
        tmp_path,
        _GOOD_NETLIST,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [27, 125]},
    )
    _install_fake_ngspice(
        monkeypatch,
        _GOOD_VALUES,
        node_voltages={"vdd": 1.8, "in": 0.9, "out": 1.2},
        prologue=narration,
    )

    report = op_sanity.run_op_sanity(str(request), corner="all")

    assert report["status"] == status
    assert len(report["corner_margins"]) == 2
    for entry in report["corner_margins"]:
        assert [d["code"] for d in entry["diagnostics"]] == error_codes


# --------------------------------------------------------------------------- #
# Request refusals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"op_lint": ["rails"]}, "request.op_lint must be an object"),
        (
            {"op_lint": {"thresholds": [1e-9]}},
            "request.op_lint.thresholds must be an object",
        ),
        ({"exclude": [{"temperature_c": 27}]}, "leave no corner"),
    ],
)
def test_unusable_request_is_refused_before_simulating(
    tmp_path, monkeypatch, extra, message
):
    request = _write_request(tmp_path, _GOOD_NETLIST, **extra)
    _install_fake_ngspice(monkeypatch, side_effect=AssertionError("ngspice ran"))

    with pytest.raises(op_sanity.OpSanityError, match=message):
        op_sanity.run_op_sanity(str(request))
