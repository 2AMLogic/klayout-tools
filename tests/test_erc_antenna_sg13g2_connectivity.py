"""Which metal and connections decide the SG13G2 `Ant_e` credit (issue
#11761): the runset's, not the spec-defined `klt erc` graph's."""

from __future__ import annotations

import pytest

from _erc_antenna_sg13g2_support import (
    _case,
    _gate,
    _level,
    _spec_dict,
)


def test_gates_joined_above_a_level_do_not_dilute_it_into_a_pass(tmp_path):
    """The runset measures Metal1 before the Metal2 bridge exists, so the
    first gate's own 1 um^2 is the denominator there, not the net's 2 um^2."""
    report = _case(tmp_path, metal_um2=20500, bridged_gate=True)

    gate = _gate(report)
    assert gate["antenna_diode"]["credit_eligible"] is True
    assert gate["antenna_diode"]["credit_withheld_levels"] == ["Metal1", "Metal2"]
    for name in ("Metal1", "Metal2"):
        level = _level(report, name)
        assert level["antenna_ratio"] < 20000.0
        assert level["antenna_ratio_max"] == 200.0
        assert "'Ant_b'" in level["antenna_ratio_source"]
        assert level["verdict"] == "violate"
        assert level["remedy"]["type"] == "area_reduction"
    assert _level(report)["antenna_ratio"] == pytest.approx(10253.7)
    assert report["status"] == "violations"


def test_bridged_gates_keep_the_credit_when_the_smallest_gate_bounds_it(tmp_path):
    report = _case(tmp_path, bridged_gate=True)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == []
    assert _level(report)["antenna_ratio_max"] == 20000.0
    assert report["status"] == "clean"


def test_metal_joined_only_through_diffusion_withholds_the_credit(tmp_path):
    """The runset's Metal1 net includes the plate across the diffusion
    (ratio over 20000); ERC's does not, so the bar's ratio proves nothing."""
    report = _case(tmp_path, diffusion_strap="joined")

    gate = _gate(report)
    assert gate["antenna_diode"]["credit_eligible"] is True
    assert gate["antenna_diode"]["credit_withheld_levels"] == ["Metal1", "Metal2"]
    for name in ("Metal1", "Metal2"):
        level = _level(report, name)
        assert level["antenna_ratio"] == pytest.approx(253.2)
        assert level["antenna_ratio_max"] == 200.0
        assert level["verdict"] == "violate"
        assert level["remedy"]["type"] == "area_reduction"
    assert report["status"] == "violations"


def test_gap_in_the_shared_diffusion_restores_the_credit(tmp_path):
    report = _case(tmp_path, diffusion_strap="gapped")

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == []
    assert _level(report)["antenna_ratio_max"] == 20000.0
    assert report["status"] == "clean"


_METAL1_RESISTOR = {"name": "res", "body_layer": "8/29", "on": "Metal1"}


@pytest.mark.parametrize(
    ("deck", "devices"), [("sg13g2", []), (None, [_METAL1_RESISTOR])]
)
def test_metal_cut_out_as_a_device_body_still_counts(tmp_path, deck, devices):
    """The runset measures the continuous drawn Metal1; the carve-out keeps
    the plate off ERC's net."""
    spec = _spec_dict(devices=devices)
    report = _case(tmp_path, spec=spec, deck=deck, resistor_to_plate=True)

    assert _gate(report)["antenna_diode"]["credit_eligible"] is True
    assert "Metal1" in _gate(report)["antenna_diode"]["credit_withheld_levels"]
    level = _level(report)
    assert level["antenna_ratio"] < 20000.0
    assert level["antenna_ratio_max"] == 200.0
    assert level["verdict"] == "violate"
    assert report["status"] == "violations"


def test_metal_behind_a_via_the_spec_omits_still_counts(tmp_path):
    spec = _spec_dict()
    spec["vias"] = spec["vias"][:1]
    report = _case(tmp_path, spec=spec, metal2_um2=20100)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == ["Metal2"]
    # Metal1 is measured before Via1 exists, so its evidence still holds.
    assert _level(report)["antenna_ratio_max"] == 20000.0
    level = _level(report, "Metal2")
    assert level["antenna_ratio"] == pytest.approx(253.2)
    assert level["antenna_ratio_max"] == 200.0
    assert level["verdict"] == "violate"
    assert report["status"] == "violations"


@pytest.mark.parametrize("name", [None, "m2"])
def test_upper_metal_the_report_does_not_grade_counts_below(tmp_path, name):
    """With Metal2 omitted, or named so that no limit applies, nothing else
    would answer for the runset's ``Ant.e_Metal2``."""
    spec = _spec_dict()
    metal2 = spec["stackup"].pop()
    spec["vias"] = spec["vias"][:1]
    if name is not None:
        spec["stackup"].append({**metal2, "name": name})
    report = _case(tmp_path, spec=spec, metal2_um2=20100)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == ["Metal1"]
    assert _level(report)["verdict"] == "violate"
    assert report["status"] == "violations"


def test_small_foreign_metal_on_the_shared_diffusion_keeps_the_credit(tmp_path):
    """A second net on the diffusion is measured, not assumed to be large."""
    report = _case(tmp_path, diffusion_strap="joined_small")

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == []
    assert _level(report)["antenna_ratio_max"] == 20000.0
    assert report["status"] == "clean"


def test_credit_withheld_above_metal1_does_not_jump_down(tmp_path):
    report = _case(tmp_path, metal2_um2=20500, bridged_gate=True)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == ["Metal2"]
    assert _level(report)["verdict"] == "pass"
    remedy = _level(report, "Metal2")["remedy"]
    assert remedy["type"] == "area_reduction"
    assert remedy["target_layer"] is None


@pytest.mark.parametrize(
    ("metal2_um2", "status"), [(0.0, "clean"), (20100, "violations")]
)
def test_case_varied_metal_role_names_are_credited_by_drawn_layer(
    tmp_path, metal2_um2, status
):
    """PDK limits match role names case-insensitively, so the credit cannot
    look a level up by its spelling."""
    spec = _spec_dict()
    for entry in spec["stackup"][1:]:
        entry["name"] = entry["name"].lower()
    for via in spec["vias"]:
        via["between"] = [n if n == "GatPoly" else n.lower() for n in via["between"]]
    report = _case(tmp_path, spec=spec, metal2_um2=metal2_um2)

    assert _level(report, "metal1")["antenna_ratio_max"] == 20000.0
    assert _level(report, "metal1")["verdict"] == "pass"
    assert report["status"] == status


def test_level_drawn_off_the_sg13g2_metals_is_not_credited(tmp_path):
    """A role can take a metal's limit by name while drawn somewhere else,
    where the runset graph has nothing to measure."""
    spec = _spec_dict()
    spec["stackup"].append({"name": "Metal3", "layer": "200/0"})
    report = _case(tmp_path, spec=spec)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == ["Metal3"]
    assert _level(report, "Metal3")["antenna_ratio_max"] == 200.0
    assert _level(report)["antenna_ratio_max"] == 20000.0
