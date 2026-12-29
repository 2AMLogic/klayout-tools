"""SG13G2 protection-diode evidence and `Ant_e` credit for `klt erc --pdk
ihp-sg13g2` (issue #11761). Split out of `tests/test_erc.py` to respect the
per-file size ratchet; what the credit is measured on is covered in
`test_erc_antenna_sg13g2_connectivity.py`."""

from __future__ import annotations

import json

import pytest

from _erc_antenna_sg13g2_support import (
    NSD_BLOCK,
    NWELL,
    PSD,
    RECOG_DIODE,
    _case,
    _gate,
    _layout,
    _level,
    _spec_dict,
)
from klayout_tools.cli import main
from klayout_tools.erc import run_erc


def test_connected_diode_is_reported_and_graded_against_ant_e(tmp_path):
    report = _case(tmp_path, diode="connected")

    assert _gate(report)["antenna_diode"] == {
        "status": "assessed",
        "unavailable_reason": None,
        "connected_diffusion_area_um2": 1.0,
        "connected_marked_diode_area_um2": 1.0,
        "credit_eligible": True,
        "credit_withheld_levels": [],
    }
    for name in ("Metal1", "Metal2"):
        level = _level(report, name)
        assert level["antenna_ratio"] == pytest.approx(253.2)
        assert level["antenna_ratio_max"] == 20000.0
        assert "'Ant_e'" in level["antenna_ratio_source"]
        assert "IHP-Open-PDK/blob/v0.3.0" in level["antenna_ratio_source"]
        assert level["verdict"] == "pass"
        assert level["remedy"] is None
    assert _gate(report)["antenna_verdict"] == "pass"
    assert report["status"] == "clean"


@pytest.mark.parametrize("diode", ["isolated", None])
def test_isolated_or_absent_diode_still_violates_at_ant_b(tmp_path, diode):
    report = _case(tmp_path, diode=diode)

    assert _gate(report)["antenna_diode"] == {
        "status": "assessed",
        "unavailable_reason": None,
        "connected_diffusion_area_um2": 0.0,
        "connected_marked_diode_area_um2": 0.0,
        "credit_eligible": False,
        "credit_withheld_levels": [],
    }
    level = _level(report)
    assert level["antenna_ratio"] == pytest.approx(253.2)
    assert level["antenna_ratio_max"] == 200.0
    assert "'Ant_b'" in level["antenna_ratio_source"]
    assert level["verdict"] == "violate"
    assert level["remedy"]["type"] == "diode_insertion"
    assert _gate(report)["antenna_verdict"] == "violate"
    assert report["status"] == "violations"


@pytest.mark.parametrize(
    ("size", "area", "eligible"),
    [((0.4, 0.3), 0.12, False), ((0.4, 0.4), 0.16, False), ((0.4, 0.425), 0.17, True)],
)
def test_connected_area_must_strictly_exceed_the_minimum(
    tmp_path, size, area, eligible
):
    report = _case(tmp_path, size=size)

    diode = _gate(report)["antenna_diode"]
    assert diode["connected_diffusion_area_um2"] == pytest.approx(area)
    assert diode["credit_eligible"] is eligible
    assert _level(report)["antenna_ratio_max"] == (20000.0 if eligible else 200.0)
    assert _level(report)["verdict"] == ("pass" if eligible else "violate")


def test_connected_area_is_summed_over_every_diffusion(tmp_path):
    report = _case(tmp_path, diode="pair", size=(0.3, 0.3))

    diode = _gate(report)["antenna_diode"]
    assert diode["connected_diffusion_area_um2"] == pytest.approx(0.18)
    assert diode["credit_eligible"] is True


def test_protected_gate_above_ant_e_still_violates(tmp_path):
    report = _case(tmp_path, metal_um2=20100)

    assert _gate(report)["antenna_diode"]["credit_eligible"] is True
    level = _level(report)
    assert level["antenna_ratio_max"] == 20000.0
    assert level["verdict"] == "violate"
    # Another diode cannot raise a limit that is already credited.
    assert level["remedy"]["type"] == "area_reduction"
    assert level["remedy"]["target_layer"] is None
    assert _gate(report)["antenna_verdict"] == "violate"
    assert report["status"] == "violations"


def test_first_excess_over_ant_e_above_metal1_does_not_jump_down(tmp_path):
    """Metal1 is already in Metal2's cumulative sum."""
    report = _case(tmp_path, metal2_um2=20100)

    assert _level(report)["verdict"] == "pass"
    level = _level(report, "Metal2")
    assert level["antenna_ratio_max"] == 20000.0
    assert level["verdict"] == "violate"
    assert level["remedy"]["type"] == "area_reduction"
    assert level["remedy"]["target_layer"] is None


def test_jump_up_to_a_looser_spec_level_is_still_offered(tmp_path):
    limits = [{"layer": "Metal2", "max_ratio": 1e6, "source": "test"}]
    spec = _spec_dict(antenna_limits=limits)
    report = _case(tmp_path, spec=spec, metal_um2=20100)

    remedy = _level(report)["remedy"]
    assert remedy["type"] == "layer_jumping"
    assert remedy["target_layer"] == "Metal2"


def test_unmarked_driver_diffusion_earns_credit_but_is_not_a_marked_diode(tmp_path):
    report = _case(tmp_path, diode=None, strap_source=True)

    assert _gate(report)["antenna_diode"] == {
        "status": "assessed",
        "unavailable_reason": None,
        "connected_diffusion_area_um2": 1.0,
        "connected_marked_diode_area_um2": 0.0,
        "credit_eligible": True,
        "credit_withheld_levels": [],
    }
    assert _level(report)["verdict"] == "pass"


@pytest.mark.parametrize(
    ("markers", "area", "marked"),
    [
        ((RECOG_DIODE, PSD, NWELL), 1.0, 1.0),  # dpantenna
        ((RECOG_DIODE, PSD), 1.0, 0.0),  # p+ outside NWell: not a dpantenna
        ((RECOG_DIODE, NWELL), 1.0, 0.0),  # n+ in NWell: not a dantenna
        ((RECOG_DIODE, NSD_BLOCK), 0.0, 0.0),  # undoped: not diffusion
    ],
)
def test_supported_diode_geometry(tmp_path, markers, area, marked):
    diode = _gate(_case(tmp_path, markers=markers))["antenna_diode"]

    assert diode["connected_diffusion_area_um2"] == pytest.approx(area)
    assert diode["connected_marked_diode_area_um2"] == pytest.approx(marked)


def test_spec_antenna_limit_keeps_precedence_over_ant_e(tmp_path):
    limits = [{"layer": "Metal1", "max_ratio": 100.0, "source": "test"}]
    report = _case(tmp_path, spec=_spec_dict(antenna_limits=limits))

    assert _gate(report)["antenna_diode"]["credit_eligible"] is True
    level = _level(report)
    assert level["antenna_ratio_max"] == 100.0
    assert level["antenna_ratio_source"].startswith("spec antenna_limits[0]")
    assert level["verdict"] == "violate"
    assert _level(report, "Metal2")["antenna_ratio_max"] == 20000.0


def test_text_output_names_withheld_levels(tmp_path, capsys):
    gds, spec = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds, metal_um2=20500, bridged_gate=True)
    spec.write_text(json.dumps(_spec_dict()))

    assert main(["erc", str(gds), str(spec), "--pdk", "ihp-sg13g2"]) == 3
    assert "diode_credit_withheld=Metal1,Metal2" in capsys.readouterr().out


def _drop_active(spec):
    del spec["stackup"][0]["active_layer"]


def _move_contact(spec):
    spec["vias"][0]["layer"] = "2/0"


def _move_gate(spec):
    spec["stackup"][0]["layer"] = "6/0"


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (_drop_active, "active_layer_not_activ"),
        (_move_contact, "no_metal1_contact"),
        (_move_gate, "gate_layer_not_gatpoly"),
    ],
)
def test_unassessable_stackup_reports_unavailable_and_no_credit(
    tmp_path, mutate, reason
):
    spec = _spec_dict()
    mutate(spec)
    report = _case(tmp_path, spec=spec)

    for gate in report["gates"]:
        assert gate["antenna_diode"] == {
            "status": "unavailable",
            "unavailable_reason": reason,
            "connected_diffusion_area_um2": None,
            "connected_marked_diode_area_um2": None,
            "credit_eligible": False,
            "credit_withheld_levels": [],
        }
        assert all(level["antenna_ratio_max"] != 20000.0 for level in gate["levels"])
    assert report["gates"]


@pytest.mark.parametrize("pdk", [None, "sky130", "gf180mcu", "ihp-sg13cmos5l"])
def test_other_profiles_carry_no_sg13g2_diode_field(tmp_path, pdk):
    report = _case(tmp_path, pdk=pdk)

    assert "antenna_diode" not in _gate(report)
    assert _level(report)["antenna_ratio_max"] != 20000.0


def test_exempt_supply_gate_carries_no_diode_field(tmp_path):
    spec = _spec_dict(nets=[{"name": "IN", "kind": "supply"}])
    gate = _gate(_case(tmp_path, spec=spec))

    assert gate["antenna_exemption"]["reason"] == "supply_net"
    assert "antenna_diode" not in gate


def test_omitted_tables_keep_the_evidence_on_violating_rows(tmp_path):
    gds, spec = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds, diode="isolated")
    spec.write_text(json.dumps(_spec_dict()))

    report = run_erc(str(gds), str(spec), pdk="ihp-sg13g2", omit_antenna_tables=True)

    assert _gate(report)["antenna_diode"]["credit_eligible"] is False


@pytest.mark.parametrize(
    ("diode", "code", "expected"),
    [
        ("connected", 0, "diode_credit_eligible=yes"),
        ("isolated", 3, "diode_credit_eligible=no"),
    ],
)
def test_cli_exit_code_and_text_output(tmp_path, capsys, diode, code, expected):
    gds, spec = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds, diode=diode)
    spec.write_text(json.dumps(_spec_dict()))
    argv = ["erc", str(gds), str(spec), "--pdk", "ihp-sg13g2"]

    assert main([*argv, "--format", "json"]) == code
    first = json.loads(capsys.readouterr().out)["gates"]
    assert main([*argv, "--format", "json"]) == code
    assert json.loads(capsys.readouterr().out)["gates"] == first
    assert main(argv) == code
    assert expected in capsys.readouterr().out


def test_cli_text_output_names_why_evidence_is_unavailable(tmp_path, capsys):
    gds, spec_path = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds)
    spec = _spec_dict()
    _drop_active(spec)
    spec_path.write_text(json.dumps(spec))

    main(["erc", str(gds), str(spec_path), "--pdk", "ihp-sg13g2"])

    out = capsys.readouterr().out
    assert "antenna_diode=unavailable (active_layer_not_activ)" in out


@pytest.mark.parametrize(
    ("metal_um2", "max_ratio", "gate_verdict", "metal_verdict"),
    [(250.0, 5.0, "violate", "pass"), (20500.0, 10.0, "pass", "violate")],
)
def test_credit_composes_with_the_gate_perimeter_rule(
    tmp_path, metal_um2, max_ratio, gate_verdict, metal_verdict
):
    """(#11774) The gate level keeps its own limit and is never a jump target."""
    gate_antenna = {"thickness_um": 1.0, "max_ratio": max_ratio, "source": "test"}
    spec = _spec_dict(gate_antenna=gate_antenna)
    report = _case(tmp_path, spec=spec, metal_um2=metal_um2)

    gate_level = _level(report, "GatPoly")
    assert gate_level["antenna_ratio"] == pytest.approx(6.4)
    assert gate_level["antenna_ratio_max"] == max_ratio
    assert gate_level["verdict"] == gate_verdict
    metal = _level(report)
    assert metal["antenna_ratio_max"] == 20000.0
    assert metal["verdict"] == metal_verdict
    if metal_verdict == "violate":
        assert metal["remedy"]["type"] == "area_reduction"
    else:
        assert gate_level["remedy"]["type"] == "perimeter_reduction"
    assert _gate(report)["antenna_verdict"] == "violate"
    assert report["status"] == "violations"
