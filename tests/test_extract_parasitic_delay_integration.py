"""End-to-end extraction, report, and CLI tests for parasitic delay.

Net A in the sky130 inverter connects the gate terminals $1.G and $2.G.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.extract import run_extract
from test_extract import (
    _extract_error_message,
    _extract_request_document,
    _make_inverter_layout,
    _run_extract_json,
    _write_gds,
)

_DELAY_NET_KEYS = ("delay_ps", "delay_model", "delay_driver")


@pytest.fixture
def inverter(tmp_path) -> str:
    return str(_write_gds(_make_inverter_layout(), tmp_path / "inv.gds"))


def _extract(inverter: str, tmp_path, name: str, **kwargs) -> dict:
    return run_extract(
        inverter,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        **kwargs,
    )


def _net(report: dict, name: str) -> dict:
    return next(n for n in report["parasitics"]["nets"] if n["net"] == name)


def _coupling_ff(net: dict) -> float:
    return sum(c["capacitance_ff"] for c in net["coupled"])


def _without_delay_fields(parasitics: dict) -> dict:
    """The ``parasitics`` block with everything ``--parasitics-delay`` adds
    taken back out, for comparison against a run that never had the flag."""
    out = json.loads(json.dumps(parasitics))
    out.pop("delay", None)
    out["model"].pop("delay", None)
    for net in out["nets"]:
        for key in _DELAY_NET_KEYS:
            net.pop(key, None)
        for terminal in net["terminals"]:
            terminal.pop("delay_ps", None)
    return out


def test_star_net_delay_is_the_driver_leg_r_times_the_hub_c(inverter, tmp_path):
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    net = _net(report, "A")
    legs = {t["device"]: t for t in net["terminals"]}
    # Closed form from the report's own numbers (R in ohm, C in fF -> ps):
    #   T = R(driver leg) * (C(ground) + C(coupling)) * 1e-3
    expected = (
        legs["$1"]["resistance_ohm"]
        * (net["capacitance_ff"] + _coupling_ff(net))
        * 1e-3
    )
    assert expected > 0.0
    assert net["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert legs["$1"]["delay_ps"] == 0.0  # the driver
    assert legs["$2"]["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert net["delay_model"] == "elmore_star"
    assert net["delay_driver"] == "$1.G"


def test_nets_without_the_driver_are_null_with_one_aggregated_warning(
    inverter, tmp_path
):
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    for name in ("VGND", "VPB", "VPWR"):
        net = _net(report, name)
        assert net["delay_ps"] is None
        assert net["delay_model"] is None
        assert all(t["delay_ps"] is None for t in net["terminals"])
    warned = [w for w in report["warnings"] if w.startswith("--parasitics-delay")]
    assert len(warned) == 1  # one per reason, not one per net
    assert "'VGND'" in warned[0]
    assert "$1.G" in warned[0]


def test_the_delay_fields_change_nothing_else_in_the_report_or_netlist(
    inverter, tmp_path
):
    base = _extract(inverter, tmp_path, "base")
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    assert report["netlist_sha256"] == base["netlist_sha256"]
    assert _without_delay_fields(report["parasitics"]) == base["parasitics"]
    assert "delay" not in base["parasitics"]
    assert "delay" not in base["parasitics"]["model"]
    assert not any(k in n for n in base["parasitics"]["nets"] for k in _DELAY_NET_KEYS)


def test_cli_delay_warning_identifies_an_unlabelled_gate_by_its_terminals(
    tmp_path, capsys
):
    layout = _make_inverter_layout()
    layout.top_cell().shapes(layout.layer(67, 5)).clear()  # remove the li1 pin labels
    gds = _write_gds(layout, tmp_path / "unlabelled.gds")
    code, report = _run_extract_json(
        capsys,
        [str(gds), "--deck", "sky130", "--parasitics", "--parasitics-delay", "$1.S"],
    )
    assert code == 0
    assert any(
        "'$anon<$1.G,$2.G>'" in w and "none of the requested driver(s) $1.S" in w
        for w in report["warnings"]
    )


def test_the_report_names_the_model_and_marks_it_an_estimate(inverter, tmp_path):
    parasitics = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])[
        "parasitics"
    ]
    assert parasitics["delay"] == {
        "model": "elmore",
        "estimate": True,
        "unit": "ps",
        "drivers": ["$1.G"],
    }
    assert "elmore_star" in parasitics["model"]["delay"]
    assert "not a field solve" in parasitics["model"]["delay"]


def test_distributed_rc_net_uses_the_ladder_model(inverter, tmp_path):
    report = _extract(
        inverter,
        tmp_path,
        "ladder",
        critical_nets=["A"],
        distributed_rc=True,
        parasitics_delay=["$1.G"],
    )
    net = _net(report, "A")
    assert net["rc_model"] == "distributed"
    assert net["delay_model"] == "elmore_ladder"
    (segment,) = net["segments"]
    driver, sink = (
        next(t for t in net["terminals"] if t["device"] == device)
        for device in ("$1", "$2")
    )
    # Two nodes joined by one segment: the driver's own C is not charged
    # through it, so T(sink) = R(segment) * C(sink node) -- and coupling hangs
    # on the middle node, which is whichever terminal `pin_order` names.
    sink_c = sink["capacitance_ff"] + (
        _coupling_ff(net) if sink["order"] == net["pin_order"] else 0.0
    )
    expected = segment["resistance_ohm"] * sink_c * 1e-3
    assert expected > 0.0
    assert sink["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert driver["delay_ps"] == 0.0
    assert net["delay_ps"] == pytest.approx(expected, abs=1e-6)


def test_set_statistics_follow_a_pattern_that_matches_several_nets(inverter, tmp_path):
    report = _extract(inverter, tmp_path, "s", parasitics_net_patterns=["V*"])
    stats = report["parasitics"]["set_statistics"]
    caps = {
        n["net"]: n["capacitance_ff"]
        for n in report["parasitics"]["nets"]
        if n["net"].startswith("V")
    }
    assert stats["net_count"] == len(caps) == 3
    assert stats["adjacency"] == (
        "natural-sorted net name (anonymous nets by attachment)"
    )
    assert stats["c_ff"]["min"] == min(caps.values())
    assert stats["c_ff"]["max"] == max(caps.values())
    assert stats["c_ff"]["spread"] == pytest.approx(
        max(caps.values()) - min(caps.values()), abs=1e-6
    )
    assert stats["delay_ps"] is None  # --parasitics-delay was not given


def test_set_statistics_are_absent_for_one_net_or_no_pattern(inverter, tmp_path):
    for name, kwargs in (
        ("one", {"parasitics_net_patterns": ["VGND"]}),
        ("none", {}),
        ("exact", {"parasitics_nets": ["VGND", "VPWR"]}),
    ):
        parasitics = _extract(inverter, tmp_path, name, **kwargs)["parasitics"]
        assert "set_statistics" not in parasitics, name


def test_cli_flag_and_request_field_give_the_same_delay(inverter, tmp_path, capsys):
    output = str(tmp_path / "cli.spice")
    argv_code, argv_report = _run_extract_json(
        capsys,
        [inverter, "--deck", "sky130", "-o", output, "--parasitics"]
        + ["--parasitics-delay", "$1.G"],
    )
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            _extract_request_document(
                inverter,
                tmp_path / "req.spice",
                parasitics=True,
                parasitics_delay=["$1.G"],
            )
        )
    )
    request_code, request_report = _run_extract_json(capsys, [str(request)])

    assert argv_code == request_code == 0
    assert _net(argv_report, "A")["delay_ps"] > 0.0
    assert _net(request_report, "A")["delay_ps"] == _net(argv_report, "A")["delay_ps"]
    assert request_report["parasitics"]["delay"] == argv_report["parasitics"]["delay"]


def test_request_field_accepts_a_single_string(inverter, tmp_path, capsys):
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            _extract_request_document(
                inverter, tmp_path / "r.spice", parasitics=True, parasitics_delay="$1.G"
            )
        )
    )
    code, report = _run_extract_json(capsys, [str(request)])
    assert code == 0
    assert report["parasitics"]["delay"]["drivers"] == ["$1.G"]


def test_cli_refuses_the_flag_without_parasitics_or_in_the_wrong_shape(
    inverter, capsys
):
    base = [inverter, "--deck", "sky130"]
    no_parasitics = _extract_error_message(
        capsys, [*base, "--parasitics-delay", "$1.G"]
    )
    assert "--parasitics-delay requires --parasitics" in no_parasitics
    wrong_shape = _extract_error_message(
        capsys, [*base, "--parasitics", "--parasitics-delay", "nodot"]
    )
    assert "DEVICE.TERMINAL" in wrong_shape


def test_the_runset_engine_refuses_the_flag_by_name():
    from klayout_tools import extract_runset

    assert (
        extract_runset.REFUSED_FLAG_BY_PARAM["parasitics_delay"] == "--parasitics-delay"
    )
