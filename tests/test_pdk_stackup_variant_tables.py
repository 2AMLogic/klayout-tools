"""Variant-level curated stackup tables (`klt pdk stackup`, issue #10063).

A family prefix is not one stack: sky130B's ReRAM via1 and the gf180mcuA/B/C/D
BEOL metal-count split each have their own magic `height` stanza, and each
table is asserted here against an independent transcription of its own
published source. These tests read no install; the live tech-LEF overlay,
variant resolution and CLI surface are in the sibling
`tests/test_pdk_stackup_variant_*.py` modules, and the original per-family
checks stay in `tests/test_pdk_stackup.py`.
"""

import pytest

from _pdk_stackup_support import (
    _GF180MCU_GDS,
    _GF180MCU_MAGIC_TO_LAYER,
    _GF180MCU_VARIANTS,
    _MAGIC_TO_LAYER,
    _curated_conductors,
    _expected_gf180mcu_names,
)
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_stackup

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")


#: The open_pdks ``sky130B.tech`` ``height`` stanza (lines 5078-5096 at
#: ``f6eeac7``), transcribed independently of the module under test. Only
#: ``v1`` and every level above it differ from sky130A's stanza: sky130B
#: builds with ``-DRERAM``, inserting the ReRAM module between met1 and
#: met2, which thickens via1 from 0.27 to 0.565 um and lifts met2-met5 and
#: via2-via4 by exactly that 0.295 um.
_MAGIC_HEIGHT_STANZA_SKY130B = {
    "allli": (0.9361, 0.10),
    "mcon": (1.0361, 0.34),
    "allm1": (1.3761, 0.36),
    "v1": (1.7361, 0.565),
    "allm2": (2.3011, 0.36),
    "v2": (2.6611, 0.42),
    "allm3": (3.0811, 0.845),
    "v3": (3.9261, 0.39),
    "allm4": (4.3161, 0.845),
    "v4": (5.1611, 0.505),
    "allm5": (5.6661, 1.26),
}


#: The ReRAM via1 elevation shift: ``0.565 - 0.27``, the one number every
#: sky130A-vs-sky130B difference below is expressed in.
_RERAM_VIA1_SHIFT_UM = 0.295


def test_curated_sky130b_matches_its_own_published_magic_height_stanza():
    """sky130B's curated conductors equal the figures open_pdks'
    ``sky130B.tech`` publishes -- not sky130A's."""
    assert _curated_conductors(pdk_stackup._SKY130B_STACKUP) == {
        _MAGIC_TO_LAYER[magic]: values
        for magic, values in _MAGIC_HEIGHT_STANZA_SKY130B.items()
    }


def test_curated_sky130b_conductor_stack_is_gap_free():
    conductors = pdk_stackup._SKY130B_STACKUP["conductors"]
    for (_n0, _k0, _l0, _g0, _m0, z0, thickness), nxt in zip(
        conductors, conductors[1:], strict=False
    ):
        assert z0 + thickness == pytest.approx(nxt[5], abs=1e-9)


def test_curated_sky130b_dielectrics_partition_the_stack():
    dielectrics = pdk_stackup._SKY130B_STACKUP["dielectrics"]
    assert dielectrics[0][2] == 0.0
    for current, nxt in zip(dielectrics, dielectrics[1:], strict=False):
        assert current[3] == pytest.approx(nxt[2], abs=1e-9)

    for _n, _k, _l, _g, _m, z0, thickness in pdk_stackup._SKY130B_STACKUP["conductors"]:
        containing = [
            name
            for name, _material, d0, d1, _eps, _note in dielectrics
            if d0 <= z0 and z0 + thickness <= d1 + 1e-9
        ]
        assert len(containing) == 1, (z0, containing)


def test_curated_sky130b_shifts_met2_through_met5_by_the_reram_via1_delta():
    """sky130A and sky130B agree below via1; via1 is thicker; everything
    from met2 up is lifted by exactly that thickening, with unchanged
    film thicknesses."""
    sky130a = _curated_conductors(pdk_stackup._SKY130_STACKUP)
    sky130b = _curated_conductors(pdk_stackup._SKY130B_STACKUP)

    assert list(sky130a) == list(sky130b)
    for name in ("li1", "mcon", "met1"):
        assert sky130b[name] == sky130a[name]

    assert sky130b["via"][0] == sky130a["via"][0] == 1.7361
    assert sky130b["via"][1] == 0.565
    assert sky130b["via"][1] - sky130a["via"][1] == pytest.approx(
        _RERAM_VIA1_SHIFT_UM, abs=1e-9
    )

    for name in ("met2", "via2", "met3", "via3", "met4", "via4", "met5"):
        assert sky130b[name][0] - sky130a[name][0] == pytest.approx(
            _RERAM_VIA1_SHIFT_UM, abs=1e-9
        ), name
        assert sky130b[name][1] == sky130a[name][1]


def test_curated_sky130b_passivation_boundary_is_shifted_with_met5():
    """The top dielectric boundary moves with met5: same 1.26 um met5
    level and same 0.6 um nitride overcoat, both 0.295 um higher."""
    sky130a = next(
        e for e in pdk_stackup._SKY130_STACKUP["dielectrics"] if e[0] == "passivation"
    )
    sky130b = next(
        e for e in pdk_stackup._SKY130B_STACKUP["dielectrics"] if e[0] == "passivation"
    )
    assert sky130b[2] == pytest.approx(5.6661)
    assert sky130b[3] == pytest.approx(7.5261)
    assert sky130b[2] - sky130a[2] == pytest.approx(_RERAM_VIA1_SHIFT_UM, abs=1e-9)
    assert sky130b[3] - sky130a[3] == pytest.approx(_RERAM_VIA1_SHIFT_UM, abs=1e-9)
    met5_top = 5.6661 + 1.26
    assert sky130b[3] - met5_top == pytest.approx(0.6, abs=1e-9)
    assert sky130b[4] is None  # ... and the nitride's ε_r is still unstated


@pytest.mark.parametrize(
    ("area_cap_af_per_um2", "z0_um"),
    [
        # `defaultareacap <types> <plane> <value>` lines from sky130B.tech's
        # first "Nominal capacitances" block (lines 5331-5469), paired with
        # sky130B's own `height` z0 of the same conductor.
        (36.99, 0.9361),  # defaultareacap allli locali 36.99
        (25.78, 1.3761),  # defaultareacap allm1 metal1 25.78
        (14.73, 2.3011),  # defaultareacap allm2 metal2 14.73
        (11.19, 3.0811),  # defaultareacap allm3 metal3 11.19
        (7.84, 4.3161),  # defaultareacap allm4 metal4 7.84
        (5.99, 5.6661),  # defaultareacap allm5 metal5 5.99
    ],
)
def test_curated_sky130b_permittivity_is_corroborated_by_the_install(
    area_cap_af_per_um2, z0_um
):
    """sky130B keeps the family's curated ε_r = 3.9, and its own area
    capacitance coefficients at its own elevations imply it to within 3%."""
    derived = area_cap_af_per_um2 * z0_um / pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
    assert derived == pytest.approx(3.9, rel=0.03)


@pytest.mark.parametrize(
    ("area_cap_af_per_um2", "z0_sky130b", "z0_sky130a"),
    [
        (14.73, 2.3011, 2.0061),
        (11.19, 3.0811, 2.7861),
        (7.84, 4.3161, 4.0211),
        (5.99, 5.6661, 5.3711),
    ],
)
def test_sky130b_area_caps_corroborate_the_shift_itself(
    area_cap_af_per_um2, z0_sky130b, z0_sky130a
):
    """The same coefficients are independent evidence for the shift: read
    against sky130A's elevations they imply an ε_r 6-14% below the family
    value, and only against sky130B's do they agree."""
    eps0 = pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
    assert area_cap_af_per_um2 * z0_sky130b / eps0 == pytest.approx(3.9, rel=0.03)
    assert abs(area_cap_af_per_um2 * z0_sky130a / eps0 / 3.9 - 1.0) > 0.03


def test_curated_sky130b_ild_permittivity_is_reported_as_3_9():
    for name in ("pmd", "ild2", "ild3", "ild4", "ild5", "ild6"):
        entry = next(
            e for e in pdk_stackup._SKY130B_STACKUP["dielectrics"] if e[0] == name
        )
        assert entry[4] == 3.9


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_matches_its_own_magic_height_stanza(variant):
    """Every gf180mcu variant's curated conductors equal the figures its
    own ``<variant>.tech`` publishes -- A stops at met3, B at met4."""
    facts = _GF180MCU_VARIANTS[variant]
    assert _curated_conductors(getattr(pdk_stackup, facts["table"])) == {
        _GF180MCU_MAGIC_TO_LAYER[magic]: values
        for magic, values in facts["stanza"].items()
    }


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_conductor_stack_is_gap_free(variant):
    conductors = getattr(pdk_stackup, _GF180MCU_VARIANTS[variant]["table"])[
        "conductors"
    ]
    for (_n0, _k0, _l0, _g0, _m0, z0, thickness), nxt in zip(
        conductors, conductors[1:], strict=False
    ):
        assert z0 + thickness == pytest.approx(nxt[5], abs=1e-9)


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_dielectrics_partition_the_stack(variant):
    table = getattr(pdk_stackup, _GF180MCU_VARIANTS[variant]["table"])
    dielectrics = table["dielectrics"]
    assert dielectrics[0][2] == 0.0
    for current, nxt in zip(dielectrics, dielectrics[1:], strict=False):
        assert current[3] == pytest.approx(nxt[2], abs=1e-9)

    for _n, _k, _l, _g, _m, z0, thickness in table["conductors"]:
        containing = [
            name
            for name, _material, d0, d1, _eps, _note in dielectrics
            if d0 <= z0 and z0 + thickness <= d1 + 1e-9
        ]
        assert len(containing) == 1, (z0, containing)


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_top_dielectric_ends_at_the_top_metal(variant):
    """The stack ends at the variant's own top metal: a routing layer
    (never a via) is last, and the last slab's upper boundary is that
    metal's top -- no unstated via or overcoat above it."""
    table = getattr(pdk_stackup, _GF180MCU_VARIANTS[variant]["table"])
    top = table["conductors"][-1]
    assert top[1] == "conductor"
    assert top[0] == f"met{_GF180MCU_VARIANTS[variant]['metals']}"
    assert table["dielectrics"][-1][3] == pytest.approx(top[5] + top[6])


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_gds_layers_follow_the_shared_calma_map(variant):
    table = getattr(pdk_stackup, _GF180MCU_VARIANTS[variant]["table"])
    assert {name: gds for name, _k, _l, gds, _m, _z, _t in table["conductors"]} == {
        name: _GF180MCU_GDS[name]
        for name in _expected_gf180mcu_names(_GF180MCU_VARIANTS[variant]["metals"])
    }


@pytest.mark.parametrize("variant", sorted(_GF180MCU_VARIANTS))
def test_curated_gf180mcu_variant_permittivity_is_corroborated_by_the_install(variant):
    """Each variant's own nominal `defaultareacap` rows, at the shared
    elevations, imply the curated ε_r = 4.0 to within 10%."""
    for area_cap_af_per_um2, z0_um in _GF180MCU_VARIANTS[variant]["areacap"]:
        derived = (
            area_cap_af_per_um2 * z0_um / pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
        )
        assert derived == pytest.approx(4.0, rel=0.1)


def test_curated_gf180mcu_c_and_d_share_geometry():
    """C and D differ only in the tech-LEF top-metal thickness, which is
    live-derived, never curated -- their curated tables are identical."""
    assert (
        pdk_stackup._GF180MCUC_STACKUP["conductors"]
        == pdk_stackup._GF180MCU_STACKUP["conductors"]
    )
    assert [e[:5] for e in pdk_stackup._GF180MCUC_STACKUP["dielectrics"]] == [
        e[:5] for e in pdk_stackup._GF180MCU_STACKUP["dielectrics"]
    ]


def test_curated_gf180mcu_variants_share_the_lower_metal_elevations():
    """Each variant's conductor list is a prefix of the five-metal list:
    the same met1/via1/met2 figures in A, B, C and D."""
    fullest = _curated_conductors(pdk_stackup._GF180MCU_STACKUP)
    for variant, facts in _GF180MCU_VARIANTS.items():
        names = _expected_gf180mcu_names(facts["metals"])
        assert list(_curated_conductors(getattr(pdk_stackup, facts["table"]))) == names
        for name in names:
            assert (
                _curated_conductors(getattr(pdk_stackup, facts["table"]))[name]
                == fullest[name]
            ), (variant, name)


@pytest.mark.parametrize(
    "table_name",
    [
        "_SKY130_STACKUP",
        "_SKY130B_STACKUP",
        "_GF180MCU_STACKUP",
        "_GF180MCUA_STACKUP",
        "_GF180MCUB_STACKUP",
        "_GF180MCUC_STACKUP",
    ],
)
def test_curated_variant_tables_share_their_family_substrate(table_name):
    """The substrate is family-level: every variant table carries exactly
    its family's substrate block, so `substrate()` is unchanged."""
    family = "sky130" if "SKY130" in table_name else "gf180mcu"
    family_table = pdk_stackup._STACKUPS[family]
    assert getattr(pdk_stackup, table_name)["substrate"] == family_table["substrate"]
    assert getattr(pdk_stackup, table_name)["family"] == family


def test_curated_variant_tables_cite_their_own_source_files():
    """Each variant-specific table names its own variant's magic tech file
    in its references, so `curated_source` never points at another
    variant's file."""
    for table_name, variant in (
        ("_SKY130B_STACKUP", "sky130B"),
        ("_GF180MCUA_STACKUP", "gf180mcuA"),
        ("_GF180MCUB_STACKUP", "gf180mcuB"),
        ("_GF180MCUC_STACKUP", "gf180mcuC"),
    ):
        references = " ".join(getattr(pdk_stackup, table_name)["references"])
        assert f"/{variant}/libs.tech/magic/{variant}.tech" in references, table_name
        assert "f6eeac7" in references  # ... and the pinned revision
