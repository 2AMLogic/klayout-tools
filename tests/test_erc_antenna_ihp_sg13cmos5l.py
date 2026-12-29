"""ihp-sg13cmos5l antenna-ratio limit table for `klt erc --pdk ihp-sg13cmos5l`
(issue #11814). Split from `tests/test_erc.py` to respect the per-file size
ratchet; the layout is that module's ihp-sg13g2 one."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.erc import run_erc
from test_erc import _sg13g2_fixture, _sg13g2_spec, _write_spec

PINNED = (
    "https://github.com/IHP-GmbH/IHP-Open-PDK/blob/"
    "f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13cmos5l/"
    "libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_tech_default.json"
)


def _level(tmp_path, metal: str, *, area: float, limits: list | None = None):
    gds = tmp_path / "sg13cmos5l.gds"
    spec = tmp_path / "sg13cmos5l.erc.json"
    _sg13g2_fixture(gds, metal1_um2=area)
    _sg13g2_spec(spec, metal_name=metal)
    if limits is not None:
        _write_spec(spec, {**json.loads(spec.read_text()), "antenna_limits": limits})

    report = run_erc(str(gds), str(spec), pdk="ihp-sg13cmos5l")

    assert report["pdk"] == "ihp-sg13cmos5l"
    levels = report["gates"][0]["levels"]
    return report, next(lvl for lvl in levels if lvl["layer"] == metal)


@pytest.mark.parametrize("metal", ["Metal1", "Metal2", "Metal3", "Metal4", "TopMetal1"])
@pytest.mark.parametrize(("area", "verdict"), [(250.0, "violate"), (150.0, "pass")])
def test_sg13cmos5l_antenna_ratio_verdict(tmp_path, metal, area, verdict):
    _, level = _level(tmp_path, metal, area=area)

    assert level["antenna_ratio_max"] == pytest.approx(200.0)
    assert level["verdict"] == verdict
    assert level["antenna_ratio_source"] == (
        f"{PINNED} rule 'Ant_b', IHP-Open-PDK f7bca32, w/o-diode limit"
    )


@pytest.mark.parametrize("metal", ["Metal5", "TopMetal2"])
def test_sg13cmos5l_forbidden_metal_is_unchecked(tmp_path, metal):
    report, level = _level(tmp_path, metal, area=250.0)

    assert level["verdict"] == "unchecked"
    assert level["antenna_ratio_max"] is None
    assert report["status"] == "not_checked"


@pytest.mark.parametrize("metal", ["Metal5", "TopMetal2"])
def test_sg13cmos5l_forbidden_metal_takes_a_spec_limit(tmp_path, metal):
    limit = {"layer": metal, "max_ratio": 200.0, "source": "test"}

    _, level = _level(tmp_path, metal, area=250.0, limits=[limit])

    assert level["verdict"] == "violate"
    assert level["antenna_ratio_source"] == "spec antenna_limits[0]: test"


def test_sg13cmos5l_discloses_unevaluated_gate_rule(tmp_path):
    report, level = _level(tmp_path, "TopMetal1", area=150.0)

    assert level["verdict"] == "pass"
    assert report["antenna_rules_not_evaluated"] == [
        {
            "pdk": "ihp-sg13cmos5l",
            "layer": "GatPoly",
            "rule": "Ant.a",
            "source": PINNED.replace("sg13cmos5l_tech_default.json", "antenna.drc"),
            "reason": "not_built_in",
        }
    ]


def test_cli_accepts_pdk_ihp_sg13cmos5l(tmp_path, capsys):
    gds = tmp_path / "sg13cmos5l.gds"
    spec = tmp_path / "sg13cmos5l.erc.json"
    _sg13g2_fixture(gds, metal1_um2=10.0)
    _sg13g2_spec(spec, metal_name="TopMetal1")

    code = main(
        ["erc", str(gds), str(spec), "--pdk", "ihp-sg13cmos5l", "--format", "json"]
    )

    assert code == 0
    assert json.loads(capsys.readouterr().out)["pdk"] == "ihp-sg13cmos5l"
