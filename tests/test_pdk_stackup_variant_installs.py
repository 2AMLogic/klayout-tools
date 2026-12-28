"""A resolved variant's curated geometry and its own tech-LEF overlay (issue #10063).

sky130B and gf180mcuA/B/C/D installs, fabricated under ``tmp_path``, report
the geometry curated for *that* variant and the tech-LEF figures read from the
*same* install -- including the gf180mcu top-metal thickness in both
``--thickness`` modes and the existing cross-library disagreement rule.
"""

import pytest

from _pdk_stackup_support import (
    _GF180MCU_GDS,
    _GF180MCU_VARIANTS,
    _assert_curated_stack_is_contiguous,
    _conductor,
    _dielectric,
    _expected_gf180mcu_names,
    _gf180mcu_variant_install,
    _gf180mcu_variant_layers,
    _sky130_ab_install,
    _top_curated_thickness,
    _write_tech_lef,
)
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_stackup

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")


def test_sky130b_install_reports_sky130b_geometry_and_its_own_tech_lefs(tmp_path):
    root = tmp_path / "install"
    variant_dirs = _sky130_ab_install(root)

    report = pdk_stackup.stackup(variant="sky130B", root=str(root))

    assert report["pdk"] == "sky130B"
    assert report["family"] == "sky130"
    via = _conductor(report, "via")
    assert via["z0_um"] == 1.7361
    assert via["thickness_um"] == 0.565
    assert via["curated_thickness_um"] == 0.565
    assert via["z1_um"] == pytest.approx(2.3011)
    # The via1 resistance doubling is a tech-LEF corner, not curated
    # geometry: the `nom` corner still reports 4.50 ohm per cut.
    assert via["via_resistance_ohm"] == 4.50
    expected = {
        "met2": 2.3011,
        "via2": 2.6611,
        "met3": 3.0811,
        "via3": 3.9261,
        "met4": 4.3161,
        "via4": 5.1611,
        "met5": 5.6661,
    }
    for name, z0 in expected.items():
        assert _conductor(report, name)["z0_um"] == pytest.approx(z0), name
    _assert_curated_stack_is_contiguous(report)
    # Geometry and LEF overlay come from the same install.
    assert report["sources"]
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["sky130B"]))
        for source in report["sources"]
    )


def test_sky130b_reram_corner_reports_the_doubled_via_resistance(tmp_path):
    """sky130B's `sky130_fd_sc_hd__rram__nom.tlef` states 9.00 ohm per
    via1 cut where `nom` states 4.50 -- reached through `--corner`, the
    existing live-derived path, with the geometry unchanged."""
    root = tmp_path / "install"
    _sky130_ab_install(root)

    report = pdk_stackup.stackup(variant="sky130B", root=str(root), corner="rram__nom")

    assert "rram__nom" in report["available_corners"]
    assert _conductor(report, "via")["via_resistance_ohm"] == 9.00
    assert _conductor(report, "via")["thickness_um"] == 0.565


def test_sky130a_report_beside_sky130b_is_byte_for_byte_unchanged(tmp_path):
    root = tmp_path / "install"
    variant_dirs = _sky130_ab_install(root)

    report = pdk_stackup.stackup(variant="sky130A", root=str(root))

    assert report["pdk"] == "sky130A"
    assert len(report["conductors"]) == 11
    assert _conductor(report, "via")["z0_um"] == 1.7361
    assert _conductor(report, "via")["thickness_um"] == 0.27
    assert _conductor(report, "met2")["z0_um"] == 2.0061
    assert _conductor(report, "met5")["z0_um"] == 5.3711
    passivation = _dielectric(report, "passivation")
    assert (passivation["z0_um"], passivation["z1_um"]) == (5.3711, 7.2311)
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["sky130A"]))
        for source in report["sources"]
    )


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_gf180mcu_variant_reports_its_true_metal_count_and_top_metal(tmp_path, variant):
    """Acceptance criterion (issue #10063): each variant emits its own
    metal count, GDS mapping, and curated/tech-LEF top-metal thickness,
    with the existing mismatch warning and a contiguous curated stack."""
    root = tmp_path / "install"
    variant_dir = _gf180mcu_variant_install(root, variant)
    facts = _GF180MCU_VARIANTS[variant]

    report = pdk_stackup.stackup(variant=variant, root=str(root))

    assert report["pdk"] == variant
    assert report["family"] == "gf180mcu"
    conductors = report["conductors"]
    names = _expected_gf180mcu_names(facts["metals"])
    assert [c["name"] for c in conductors] == names
    assert [c["gds_layer"] for c in conductors] == [
        _GF180MCU_GDS[name] for name in names
    ]
    top = conductors[-1]
    assert top["name"] == f"met{facts['metals']}"
    assert top["kind"] == "conductor"
    assert top["curated_thickness_um"] == _top_curated_thickness(variant, top["name"])
    assert top["lef_thickness_um"] == facts["top_lef"]
    assert top["sheet_resistance_ohm_per_sq"] == facts["top_rpersq"]
    assert top["thickness_source"] == "curated"
    assert top["thickness_um"] == top["curated_thickness_um"]
    assert top["z1_um"] == pytest.approx(top["z0_um"] + top["curated_thickness_um"])
    assert any(
        (
            f"{top['name']}: tech LEF THICKNESS {facts['top_lef']:g} um differs from"
            f" the curated stack thickness {top['curated_thickness_um']:g} um"
        )
        in warning
        for warning in report["warnings"]
    )
    # The non-top metals carry the usual 0.54-vs-0.55 spread.
    assert _conductor(report, "met1")["lef_thickness_um"] == 0.54
    assert _conductor(report, "met1")["curated_thickness_um"] == 0.55
    _assert_curated_stack_is_contiguous(report)
    assert {d["name"] for d in report["dielectrics"]} == facts["dielectrics"]
    assert report["dielectrics"][-1]["z1_um"] == pytest.approx(top["z1_um"])
    # Geometry and LEF overlay come from the same install.
    assert all(
        source["tech_lef"].startswith(str(variant_dir)) for source in report["sources"]
    )


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_gf180mcu_variant_tech_lef_mode_selects_the_installs_top_metal_thickness(
    tmp_path, variant
):
    root = tmp_path / "install"
    _gf180mcu_variant_install(root, variant)
    facts = _GF180MCU_VARIANTS[variant]

    report = pdk_stackup.stackup(variant=variant, root=str(root), thickness="tech-lef")

    assert report["thickness_source"] == "tech-lef"
    top = report["conductors"][-1]
    assert top["thickness_source"] == "tech-lef"
    assert top["thickness_um"] == facts["top_lef"]
    assert top["z1_um"] == pytest.approx(top["z0_um"] + facts["top_lef"])
    assert top["curated_thickness_um"] == _top_curated_thickness(variant, top["name"])
    assert any(
        "differs from the curated stack thickness" in w for w in report["warnings"]
    )


def test_gf180mcua_top_metal_cross_library_disagreement_keeps_the_existing_rule(
    tmp_path,
):
    """A real gf180mcuA install's libraries disagree on Metal3's thickness:
    the GF standard-cell LEFs state 3.035 and the OSU LEFs 0.54. The
    existing cross-library rule applies unchanged -- the minimum (more
    resistive) reading is reported, `agrees` is False and a warning names
    the field -- while the curated geometry stays the magic 0.55."""
    root = tmp_path / "install"
    variant_dir = _gf180mcu_variant_install(root, "gf180mcuA")
    _write_tech_lef(
        variant_dir,
        "gf180mcu_osu_sc_gp9t3v3",
        "nom",
        _gf180mcu_variant_layers("gf180mcuA").replace(
            "THICKNESS 3.035", "THICKNESS 0.54"
        ),
    )

    report = pdk_stackup.stackup(variant="gf180mcuA", root=str(root))

    met3 = _conductor(report, "met3")
    assert met3["curated_thickness_um"] == 0.55
    assert met3["lef_thickness_um"] == 0.54
    assert met3["agrees"]["thickness_um"] is False
    assert met3["thickness_source"] == "curated"
    assert any(
        "met3: tech LEFs at corner 'nom' disagree on THICKNESS" in w
        for w in report["warnings"]
    )
    assert any(
        "met3: tech LEF THICKNESS 0.54 um differs from the curated stack"
        " thickness 0.55 um" in w
        for w in report["warnings"]
    )
    assert {source["cell_library"] for source in report["sources"]} == {
        "gf180mcu_fd_sc_mcu7t5v0",
        "gf180mcu_osu_sc_gp9t3v3",
    }
    assert all(
        source["tech_lef"].startswith(str(variant_dir)) for source in report["sources"]
    )
