"""Curated ASAP7 stack-up table (``klayout_tools.pdk_stackup_asap7``, issue
#10062), checked against the published figures it cites -- the MEJ paper
shipped in ``The-OpenROAD-Project/asap7`` at ``d24f8b85`` (``asap7_pdk_r1p7``
``docs/mej_paper_asap7.pdf``), the ISQED 2017 Table II values as quoted in the
issue, the PDK's own layer map and OpenROAD's ``setRC.tcl`` -- plus the live
tech-LEF overlay through the descriptor-root layout
``scripts/assemble-asap7-pdk-root.py`` writes. Every published figure below is
transcribed independently of the module under test; installs are fabricated
under ``tmp_path`` (the pattern ``tests/test_pdk_stackup.py`` uses).
"""

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_stackup
from klayout_tools.cli import main
from klayout_tools.pdk_stackup_asap7 import ASAP7_STACKUP

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# Published figures, transcribed independently of the module under test.
# --------------------------------------------------------------------------- #

#: MEJ paper Table 1, "Width/drawn (nm)". The via tiers land on these metals
#: (VIA0-VIA3 18, VIA4-VIA5 24, VIA6-VIA7 32, VIA8 40).
_MEJ_WIDTH_NM = {
    "M1": 18,
    "M2": 18,
    "M3": 18,
    "M4": 24,
    "M5": 24,
    "M6": 32,
    "M7": 32,
    "M8": 40,
    "M9": 40,
}
_ASPECT_RATIO = 2.0  # "Metal and via aspect ratios follow [13] at 2:1"
_IMD_HEIGHT_FACTOR = 1.1  # ISQED 2017 Table II, "1.1x IMD/via heights"
_BULK_CU_UOHM_CM = 1.68

#: ISQED 2017 Table II, as quoted in issue #10062.
_TABLE_II_SHEET = {
    "M1": 1.20,
    "M2": 1.20,
    "M3": 1.20,
    "M4": 0.77,
    "M5": 0.77,
    "M6": 0.50,
    "M7": 0.50,
    "M8": 0.36,
    "M9": 0.36,
}
_TABLE_II_VIA = {
    "V1": 17.2,
    "V2": 17.2,
    "V3": 17.2,
    "V4": 11.8,
    "V5": 11.8,
    "V6": 8.2,
    "V7": 8.2,
    "V8": 6.3,
}
_TABLE_II_ER = 2.9

#: `cdslib/asap7_TechLib_10/asap7_fromAPR_08b.layermap` (asap7_pdk_r1p7
#: 58d72c9d), drawing purpose.
_LAYERMAP = {
    "M1": "19/0",
    "V1": "21/0",
    "M2": "20/0",
    "V2": "25/0",
    "M3": "30/0",
    "V3": "35/0",
    "M4": "40/0",
    "V4": "45/0",
    "M5": "50/0",
    "V5": "55/0",
    "M6": "60/0",
    "V6": "65/0",
    "M7": "70/0",
    "V7": "75/0",
    "M8": "80/0",
    "V8": "85/0",
    "M9": "90/0",
    "V9": "95/0",
}

#: `flow/platforms/asap7/setRC.tcl` (OpenROAD-flow-scripts bf9f1d2b), kOhm.
_SET_RC_VIA_KOHM = {
    "V1": 1.72e-2,
    "V2": 1.72e-2,
    "V3": 1.72e-2,
    "V4": 1.18e-2,
    "V5": 1.18e-2,
    "V6": 8.20e-3,
    "V7": 8.20e-3,
    "V8": 6.30e-3,
}


def _extents(table):
    """name -> (z0, z1), in stack order."""
    return {
        name: (z0, z0 + thickness)
        for name, _kind, _lef, _gds, _material, z0, thickness in table["conductors"]
    }


def _slabs(table):
    return {name: (z0, z1) for name, _m, z0, z1, _eps, _note in table["dielectrics"]}


def _expected_extents():
    """The papers' rules applied: thickness 2x the width, via height 1.1x the
    metal it lands on, accumulated from z = 0 at M1's bottom."""
    extents = {}
    z = 0.0
    for index in range(1, 10):
        metal, via = f"M{index}", f"V{index}"
        thickness = _MEJ_WIDTH_NM[metal] * _ASPECT_RATIO / 1000.0
        extents[metal] = (z, z + thickness)
        z += thickness
        if via in _TABLE_II_VIA:
            extents[via] = (z, z + _IMD_HEIGHT_FACTOR * thickness)
            z += _IMD_HEIGHT_FACTOR * thickness
    return extents


# --------------------------------------------------------------------------- #
# 1. The curated table against the published figures.
# --------------------------------------------------------------------------- #


def test_conductors_follow_the_published_aspect_ratio_rules():
    expected = _expected_extents()
    curated = _extents(ASAP7_STACKUP)
    assert list(curated) == list(expected)
    for name in expected:
        assert curated[name] == pytest.approx(expected[name]), name


def test_every_via_keeps_the_mej_papers_2_to_1_aspect_ratio():
    """Each isolator is 1.1x the lower metal's thickness -- the reading of
    "1.1x IMD/via heights" under which a via is 2.2:1 (1.1 x 36 / 18), i.e.
    the MEJ paper's "via aspect ratios ... at 2:1", not 1.1:1."""
    extents = _extents(ASAP7_STACKUP)
    order = list(extents)
    for below, above in zip(order, order[1:], strict=False):
        assert extents[below][1] == pytest.approx(extents[above][0], abs=1e-12)
        if above.startswith("V"):
            metal_t = extents[below][1] - extents[below][0]
            via_h = extents[above][1] - extents[above][0]
            assert via_h == pytest.approx(_IMD_HEIGHT_FACTOR * metal_t)
            assert via_h / (_MEJ_WIDTH_NM[below] / 1000.0) == pytest.approx(2.2)


def test_dielectrics_partition_the_stack_and_embed_every_conductor():
    slabs = list(_slabs(ASAP7_STACKUP).values())
    m9 = _extents(ASAP7_STACKUP)["M9"]
    assert slabs[0][0] == 0.0
    assert slabs[-1] == pytest.approx(m9)
    for current, following in zip(slabs, slabs[1:], strict=False):
        assert current[1] == pytest.approx(following[0], abs=1e-12)
    for name, (z0, z1) in _extents(ASAP7_STACKUP).items():
        containing = [
            n for n, (d0, d1) in _slabs(ASAP7_STACKUP).items() if d0 <= z0 and z1 <= d1
        ]
        assert len(containing) == 1, (name, containing)
    assert "pmd" not in _slabs(ASAP7_STACKUP)  # z = 0 is M1's bottom


def test_permittivity_is_the_published_low_k_value():
    assert len(ASAP7_STACKUP["dielectrics"]) == 9
    for name, material, _z0, _z1, permittivity, _note in ASAP7_STACKUP["dielectrics"]:
        assert permittivity == _TABLE_II_ER, name
        assert material == "low-k dielectric"


def test_material_is_copper_and_gds_layers_match_the_layermap():
    for name, _kind, lef_layer, gds_layer, material, _z0, _t in ASAP7_STACKUP[
        "conductors"
    ]:
        assert material == "copper"  # MEJ 4.4: Cu with a TaN barrier and Ru liner
        assert gds_layer == _LAYERMAP[name]
        assert lef_layer == name
    assert "V9" not in _extents(ASAP7_STACKUP)  # no published width -> not emitted
    assert "Pad" not in _extents(ASAP7_STACKUP)


def test_curated_resistance_is_table_ii_and_orfs_agrees_on_the_vias():
    for name, kind, lef_layer, *_ in ASAP7_STACKUP["conductors"]:
        published = ASAP7_STACKUP["curated_resistance"][lef_layer]
        if kind == "conductor":
            assert published == {"sheet_resistance_ohm_per_sq": _TABLE_II_SHEET[name]}
        else:
            assert published == {"via_resistance_ohm": _TABLE_II_VIA[name]}
            assert _TABLE_II_VIA[name] == pytest.approx(1000 * _SET_RC_VIA_KOHM[name])


def test_resistances_imply_monotone_effective_resistivities():
    """Corroboration arithmetic for the 1.1x reading. R_s * t gives 4.32 /
    3.70 / 3.20 / 2.88 uohm-cm; R * A / h gives 14.1 / 12.9 / 11.9 / 11.5
    uohm-cm -- both monotone and above bulk Cu, the plug a factor 3-4 above
    the line (the 1.1:1 reading would make it 28.1 / 25.7 / 23.9 / 22.9)."""
    thickness = {n: z1 - z0 for n, (z0, z1) in _extents(ASAP7_STACKUP).items()}
    line = [_TABLE_II_SHEET[m] * thickness[m] * 100.0 for m in ("M1", "M4", "M6", "M8")]
    assert line == pytest.approx([4.32, 3.696, 3.20, 2.88], rel=1e-6)
    plug = [
        _TABLE_II_VIA[v]
        * (_MEJ_WIDTH_NM[v.replace("V", "M")] * 1e-9) ** 2
        / (thickness[v] * 1e-6)
        * 1e8
        for v in ("V1", "V4", "V6", "V8")
    ]
    assert plug == pytest.approx([14.1, 12.9, 11.9, 11.5], rel=5e-3)
    assert min(plug) > max(line) > _BULK_CU_UOHM_CM


def test_unpublished_quantities_are_null_not_guessed():
    """No open ASAP7 source states a substrate doping, a wafer thickness, the
    PMD/MOL height under M1 or a passivation over M9; each is recorded as
    absent rather than filled with a plausible figure."""
    substrate = ASAP7_STACKUP["substrate"]
    assert substrate["material"] == "silicon"
    assert substrate["z1_um"] == 0.0  # the origin: M1's bottom
    assert substrate["z0_um"] is None
    assert substrate["resistivity_ohm_cm"] is None
    assert substrate["permittivity"] == 11.9  # textbook crystalline silicon
    assert substrate["loss_tangent"] is None
    assert "NOT the silicon surface" in substrate["source"]
    assert _slabs(ASAP7_STACKUP)["ild10"] == pytest.approx(
        _extents(ASAP7_STACKUP)["M9"]
    )
    for _name, _m, _z0, _z1, _eps, note in ASAP7_STACKUP["dielectrics"]:
        assert note is None or "no open ASAP7 source states" in note


def test_substrate_layers_is_the_single_uniform_bulk():
    layers = pdk_stackup._substrate_layers(ASAP7_STACKUP)
    assert layers == [ASAP7_STACKUP["substrate"]]
    assert layers[0]["z1_um"] == ASAP7_STACKUP["substrate"]["z1_um"]


# --------------------------------------------------------------------------- #
# 2. Live tech-LEF overlay through the descriptor-root install layout.
# --------------------------------------------------------------------------- #

#: Geometry-only statements of `techlef_misc/asap7_tech_1x_201209.lef`
#: (asap7sc7p5t_28 f970bd3c): the LEF states no THICKNESS or RESISTANCE.
_TECH_LEF = """\
VERSION 5.8 ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS

LAYER M1
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
 PITCH 0.036 ;
 WIDTH 0.018 ;
 SPACING 0.018 ;
END M1

LAYER V1
  TYPE CUT ;
 SPACING 0.018 ;
 WIDTH 0.018 ;
END V1

LAYER M9
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
 PITCH 0.08 0.08 ;
 WIDTH 0.04 ;
END M9
"""


def _descriptor_root(store, *, with_tech_lef=True):
    """The root `scripts/assemble-asap7-pdk-root.py` writes: `klt-pdk.json`
    mapping `libs_ref` to `libs/`, with the 1x tech LEF staged as a nominal
    `.tlef` under `libs/<lib>/techlef/`."""
    root = store / "asap7"
    (root / "klayout" / "tech").mkdir(parents=True)
    (root / "klt-pdk.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "variant": "asap7",
                "assets": {"libs_ref": "libs", "klayout": "klayout"},
                "liberty": {},
                "views": {},
            }
        ),
        encoding="utf-8",
    )
    if with_tech_lef:
        techlef = root / "libs" / "asap7sc7p5t_rvt" / "techlef"
        techlef.mkdir(parents=True)
        (techlef / "asap7sc7p5t_rvt__nom.tlef").write_text(_TECH_LEF, encoding="utf-8")
    return store


def _conductor(report, name):
    return next(c for c in report["conductors"] if c["name"] == name)


def test_descriptor_root_overlay_reports_the_published_resistance(tmp_path):
    """The install's 1x tech LEF is found as the `nom` source but declares no
    electrical field, so every reported number is curated and
    `resistance_source` says so for each conductor."""
    store = _descriptor_root(tmp_path / "store")

    report = pdk_stackup.stackup(variant="asap7", root=str(store))

    assert report["family"] == "asap7"
    assert report["available_corners"] == ["nom"]
    assert [(s["cell_library"], s["corner"]) for s in report["sources"]] == [
        ("asap7sc7p5t_rvt", "nom")
    ]
    assert report["sources"][0]["tech_lef"].endswith("asap7sc7p5t_rvt__nom.tlef")
    m1 = _conductor(report, "M1")
    assert m1["gds_layer"] == "19/0"
    assert (m1["z0_um"], m1["z1_um"]) == pytest.approx((0.0, 0.036))
    assert m1["lef_thickness_um"] is None
    assert m1["thickness_source"] == "curated"
    assert m1["sheet_resistance_ohm_per_sq"] == 1.20
    assert m1["resistance_source"] == "curated"
    assert m1["conductivity_S_per_m"] == pytest.approx(1.0 / (1.20 * 0.036e-6))
    v1 = _conductor(report, "V1")
    assert (v1["z0_um"], v1["z1_um"]) == pytest.approx((0.036, 0.0756))
    assert v1["via_resistance_ohm"] == 17.2
    assert v1["resistance_source"] == "curated"
    assert v1["conductivity_S_per_m"] is None
    m9 = _conductor(report, "M9")
    assert (m9["z0_um"], m9["z1_um"]) == pytest.approx((0.8652, 0.9452))
    assert m9["sheet_resistance_ohm_per_sq"] == 0.36
    assert {c["resistance_source"] for c in report["conductors"]} == {"curated"}
    assert sum("declares RESISTANCE RPERSQ" in w for w in report["warnings"]) == 9
    assert sum("declares RESISTANCE;" in w for w in report["warnings"]) == 8
    assert report["substrate_layers"] == [report["substrate"]]


def test_descriptor_root_without_a_tech_lef_keeps_the_curated_resistance(tmp_path):
    store = _descriptor_root(tmp_path / "store", with_tech_lef=False)

    report = pdk_stackup.stackup(variant="asap7", root=str(store))

    assert report["sources"] == []
    assert _conductor(report, "M4")["sheet_resistance_ohm_per_sq"] == 0.77
    assert _conductor(report, "M4")["resistance_source"] == "curated"
    assert any(
        w.startswith("no tech LEF found under this install's libs.ref:")
        and w.endswith("fall back to the curated table")
        for w in report["warnings"]
    )
    assert not any("conductivity is unavailable" in w for w in report["warnings"])


def test_cli_json_payload_for_the_descriptor_root(tmp_path, capsys):
    store = _descriptor_root(tmp_path / "store")

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(store),
            "--pdk",
            "asap7",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["family"] == "asap7"
    assert len(payload["conductors"]) == 17
    assert [d["permittivity"] for d in payload["dielectrics"]] == [2.9] * 9
    assert payload["substrate"]["resistivity_ohm_cm"] is None
    assert payload["substrate_layers"] == [payload["substrate"]]
    assert any("d24f8b85" in r for r in payload["curated_source"]["references"])


def test_flat_lambdapdk_layout_resolves_the_same_table(tmp_path):
    """The `base/setup/klayout`, `base/apr`, `libs` tree `klt pdk` also
    discovers (no descriptor): same family, no tech LEF staged."""
    root = tmp_path / "asap7"
    for part in ("base/setup/klayout", "base/apr", "libs"):
        (root / part).mkdir(parents=True)

    report = pdk_stackup.stackup(root=str(root))

    assert report["pdk"] == "asap7"
    assert report["family"] == "asap7"
    assert Path(report["root"]).resolve() == root.resolve()
    assert report["sources"] == []
