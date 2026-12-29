"""SG13G2 protection-diode evidence and `Ant_e` credit for `klt erc --pdk
ihp-sg13g2` (issue #11761). Split out of `tests/test_erc.py` to respect the
per-file size ratchet."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.erc import run_erc

DBU = 0.001

ACTIV = (1, 0)
GATPOLY = (5, 0)
CONT = (6, 0)
NSD_BLOCK = (7, 21)
METAL1 = (8, 0)
METAL1_TEXT = (8, 25)
METAL2 = (10, 0)
VIA1 = (19, 0)
PSD = (14, 0)
NWELL = (31, 0)
RECOG_DIODE = (99, 31)


def _um(v: float) -> int:
    return int(round(v / DBU))


def _box(layout, cell, layer, x0, y0, x1, y1) -> None:
    cell.shapes(layout.layer(*layer)).insert(
        kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))
    )


def _label(layout, cell, x, y) -> None:
    cell.shapes(layout.layer(*METAL1_TEXT)).insert(kdb.Text("IN", _um(x), _um(y)))


def _strap_diode_to_plate(layout, top, *, gapped: bool) -> None:
    """``Activ`` from the diode to a contact under a 200 x 100 um Metal1
    plate; ``gapped`` breaks it between the two contacts."""
    for y0, y1 in [(3, 6), (7, 11)] if gapped else [(3, 11)]:
        _box(layout, top, ACTIV, 5.2, y0, 5.8, y1)
    _box(layout, top, CONT, 5.4, 10.4, 5.56, 10.56)
    _box(layout, top, METAL1, 5, 10, 205, 110)


def _layout(
    path,
    *,
    diode: str | None = "connected",
    metal_um2: float = 250.0,
    size: tuple[float, float] = (1.0, 1.0),
    markers: tuple[tuple[int, int], ...] = (RECOG_DIODE,),
    strap_source: bool = False,
    metal2_um2: float = 0.0,
    bridged_gate: bool = False,
    diffusion_strap: str | None = None,
) -> None:
    """A 1 um^2 transistor gate (3.2 um^2 of poly) on a ``metal_um2`` Metal1
    bar, beside its own contacted -- but unrelated -- source diffusion.

    ``diode`` places a child cell (``size`` um of contacted diffusion under
    ``markers``): ``"connected"`` under the bar, so it adds no metal area;
    ``"isolated"`` 0.2 um above it, carrying the bar's own label; ``"pair"``
    two connected instances; ``None`` not at all. ``strap_source`` wires the
    source diffusion to the gate. ``metal2_um2`` adds a Metal2 bar via'd onto
    the Metal1 one. ``bridged_gate`` adds a second 1 um^2 gate on its own
    1 um^2 Metal1 pad, joined to the first only through Metal2.
    ``diffusion_strap`` runs ``Activ`` from the diode to a contact under a
    separate 200 x 100 um Metal1 plate: ``"joined"`` is one diffusion,
    ``"gapped"`` breaks it between the two contacts."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    _box(layout, top, ACTIV, -1, 0, 2, 1)
    _box(layout, top, GATPOLY, 0, -0.2, 1, 3)
    _box(layout, top, CONT, 0.4, 2.4, 0.56, 2.56)
    _box(layout, top, METAL1, 0, 2, metal_um2, 3)
    _label(layout, top, 0.5, 2.5)
    _box(layout, top, CONT, -0.6, 0.4, -0.44, 0.56)
    _box(layout, top, METAL1, -0.8, 0.2, -0.2, 0.8)
    if strap_source:
        # Inside the bar's y-range it adds nothing; the riser adds 0.6 * 1.2.
        _box(layout, top, METAL1, -0.8, 0.8, -0.2, 2)
        _box(layout, top, METAL1, -0.8, 2, 0, 3)
    if metal2_um2:
        _box(layout, top, VIA1, 0.4, 2.4, 0.56, 2.56)
        _box(layout, top, METAL2, 0, 2, metal2_um2, 3)
    if bridged_gate:
        _box(layout, top, ACTIV, -1, 10, 2, 11)
        _box(layout, top, GATPOLY, 0, 9.8, 1, 13)
        _box(layout, top, CONT, 0.4, 12.4, 0.56, 12.56)
        _box(layout, top, METAL1, 0, 12, 1, 13)
        for y in (2.4, 12.4):
            _box(layout, top, VIA1, 0.4, y, 0.56, y + 0.16)
        _box(layout, top, METAL2, 0.2, 2.2, 0.8, 12.8)
    if diffusion_strap:
        _strap_diode_to_plate(layout, top, gapped=diffusion_strap == "gapped")
    if diode is not None:
        child = layout.create_cell("DIODE")
        w, h = size
        _box(layout, child, ACTIV, 0, 0, w, h)
        _box(layout, child, CONT, 0.1, 0.1, 0.26, 0.26)
        _box(layout, child, METAL1, 0, 0, w, h)
        for marker in markers:
            _box(layout, child, marker, -0.05, -0.05, w + 0.05, h + 0.05)
        if diode == "isolated":
            _label(layout, child, 0.2, 0.2)
        places = {
            "connected": [(5, 2)],
            "isolated": [(5, 3.2)],
            "pair": [(5, 2), (8, 2)],
        }
        for x, y in places[diode]:
            top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(_um(x), _um(y))))
    layout.write(str(path))


def _spec_dict(**extra) -> dict:
    return {
        "stackup": [
            {"name": "GatPoly", "layer": "5/0", "role": "gate", "active_layer": "1/0"},
            {"name": "Metal1", "layer": "8/0", "label_layer": "8/25"},
            {"name": "Metal2", "layer": "10/0"},
        ],
        "vias": [
            {"name": "Cont", "layer": "6/0", "between": ["GatPoly", "Metal1"]},
            {"name": "Via1", "layer": "19/0", "between": ["Metal1", "Metal2"]},
        ],
        **extra,
    }


def _case(tmp_path, *, spec: dict | None = None, pdk="ihp-sg13g2", **layout):
    gds, spec_path = tmp_path / "case.gds", tmp_path / "case.json"
    _layout(gds, **layout)
    spec_path.write_text(json.dumps(spec or _spec_dict()))
    return run_erc(str(gds), str(spec_path), pdk=pdk)


def _gate(report) -> dict:
    (gate,) = report["gates"]
    return gate


def _level(report, name="Metal1") -> dict:
    return next(lvl for lvl in _gate(report)["levels"] if lvl["layer"] == name)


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


def test_credit_withheld_above_metal1_does_not_jump_down(tmp_path):
    report = _case(tmp_path, metal2_um2=20500, bridged_gate=True)

    assert _gate(report)["antenna_diode"]["credit_withheld_levels"] == ["Metal2"]
    assert _level(report)["verdict"] == "pass"
    remedy = _level(report, "Metal2")["remedy"]
    assert remedy["type"] == "area_reduction"
    assert remedy["target_layer"] is None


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


@pytest.mark.parametrize("pdk", [None, "sky130", "gf180mcu"])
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
