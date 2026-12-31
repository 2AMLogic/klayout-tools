"""gf180mcu connected-diode credit on `klt erc` metal antenna levels (issue
#12368). The verdicts follow the pinned `antenna.rb` (f6eeac7): thin gate
oxide divides by ``gate + 2 * darea``, thick by ``gate + 15 * darea``."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import erc_antenna_gf180mcu_credit as credit_module
from klayout_tools.cli import main
from klayout_tools.erc import run_erc

DBU = 0.001

COMP, DNWELL, NWELL, POLY2 = (22, 0), (12, 0), (21, 0), (30, 0)
PPLUS, NPLUS, CONTACT, METAL1 = (31, 0), (32, 0), (33, 0), (34, 0)
VIA1, METAL2, VIA2, METAL3 = (35, 0), (36, 0), (38, 0), (42, 0)
DUALGATE, RES_MK = (55, 0), (110, 5)

#: A 1 um^2 gate with its own (uncontacted) source/drain, strapped up to a pad.
GATE = [
    (POLY2, (0, 0, 1, 3)),
    (COMP, (-1, 0, 2, 1)),
    (NPLUS, (-1.2, -0.2, 2.2, 1.2)),
    (CONTACT, (0.3, 2.2, 0.55, 2.45)),
]
#: The contact of the separate junction at x = 10..12.
TAP = (CONTACT, (10.5, 2.2, 10.75, 2.45))
#: 6 um^2 of N-diode, and the 0.5 um^2 one of the thin/thick probe.
NDIODE = [(COMP, (10, 1, 12, 4)), (NPLUS, (9.8, 0.8, 12.2, 4.2))]
SMALL = [(COMP, (10, 2, 11, 2.5)), (NPLUS, (9.8, 1.8, 11.2, 2.7))]
WELL = (NWELL, (9, 0, 13, 5))  # 20 um^2
PDIODE = [(COMP, (10, 1, 12, 4)), (PPLUS, (9.8, 0.8, 12.2, 4.2)), WELL]
#: Dualgate over the whole gate.
THICK = (DUALGATE, (-1.5, -0.5, 2.5, 1.5))


def _bar(length: float) -> tuple:
    return (METAL1, (0, 2, length, 3))


def _um(v: float) -> int:
    return int(round(v / DBU))


def _write(path, shapes) -> None:
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("GATE")
    for layer, coords in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*map(_um, coords)))
    layout.write(str(path))


def _spec(path, metals: int = 1, **extra) -> None:
    """poly / Metal1..Metal<metals> on the real gf180mcu layers."""
    stackup = [{"name": "poly", "role": "gate", "layer": "30/0"}]
    stackup[0]["active_layer"] = "22/0"
    vias = []
    below = "poly"
    for name, metal, cut in [
        ("Metal1", "34/0", "33/0"),
        ("Metal2", "36/0", "35/0"),
        ("Metal3", "42/0", "38/0"),
    ][:metals]:
        stackup.append({"name": name, "layer": metal})
        vias.append({"name": f"cut{name}", "layer": cut, "between": [below, name]})
        below = name
    path.write_text(json.dumps({"stackup": stackup, "vias": vias, **extra}))


def _run(tmp_path, shapes, metals: int = 1, **extra) -> dict:
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, shapes)
    _spec(spec, metals, **extra)
    return run_erc(str(gds), str(spec), pdk="gf180mcu")


def _classes(level: dict) -> dict:
    assert level["diode_credit"]["status"] == "assessed"
    return {c["oxide"]: c for c in level["diode_credit"]["oxide_classes"]}


@pytest.mark.parametrize(
    ("extra", "credit_um2"),
    [
        pytest.param([*NDIODE, TAP], 6.0, id="connected"),
        pytest.param(
            [*NDIODE, TAP, (CONTACT, (11.2, 2.2, 11.45, 2.45))], 6.0, id="two-contacts"
        ),
        pytest.param([], 0.0, id="absent"),
        pytest.param(NDIODE, 0.0, id="uncontacted"),
        pytest.param(
            [
                *NDIODE,
                (METAL1, (10, 3.3, 12, 3.8)),
                (CONTACT, (10.5, 3.4, 10.75, 3.65)),
            ],
            0.0,
            id="other-net",
        ),
        pytest.param(
            [(CONTACT, (0.3, 0.2, 0.55, 0.45)), (METAL1, (0.1, 0.1, 0.8, 2.1))],
            0.0,
            id="contact-on-gate",
        ),
    ],
)
def test_cli_credits_only_a_connected_junction(tmp_path, capsys, extra, credit_um2):
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, [*GATE, _bar(450), *extra])
    _spec(spec)

    code = main(["erc", str(gds), str(spec), "--pdk", "gf180mcu", "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    (gate,) = report["gates"]
    level = gate["levels"][1]
    (entry,) = level["diode_credit"]["oxide_classes"]
    numerator = level["diode_credit"]["numerator_area_um2"]
    assert numerator == level["cumulative_area_um2"]
    assert entry["oxide"] == "thin"
    assert entry["rule"] == "ANT.16_i_ANT.2"
    assert entry["gate_area_um2"] == 1.0
    assert entry["credit_area_um2"] == credit_um2
    assert entry["diode_multiplier"] == 2
    assert entry["effective_gate_area_um2"] == 1.0 + 2 * credit_um2
    assert entry["ratio"] == round(numerator / entry["effective_gate_area_um2"], 6)
    assert entry["ratio_max"] == 400
    assert level["antenna_ratio"] == pytest.approx(numerator)
    assert level["antenna_ratio_max"] == 400 * entry["effective_gate_area_um2"]
    verdict = "pass" if credit_um2 else "violate"
    assert entry["verdict"] == level["verdict"] == gate["antenna_verdict"] == verdict
    assert (level["antenna_ratio"] > level["antenna_ratio_max"]) is not bool(credit_um2)
    assert (level["remedy"] is None) is bool(credit_um2)
    assert "antenna.rb" in level["antenna_ratio_source"]
    assert "'ANT.16_i_ANT.2'" in level["antenna_ratio_source"]
    assert report["status"] == ("clean" if credit_um2 else "violations")
    assert code == (0 if credit_um2 else 3)


@pytest.mark.parametrize(
    ("oxide", "verdict", "ratio", "multiplier", "rule"),
    [
        ([], "violate", 451.5, 2, "ANT.16_i_ANT.2"),
        ([THICK], "pass", 106.235294, 15, "ANT.16_ii_ANT.2"),
    ],
    ids=["thin", "thick"],
)
def test_oxide_class_sets_the_multiplier(
    tmp_path, oxide, verdict, ratio, multiplier, rule
):
    report = _run(tmp_path, [*GATE, _bar(900), *SMALL, TAP, *oxide])

    level = report["gates"][0]["levels"][1]
    (entry,) = level["diode_credit"]["oxide_classes"]
    assert entry["credit_area_um2"] == 0.5
    assert entry["ratio"] == ratio
    assert (entry["diode_multiplier"], entry["rule"]) == (multiplier, rule)
    assert level["verdict"] == verdict
    assert level["antenna_ratio"] == 903


#: A second transistor on the same poly, its oxide under Dualgate.
SECOND = [
    (POLY2, (0, 3, 1, 6)),
    (COMP, (-1, 4, 2, 5)),
    (NPLUS, (-1.2, 3.8, 2.2, 5.2)),
    (DUALGATE, (-1.5, 3.5, 2.5, 5.5)),
]


def test_each_oxide_class_of_one_net_takes_its_own_credit(tmp_path):
    report = _run(tmp_path, [*GATE, *SECOND, _bar(900), *SMALL, TAP])

    (gate,) = report["gates"]
    level = gate["levels"][1]
    classes = _classes(level)
    assert gate["gate_area_um2"] == 2
    assert [c["gate_area_um2"] for c in classes.values()] == [1, 1]
    assert (classes["thin"]["ratio"], classes["thin"]["verdict"]) == (453, "violate")
    assert classes["thick"]["ratio"] == pytest.approx(906 / 8.5)
    assert classes["thick"]["verdict"] == "pass"
    assert level["verdict"] == gate["antenna_verdict"] == "violate"
    # 400 * (1 + 2 * 0.5) um^2 of thin denominator, over 2 um^2 of gate.
    assert (level["antenna_ratio"], level["antenna_ratio_max"]) == (453, 400)


def test_a_mixed_net_is_graded_per_class_without_any_diode(tmp_path):
    # 306 um^2 over 4.5 um^2 of gate passes on the total, but the 0.5 um^2 of
    # thick oxide alone is over, as the deck's thick rule reports.
    report = _run(
        tmp_path,
        [
            (POLY2, (0, 0, 1, 4.5)),
            (COMP, (-1, 0, 2, 4)),
            (COMP, (-1, 4, 2, 4.5)),
            (DUALGATE, (-1.5, 4, 2.5, 4.7)),
            (CONTACT, (0.3, 2.2, 0.55, 2.45)),
            _bar(300),
        ],
    )

    level = report["gates"][0]["levels"][1]
    classes = _classes(level)
    assert classes["thin"]["verdict"] == "pass"
    assert classes["thick"]["verdict"] == "violate"
    assert level["verdict"] == "violate"
    assert level["antenna_ratio"] > level["antenna_ratio_max"]
    assert "'ANT.16_ii_ANT.2'" in level["antenna_ratio_source"]
    assert report["gates"][0]["has_contacted_diffusion"] is False


@pytest.mark.parametrize(
    ("junction", "credit_um2"),
    [
        pytest.param(PDIODE, 6.0, id="p-diode"),
        pytest.param([*NDIODE, WELL], 20.0, id="nwell-through-ntap"),
        pytest.param([(COMP, (10, 1, 12, 4))], 0.0, id="bare-comp"),
        pytest.param([(COMP, (10, 1, 12, 4)), WELL], 0.0, id="bare-comp-in-well"),
        pytest.param(PDIODE[:2], 0.0, id="p-plus-outside-well"),
        pytest.param(
            [*NDIODE, WELL, (RES_MK, (9, 0, 13, 5))], 0.0, id="resistor-marked-tap"
        ),
        # N+ in a DNWELL is an ntap and, outside drawn Nwell, an N-diode too.
        pytest.param([*NDIODE, (DNWELL, (9, 0, 13, 5))], 6.0, id="deep-well"),
    ],
)
def test_junction_derivations_follow_the_deck(tmp_path, junction, credit_um2):
    report = _run(tmp_path, [*GATE, _bar(450), *junction, TAP])

    level = report["gates"][0]["levels"][1]
    assert _classes(level)["thin"]["credit_area_um2"] == credit_um2
    assert level["verdict"] == ("pass" if credit_um2 else "violate")


def test_an_isolated_well_is_not_credited(tmp_path):
    # A contacted N-diode beside a well whose tap nothing contacts.
    tap = [(COMP, (15, 1, 16, 2)), (NPLUS, (14.8, 0.8, 16.2, 2.2))]
    well = (NWELL, (14, 0, 17, 3))
    report = _run(tmp_path, [*GATE, _bar(450), *NDIODE, TAP, *tap, well])

    assert _classes(report["gates"][0]["levels"][1])["thin"]["credit_area_um2"] == 6


def test_a_credited_ratio_over_the_limit_still_violates(tmp_path):
    report = _run(tmp_path, [*GATE, _bar(3000), *SMALL, TAP])

    level = report["gates"][0]["levels"][1]
    assert _classes(level)["thin"]["ratio"] == pytest.approx(3003 / 2)
    assert level["verdict"] == "violate"
    assert level["antenna_ratio_max"] == 800
    assert level["remedy"]["type"] == "diode_insertion"


#: A diode on the gate's final net that only Metal2 reaches.
VIA_METAL2 = [
    *GATE,
    _bar(450),
    (COMP, (460, 1, 462, 4)),
    (NPLUS, (459.8, 0.8, 462.2, 4.2)),
    (CONTACT, (460.5, 2.2, 460.75, 2.45)),
    (METAL1, (459.9, 2, 462, 3)),
    (VIA1, (449.5, 2.3, 449.8, 2.6)),
    (VIA1, (460.1, 2.3, 460.4, 2.6)),
    (METAL2, (449, 2, 461, 3)),
]


@pytest.mark.parametrize("metals", [2, 3])
def test_credit_waits_for_the_metal_that_connects_the_diode(tmp_path, metals):
    report = _run(tmp_path, VIA_METAL2, metals=metals)

    (gate,) = report["gates"]
    by_layer = {level["layer"]: level for level in gate["levels"]}
    assert _classes(by_layer["Metal1"])["thin"]["credit_area_um2"] == 0
    assert by_layer["Metal1"]["verdict"] == "violate"
    for name in ("Metal2", "Metal3")[: metals - 1]:
        entry = _classes(by_layer[name])["thin"]
        assert entry["credit_area_um2"] == 6
        assert entry["rule"] == f"ANT.16_i_ANT.{int(name[-1]) + 1}"
        assert by_layer[name]["verdict"] == "pass"
    assert gate["antenna_verdict"] == "violate"
    assert report["status"] == "violations"


#: Two gates joined only on Metal2; only the first one's Metal1 has a diode.
SPLIT = [
    *GATE,
    _bar(900),
    *NDIODE,
    TAP,
    (POLY2, (1000, 0, 1001, 3)),
    (COMP, (999, 0, 1002, 1)),
    (CONTACT, (1000.3, 2.2, 1000.55, 2.45)),
    (METAL1, (1000, 2, 1001, 3)),
    (VIA1, (899.5, 2.3, 899.8, 2.6)),
    (VIA1, (1000.6, 2.3, 1000.9, 2.6)),
    (METAL2, (899, 2, 1001, 3)),
]


def test_a_gate_piece_without_a_diode_withholds_credit_until_joined(tmp_path):
    report = _run(tmp_path, SPLIT, metals=2)

    (gate,) = report["gates"]
    metal1, metal2 = gate["levels"][1:]
    assert gate["gate_area_um2"] == 2
    assert _classes(metal1)["thin"]["credit_area_um2"] == 0
    assert metal1["verdict"] == "violate"
    assert _classes(metal2)["thin"]["credit_area_um2"] == 6
    assert _classes(metal2)["thin"]["gate_area_um2"] == 2
    assert metal2["verdict"] == "pass"


@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        ({"gate_layer": "1/0"}, "gate_layer_not_poly2"),
        ({"active_layer": None}, "active_layer_not_comp"),
        ({"active_layer": "23/0"}, "active_layer_not_comp"),
        ({"contact_layer": "99/0"}, "no_metal1_contact"),
        ({"metal_layer": "99/0"}, "no_metal1_contact"),
    ],
)
def test_incompatible_declarations_are_explicitly_unavailable(tmp_path, patch, reason):
    # The same geometry on the substitute layers keeps the gate and net real.
    copies = {
        "gate_layer": (POLY2, (1, 0)),
        "active_layer": (COMP, (23, 0)),
        "contact_layer": (CONTACT, (99, 0)),
        "metal_layer": (METAL1, (99, 0)),
    }
    (key, value) = next(iter(patch.items()))
    shapes = [*GATE, _bar(450), *NDIODE, TAP]
    drawn, substitute = copies[key]
    shapes += [(substitute, box) for layer, box in shapes if layer == drawn]
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, shapes)
    _spec(spec)
    raw = json.loads(spec.read_text())
    entry, field = {
        "gate_layer": (raw["stackup"][0], "layer"),
        "active_layer": (raw["stackup"][0], "active_layer"),
        "contact_layer": (raw["vias"][0], "layer"),
        "metal_layer": (raw["stackup"][1], "layer"),
    }[key]
    entry[field] = value
    if value is None:
        del entry[field]
    spec.write_text(json.dumps(raw))

    (gate,) = run_erc(str(gds), str(spec), pdk="gf180mcu")["gates"]

    level = gate["levels"][1]
    assert level["diode_credit"] == {
        "status": "unavailable",
        "unavailable_reason": reason,
        "numerator_area_um2": level["cumulative_area_um2"],
        "oxide_classes": [],
    }
    assert level["antenna_ratio_max"] == 400
    assert level["verdict"] == ("violate" if level["antenna_ratio"] > 400 else "pass")


def test_a_level_off_the_gf180_metals_is_unavailable(tmp_path):
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, [*GATE, _bar(450), *NDIODE, TAP])
    _spec(spec, metals=2)
    raw = json.loads(spec.read_text())
    raw["stackup"][2]["layer"] = "99/0"
    spec.write_text(json.dumps(raw))

    (gate,) = run_erc(str(gds), str(spec), pdk="gf180mcu")["gates"]

    metal1, metal2 = gate["levels"][1:]
    assert metal1["verdict"] == "pass"
    reason = metal2["diode_credit"]["unavailable_reason"]
    assert reason == "level_layer_not_gf180_metal"
    assert metal2["verdict"] == "violate"


def test_a_via_on_the_wrong_layer_joins_nothing_for_credit(tmp_path):
    # The spec's own Metal2 strap is on 99/0: ERC connects it, the foundry
    # layers do not, so the far diode earns nothing.
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    cuts = [((99, 0), box) for layer, box in VIA_METAL2 if layer == VIA1]
    _write(gds, [*VIA_METAL2, *cuts])
    _spec(spec, metals=2)
    raw = json.loads(spec.read_text())
    raw["vias"][1]["layer"] = "99/0"
    spec.write_text(json.dumps(raw))

    (gate,) = run_erc(str(gds), str(spec), pdk="gf180mcu")["gates"]

    metal2 = gate["levels"][2]
    assert metal2["step_area_um2"] > 0
    assert _classes(metal2)["thin"]["credit_area_um2"] == 0


def test_spec_limits_keep_precedence_over_the_credit(tmp_path):
    limits = [{"layer": "Metal1", "max_ratio": 100, "source": "fixture"}]
    report = _run(tmp_path, [*GATE, _bar(450), *NDIODE, TAP], antenna_limits=limits)

    level = report["gates"][0]["levels"][1]
    assert (level["antenna_ratio_max"], level["verdict"]) == (100, "violate")
    assert level["antenna_ratio_source"] == "spec antenna_limits[0]: fixture"
    assert "diode_credit" not in level


@pytest.mark.parametrize("pdk", ["sky130", "ihp-sg13g2", None])
def test_other_profiles_carry_no_gf180_credit(tmp_path, pdk):
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, [*GATE, _bar(450), *NDIODE, TAP])
    _spec(spec)

    (gate,) = run_erc(str(gds), str(spec), pdk=pdk)["gates"]

    assert all("diode_credit" not in level for level in gate["levels"])


def test_exempt_and_findings_only_runs_carry_no_credit(tmp_path):
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, [*GATE, _bar(450), *NDIODE, TAP])
    _spec(spec, nets=[{"name": "VDD", "kind": "supply"}])
    raw = json.loads(spec.read_text())
    raw["stackup"][1]["label_layer"] = "34/10"
    spec.write_text(json.dumps(raw))
    layout = kdb.Layout()
    layout.read(str(gds))
    label = layout.layer(34, 10)
    layout.top_cell().shapes(label).insert(kdb.Text("VDD", _um(5), _um(2.5)))
    layout.write(str(gds))

    (exempt,) = run_erc(str(gds), str(spec), pdk="gf180mcu")["gates"]
    (skipped,) = run_erc(str(gds), str(spec), findings_only=True)["gates"]

    assert exempt["antenna_exemption"]["nets"] == ["VDD"]
    for gate in (exempt, skipped):
        assert all("diode_credit" not in level for level in gate["levels"])


def test_projection_antenna_only_and_text_follow_the_credit(tmp_path, capsys):
    gds, spec = tmp_path / "gate.gds", tmp_path / "erc.json"
    _write(gds, [*GATE, _bar(450), *NDIODE, TAP])
    _spec(spec)
    base = ["erc", str(gds), str(spec), "--pdk", "gf180mcu"]
    as_json = [*base, "--format", "json"]

    assert main(as_json) == 0
    full = json.loads(capsys.readouterr().out)
    assert main([*as_json, "--antenna-only"]) == 0
    only = json.loads(capsys.readouterr().out)
    assert only["gates"] == full["gates"]
    assert only["coverage"] == full["coverage"]

    assert main([*as_json, "--omit-antenna-tables"]) == 0
    projected = json.loads(capsys.readouterr().out)
    assert projected["gates"] == []
    assert projected["status"] == full["status"] == "clean"
    assert projected["antenna_summary"]["gates"]["pass"] == 1
    assert projected["antenna_summary"]["levels"][0]["violate"] == 0

    assert main(base) == 0
    assert "thin_ratio=34.846154 (credit_area=6.0 um^2 x2)" in capsys.readouterr().out

    raw = json.loads(spec.read_text())
    raw["vias"] = []
    spec.write_text(json.dumps(raw))
    main(base)
    assert "diode_credit=unavailable (no_metal1_contact)" in capsys.readouterr().out


def test_credit_lookups_stay_local_on_a_multi_gate_layout(tmp_path, monkeypatch):
    # Every junction query must be windowed to one net or one contact, never
    # the whole chip (the `has_contacted_diffusion` property of #6975).
    windows = []
    original = credit_module.ActiveIndex.intersect

    def spy(self, poly_region):
        if not poly_region.is_empty():
            windows.append(poly_region.bbox().height())
        return original(self, poly_region)

    monkeypatch.setattr(credit_module.ActiveIndex, "intersect", spy)
    shapes = [
        (layer, (left, bottom + 100 * i, right, top + 100 * i))
        for i in range(5)
        for layer, (left, bottom, right, top) in [*GATE, _bar(450), *NDIODE, TAP]
    ]

    report = _run(tmp_path, shapes)

    assert [g["antenna_verdict"] for g in report["gates"]] == ["pass"] * 5
    assert windows and max(windows) <= _um(5)
