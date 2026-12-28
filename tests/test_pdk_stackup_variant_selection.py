"""Which install a selector resolves to, and what it reports (issue #10063).

A bare selector needs an install with that exact name, ``$PDK`` and the
omitted-selector path (first sorted variant) are unchanged, ``--pdk-root``
restricts discovery, and the substrate and family surface stay family-level
for every curated variant.
"""

import pytest

from _pdk_stackup_support import (
    _GF180MCU_VARIANTS,
    _conductor,
    _curated_conductors,
    _gf180mcu_variant_install,
    _make_install,
    _sky130_ab_install,
    _sky130_install,
    _sky130_layers,
    _write_tech_lef,
)
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk, pdk_stackup

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")


def test_exact_bare_sky130_install_uses_the_sky130a_table_byte_for_byte(tmp_path):
    """An install actually named ``sky130`` (no suffix) keeps the sky130A
    coordinates exactly."""
    root = tmp_path / "install"
    _make_install(root, "sky130")

    report = pdk_stackup.stackup(variant="sky130", root=str(root))

    assert report["pdk"] == "sky130"
    assert report["family"] == "sky130"
    assert _curated_conductors(pdk_stackup._SKY130_STACKUP) == {
        c["name"]: (c["z0_um"], c["curated_thickness_um"]) for c in report["conductors"]
    }
    assert _conductor(report, "via")["thickness_um"] == 0.27
    assert _conductor(report, "met5")["z0_um"] == 5.3711


def test_exact_bare_gf180mcu_install_uses_the_legacy_gf180mcud_table(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "gf180mcu")

    report = pdk_stackup.stackup(variant="gf180mcu", root=str(root))

    assert report["pdk"] == "gf180mcu"
    assert report["family"] == "gf180mcu"
    assert _curated_conductors(pdk_stackup._GF180MCU_STACKUP) == {
        c["name"]: (c["z0_um"], c["curated_thickness_um"]) for c in report["conductors"]
    }
    assert len(report["conductors"]) == 9


@pytest.mark.parametrize(
    ("selector", "installed"),
    [
        # a non-default-only root ...
        ("sky130", "sky130B"),
        ("gf180mcu", "gf180mcuC"),
        # ... and a root holding only the family's default variant
        ("sky130", "sky130A"),
        ("gf180mcu", "gf180mcuD"),
    ],
)
def test_bare_selector_requires_an_install_with_that_exact_name(
    tmp_path, selector, installed
):
    root = tmp_path / "install"
    _make_install(root, installed)

    with pytest.raises(pdk.PdkNotFoundError, match=f"variant '{selector}'"):
        pdk_stackup.stackup(variant=selector, root=str(root))


def test_env_pdk_selects_sky130b_with_its_own_geometry_and_tech_lefs(
    tmp_path, monkeypatch
):
    root = tmp_path / "install"
    variant_dirs = _sky130_ab_install(root)
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.setenv("PDK", "sky130B")

    report = pdk_stackup.stackup()

    assert report["pdk"] == "sky130B"
    assert _conductor(report, "via")["thickness_um"] == 0.565
    assert _conductor(report, "met5")["z0_um"] == 5.6661
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["sky130B"]))
        for source in report["sources"]
    )


def test_env_pdk_selects_gf180mcua_with_its_own_geometry_and_tech_lefs(
    tmp_path, monkeypatch
):
    root = tmp_path / "install"
    variant_dirs = {
        variant: _gf180mcu_variant_install(root, variant)
        for variant in _GF180MCU_VARIANTS
    }
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.setenv("PDK", "gf180mcuA")

    report = pdk_stackup.stackup()

    assert report["pdk"] == "gf180mcuA"
    assert [c["name"] for c in report["conductors"]] == [
        "met1",
        "via1",
        "met2",
        "via2",
        "met3",
    ]
    assert _conductor(report, "met3")["lef_thickness_um"] == 3.035
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["gf180mcuA"]))
        for source in report["sources"]
    )


def test_omitted_selector_on_an_all_variants_root_reports_the_first_sorted_variant(
    tmp_path, monkeypatch
):
    """With neither selector nor ``$PDK``, discovery picks ``gf180mcuA``
    (first in sorted order) -- and must report *its* three-metal geometry
    and *its* LEFs, not the family's five-metal default (the defect)."""
    root = tmp_path / "install"
    variant_dirs = {
        variant: _gf180mcu_variant_install(root, variant)
        for variant in _GF180MCU_VARIANTS
    }
    monkeypatch.setenv("PDK_ROOT", str(root))

    report = pdk_stackup.stackup()

    assert report["pdk"] == "gf180mcuA"
    assert len(report["conductors"]) == 5
    assert report["conductors"][-1]["name"] == "met3"
    assert report["conductors"][-1]["lef_thickness_um"] == 3.035
    assert {d["name"] for d in report["dielectrics"]} == {
        "pmd",
        "ild2",
        "ild3",
        "ild4",
    }
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["gf180mcuA"]))
        for source in report["sources"]
    )


@pytest.mark.parametrize("only", ["gf180mcuA", "sky130B"])
def test_omitted_selector_on_a_single_variant_root_reports_that_variant(
    tmp_path, monkeypatch, only
):
    root = tmp_path / "install"
    if only == "sky130B":
        variant_dir = _make_install(root, "sky130B")
        for corner in ("min", "nom", "max"):
            _write_tech_lef(
                variant_dir, "sky130_fd_sc_hd", corner, _sky130_layers(corner)
            )
        expected_conductors, top_z0, top_thickness = 11, 5.6661, 1.26
    else:
        variant_dir = _gf180mcu_variant_install(root, only)
        expected_conductors, top_z0, top_thickness = 5, 3.53, 0.55

    report = pdk_stackup.stackup(root=str(root))

    assert report["pdk"] == only
    assert len(report["conductors"]) == expected_conductors
    top = report["conductors"][-1]
    assert (top["z0_um"], top["thickness_um"]) == (top_z0, top_thickness)
    assert all(
        source["tech_lef"].startswith(str(variant_dir)) for source in report["sources"]
    )


def test_explicit_selector_overrides_env_pdk(tmp_path, monkeypatch):
    root = tmp_path / "install"
    variant_dirs = {
        variant: _gf180mcu_variant_install(root, variant)
        for variant in ("gf180mcuA", "gf180mcuD")
    }
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.setenv("PDK", "gf180mcuA")

    from_env = pdk_stackup.stackup()
    assert from_env["pdk"] == "gf180mcuA"
    assert len(from_env["conductors"]) == 5

    explicit = pdk_stackup.stackup(variant="gf180mcuD")
    assert explicit["pdk"] == "gf180mcuD"
    assert len(explicit["conductors"]) == 9
    assert _conductor(explicit, "met5")["lef_thickness_um"] == 1.19
    assert all(
        source["tech_lef"].startswith(str(variant_dirs["gf180mcuD"]))
        for source in explicit["sources"]
    )


def test_explicit_pdk_root_restricts_discovery_to_that_root(tmp_path, monkeypatch):
    """An explicit ``root`` is the only candidate searched: ``$PDK_ROOT``
    may hold sky130A, but a root holding only sky130B resolves sky130B
    and refuses sky130A."""
    other = tmp_path / "other"
    _sky130_install(other)
    root = tmp_path / "install"
    variant_dir = _make_install(root, "sky130B")
    _write_tech_lef(variant_dir, "sky130_fd_sc_hd", "nom", _sky130_layers("nom"))
    monkeypatch.setenv("PDK_ROOT", str(other))

    report = pdk_stackup.stackup(root=str(root))

    assert report["pdk"] == "sky130B"
    assert report["root"] == str(root)
    assert _conductor(report, "via")["thickness_um"] == 0.565
    assert all(
        source["tech_lef"].startswith(str(variant_dir)) for source in report["sources"]
    )
    with pytest.raises(pdk.PdkNotFoundError, match="variant 'sky130A'"):
        pdk_stackup.stackup(variant="sky130A", root=str(root))


def test_other_same_family_suffix_keeps_the_family_default_geometry(tmp_path):
    """A same-family suffix outside the six curated variants keeps the
    documented legacy prefix fallback -- the family's default table -- and
    a warning says which variant's geometry that is."""
    root = tmp_path / "install"
    _make_install(root, "gf180mcuE")

    report = pdk_stackup.stackup(root=str(root))

    assert report["pdk"] == "gf180mcuE"
    assert report["family"] == "gf180mcu"
    assert _curated_conductors(pdk_stackup._GF180MCU_STACKUP) == {
        c["name"]: (c["z0_um"], c["curated_thickness_um"]) for c in report["conductors"]
    }
    assert any(
        "gf180mcuE" in warning and "gf180mcuD" in warning
        for warning in report["warnings"]
    )


@pytest.mark.parametrize(
    ("variant", "family"),
    [
        ("sky130A", "sky130"),
        ("sky130B", "sky130"),
        ("sky130", "sky130"),
        ("gf180mcuA", "gf180mcu"),
        ("gf180mcuB", "gf180mcu"),
        ("gf180mcuC", "gf180mcu"),
        ("gf180mcuD", "gf180mcu"),
        ("gf180mcu", "gf180mcu"),
    ],
)
def test_substrate_stays_family_level_for_every_curated_variant(variant, family):
    """`substrate()` needs no install and is used by substrate-resistance
    extraction; the variant split must not change any result."""
    entry = pdk_stackup.substrate(variant)

    assert entry == pdk_stackup.substrate(family)
    assert entry["family"] == family


@pytest.mark.parametrize(
    ("variant", "count"),
    [
        ("gf180mcuA", 3),
        ("gf180mcuB", 4),
        ("gf180mcuC", 5),
        ("gf180mcuD", 5),
        ("gf180mcu", 5),
    ],
)
def test_conductor_layers_name_the_variants_own_metals(variant, count):
    """`conductor_layers()` reads the curated table alone, under an empty
    search space: A's 3LM and B's 4LM stacks stop below the family deck's
    Metal5, and the vias between the metals are left out."""
    assert pdk_stackup.conductor_layers(variant) == tuple(
        f"Metal{n}" for n in range(1, count + 1)
    )


def test_family_surface_is_unchanged_by_the_variant_split():
    assert pdk_stackup.supported_families() == [
        "asap7",
        "gf180mcu",
        "sg13cmos5l",
        "sg13g2",
        "sky130",
    ]
    with pytest.raises(
        pdk_stackup.PdkStackupError,
        match="Curated families: asap7, gf180mcu, sg13cmos5l, sg13g2, sky130",
    ):
        pdk_stackup._resolve_family("ihp130")
