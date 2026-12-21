"""Tests for `klt pdk stackup` (`klayout_tools.pdk_stackup`, issue #1609;
gf180mcu curation, issue #1616; per-variant tables, issue #10063).

Two independently-checkable halves, matching the command's own curated-vs-
derived split, for each curated family:

1. **The curated table** (``_SKY130_STACKUP``/``_GF180MCU_STACKUP`` and the
   variant tables beside them) is
   checked against the known-good figures published in the files its own
   provenance block cites — open_pdks' ``<variant>.tech`` ``height`` stanza,
   sky130's ``sky130.xs`` process section, gf180mcu's ``<variant>-GDS.tech``
   ``calma`` statements — including the internal-consistency properties
   those figures imply (a gap-free conductor stack, a dielectric partition
   that covers it) and an arithmetic re-derivation of the curated ε_r claim
   from the same file's ``defaultareacap`` coefficients. These tests read no
   install at all.
2. **The live tech-LEF derivation** is checked against fabricated installs
   under ``tmp_path`` whose tech LEF content mirrors a real sky130A's
   (``met1`` ``THICKNESS 0.35``/``RESISTANCE RPERSQ 0.105|0.125|0.145`` at
   min/nom/max, ``via`` ``RESISTANCE 4.50`` per cut) or a real gf180mcuD's
   (mixed-case ``Metal1``/``Via1`` layer names, ``THICKNESS 0.54``/
   ``RESISTANCE RPERSQ 0.090``, ``Via1`` ``RESISTANCE 4.5`` per cut) — CI
   never downloads a real PDK.
"""

import json
import math
from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk, pdk_stackup
from klayout_tools.cli import main
from klayout_tools.lef_header import parse_lef_header

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# Fixtures: fabricated installs (same hermetic pattern as tests/test_pdk.py)
# --------------------------------------------------------------------------- #


_make_install = partial(make_install, assets=("libs_ref",))


def _write_tech_lef(variant_dir, cell_library, corner, layers_text):
    techlef_dir = variant_dir / "libs.ref" / cell_library / "techlef"
    techlef_dir.mkdir(parents=True, exist_ok=True)
    (techlef_dir / f"{cell_library}__{corner}.tlef").write_text(
        layers_text, encoding="utf-8"
    )


#: Per-corner ``met1`` sheet resistance, verbatim from a real ``volare``
#: sky130A's ``sky130_fd_sc_hd__{min,nom,max}.tlef``. The point of carrying
#: all three: sheet resistance is corner-dependent in a real install, so
#: `--corner` is load-bearing, not decorative.
_MET1_RPERSQ = {"min": 0.105, "nom": 0.125, "max": 0.145}


def _sky130_layers(corner):
    """A sky130-shaped tech LEF body: one ROUTING layer stating THICKNESS +
    RESISTANCE RPERSQ, one CUT layer stating a per-cut RESISTANCE, and one
    MASTERSLICE layer stating neither."""
    return f"""\
LAYER nwell
  TYPE MASTERSLICE ;
END nwell

LAYER li1
  TYPE ROUTING ;
  THICKNESS 0.1 ;
  RESISTANCE RPERSQ 12.8 ;
END li1

LAYER met1
  TYPE ROUTING ;
  THICKNESS 0.35 ;
  RESISTANCE RPERSQ {_MET1_RPERSQ[corner]} ;
END met1

LAYER via
  TYPE CUT ;
  WIDTH 0.15 ;
  RESISTANCE 4.50 ;
END via
"""


def _sky130_install(root, corners=("min", "nom", "max"), library="sky130_fd_sc_hd"):
    variant_dir = _make_install(root, "sky130A")
    for corner in corners:
        _write_tech_lef(variant_dir, library, corner, _sky130_layers(corner))
    return variant_dir


def _conductor(report, name):
    return next(entry for entry in report["conductors"] if entry["name"] == name)


def _dielectric(report, name):
    return next(entry for entry in report["dielectrics"] if entry["name"] == name)


def test_emitted_dielectrics_carry_permittivity_and_null_loss_tangent(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root))

    ild3 = _dielectric(report, "ild3")
    assert ild3["permittivity"] == 3.9
    assert ild3["loss_tangent"] is None
    # ... and the slab that met1 sits inside is exactly this one.
    met1 = _conductor(report, "met1")
    assert ild3["z0_um"] <= met1["z0_um"] and met1["z1_um"] <= ild3["z1_um"]


def test_emitted_substrate_carries_resistivity_and_effective_thickness(tmp_path):
    """Issue #2560: the substrate entry gains a resistivity/conductivity
    field and an effective-thickness field (`z0_um`), following the same
    sign convention every conductor entry uses -- `z1_um` is the elevation
    origin (0.0), so `z0_um` is a negative depth below it."""
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root))

    substrate = report["substrate"]
    assert substrate["z1_um"] == 0.0
    assert substrate["z0_um"] < 0.0
    assert math.isfinite(substrate["z0_um"])
    assert substrate["resistivity_ohm_cm"] > 0.0
    assert math.isfinite(substrate["resistivity_ohm_cm"])
    # Neither existing field's value moved (issue #2560's "additive only"
    # acceptance criterion).
    assert substrate["name"] == "substrate"
    assert substrate["material"] == "silicon"
    assert substrate["permittivity"] == 11.9
    assert substrate["loss_tangent"] is None
    assert substrate["source"]


@pytest.mark.parametrize(
    "table_name",
    ["_SKY130_STACKUP", "_GF180MCU_STACKUP"],
)
def test_curated_substrate_resistivity_and_thickness_are_finite_and_positive(
    table_name,
):
    """Both curated families carry the same new-field invariants: a positive,
    finite resistivity and a negative, finite effective depth -- and each is
    named explicitly in the shared `source` citation (issue #2560)."""
    substrate = getattr(pdk_stackup, table_name)["substrate"]

    assert math.isfinite(substrate["resistivity_ohm_cm"])
    assert substrate["resistivity_ohm_cm"] > 0.0
    assert math.isfinite(substrate["z0_um"])
    assert substrate["z0_um"] < 0.0
    assert substrate["z1_um"] == 0.0
    assert "resistivity_ohm_cm" in substrate["source"]
    assert "z0_um" in substrate["source"]


@pytest.mark.parametrize(
    "table_name",
    ["_SKY130_STACKUP", "_GF180MCU_STACKUP"],
)
def test_curated_substrate_other_fields_are_unchanged(table_name):
    """Additive-only regression check (issue #2560's own acceptance
    criterion): the pre-existing fields' values did not move when the new
    ones were added."""
    substrate = getattr(pdk_stackup, table_name)["substrate"]

    assert substrate["name"] == "substrate"
    assert substrate["material"] == "silicon"
    assert substrate["permittivity"] == 11.9
    assert substrate["loss_tangent"] is None


# --------------------------------------------------------------------------- #
# 1. The curated table, checked against its own cited published sources.
# --------------------------------------------------------------------------- #

#: The open_pdks ``sky130A.tech`` ``height <types> <z0_um> <thickness_um>``
#: stanza, transcribed independently of the module under test (this is the
#: known-good published figure set the curated table is asserted against, not
#: a copy of the table itself): magic type name -> (z0_um, thickness_um).
_MAGIC_HEIGHT_STANZA = {
    "allli": (0.9361, 0.10),
    "mcon": (1.0361, 0.34),
    "allm1": (1.3761, 0.36),
    "v1": (1.7361, 0.27),
    "allm2": (2.0061, 0.36),
    "v2": (2.3661, 0.42),
    "allm3": (2.7861, 0.845),
    "v3": (3.6311, 0.39),
    "allm4": (4.0211, 0.845),
    "v4": (4.8661, 0.505),
    "allm5": (5.3711, 1.26),
}

#: magic type name -> the LEF/GDS layer name this repo reports it under.
_MAGIC_TO_LAYER = {
    "allli": "li1",
    "mcon": "mcon",
    "allm1": "met1",
    "v1": "via",
    "allm2": "met2",
    "v2": "via2",
    "allm3": "met3",
    "v3": "via3",
    "allm4": "met4",
    "v4": "via4",
    "allm5": "met5",
}


def test_curated_sky130_matches_published_magic_height_stanza():
    """Every curated conductor's elevation and thickness equals the figure
    open_pdks' own ``sky130A.tech`` publishes for it."""
    curated = {
        name: (z0, thickness)
        for name, _kind, _lef, _gds, _material, z0, thickness in (
            pdk_stackup._SKY130_STACKUP["conductors"]
        )
    }
    expected = {
        _MAGIC_TO_LAYER[magic]: values for magic, values in _MAGIC_HEIGHT_STANZA.items()
    }
    assert curated == expected


def test_curated_sky130_conductor_stack_is_gap_free():
    """The published ``height`` stanza is contiguous (``z0[n+1] == z0[n] +
    t[n]``), and the curated table preserves that -- this is exactly why
    ``--thickness curated`` is the default (see ``THICKNESS_SOURCES``)."""
    conductors = pdk_stackup._SKY130_STACKUP["conductors"]
    for (_n0, _k0, _l0, _g0, _m0, z0, thickness), nxt in zip(
        conductors, conductors[1:], strict=False
    ):
        assert z0 + thickness == pytest.approx(nxt[5], abs=1e-9)


def test_curated_sky130_dielectrics_partition_the_stack():
    """Dielectrics form a contiguous partition starting at the substrate
    surface, and every conductor sits inside exactly one slab -- the property
    a field solver relies on to know what fills the space between wires."""
    dielectrics = pdk_stackup._SKY130_STACKUP["dielectrics"]
    assert dielectrics[0][2] == 0.0
    for current, nxt in zip(dielectrics, dielectrics[1:], strict=False):
        assert current[3] == pytest.approx(nxt[2], abs=1e-9)

    for _n, _k, _l, _g, _m, z0, thickness in pdk_stackup._SKY130_STACKUP["conductors"]:
        containing = [
            name
            for name, _material, d0, d1, _eps, _note in dielectrics
            if d0 <= z0 and z0 + thickness <= d1 + 1e-9
        ]
        assert len(containing) == 1, (z0, containing)


@pytest.mark.parametrize(
    ("area_cap_af_per_um2", "z0_um"),
    [
        # `defaultareacap <types> <plane> <value>` lines from the same
        # open_pdks sky130A.tech the elevations come from, paired with the
        # `height` z0 of the same conductor. Parallel-plate to substrate:
        # C_area = eps0 * eps_r / z0.
        (36.99, 0.9361),  # defaultareacap allli locali 36.99
        (25.78, 1.3761),  # defaultareacap allm1 metal1 25.78
        (17.50, 2.0061),  # defaultareacap allm2 metal2 17.5
    ],
)
def test_curated_sky130_permittivity_is_corroborated_by_the_install(
    area_cap_af_per_um2, z0_um
):
    """The curated ε_r = 3.9 is not a bare assertion: it is what the same
    install's own area-capacitance coefficients imply, to within 3%."""
    derived = area_cap_af_per_um2 * z0_um / pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
    assert derived == pytest.approx(3.9, rel=0.03)


def test_curated_sky130_ild_permittivity_is_reported_as_3_9():
    for name in ("pmd", "ild2", "ild3", "ild4", "ild5", "ild6"):
        entry = next(
            e for e in pdk_stackup._SKY130_STACKUP["dielectrics"] if e[0] == name
        )
        assert entry[4] == 3.9


def test_curated_entries_without_a_published_value_are_null_not_guessed():
    """No open sky130 source states the passivation nitride's permittivity or
    any dielectric's loss tangent, so they are emitted as null."""
    passivation = next(
        e for e in pdk_stackup._SKY130_STACKUP["dielectrics"] if e[0] == "passivation"
    )
    assert passivation[4] is None
    assert passivation[5]  # ... but the reason is documented as a note


def test_supported_families_lists_sky130_and_gf180mcu():
    assert pdk_stackup.supported_families() == ["gf180mcu", "sky130"]


# --------------------------------------------------------------------------- #
# 1b. The curated gf180mcu table, checked against its own cited sources
# (issue #1616).
# --------------------------------------------------------------------------- #

#: The open_pdks ``gf180mcuD.tech`` ``height <types> <z0_um> <thickness_um>``
#: stanza, transcribed independently of the module under test: magic type
#: name -> (z0_um, thickness_um).
_GF180MCU_HEIGHT_STANZA = {
    "allm1": (1.23, 0.55),
    "via": (1.78, 0.60),
    "allm2": (2.38, 0.55),
    "via2": (2.93, 0.60),
    "allm3": (3.53, 0.55),
    "via3": (4.08, 0.60),
    "allm4": (4.68, 0.55),
    "via4": (5.23, 0.60),
    "allm5": (5.83, 1.0025),
}

#: magic type name -> the LEF/GDS layer name this repo reports it under.
_GF180MCU_MAGIC_TO_LAYER = {
    "allm1": "met1",
    "via": "via1",
    "allm2": "met2",
    "via2": "via2",
    "allm3": "met3",
    "via3": "via3",
    "allm4": "met4",
    "via4": "via4",
    "allm5": "met5",
}

#: `(defaultareacap aF/um^2, height z0_um)` per metal from the same
#: gf180mcuD.tech (the first, unconditioned `variants ()` "Nominal
#: capacitances" block) -- the same rows, at the same elevations, in every
#: gf180mcuA/B/C/D build for the metals each variant has.
_GF180MCU_NOMINAL_AREACAP = [
    (29.304, 1.23),  # defaultareacap allm1 metal1 29.304
    (15.016, 2.38),  # defaultareacap allm2 metal2 15.016
    (10.094, 3.53),  # defaultareacap allm3 metal3 10.094
    (7.602, 4.68),  # defaultareacap allm4 metal4 7.602
    (5.798, 5.83),  # defaultareacap allm5 metal5 5.798
]


def test_curated_gf180mcu_matches_published_magic_height_stanza():
    """Every curated conductor's elevation and thickness equals the figure
    open_pdks' own ``gf180mcuD.tech`` publishes for it."""
    curated = {
        name: (z0, thickness)
        for name, _kind, _lef, _gds, _material, z0, thickness in (
            pdk_stackup._GF180MCU_STACKUP["conductors"]
        )
    }
    expected = {
        _GF180MCU_MAGIC_TO_LAYER[magic]: values
        for magic, values in _GF180MCU_HEIGHT_STANZA.items()
    }
    assert curated == expected


def test_curated_gf180mcu_conductor_stack_is_gap_free():
    conductors = pdk_stackup._GF180MCU_STACKUP["conductors"]
    for (_n0, _k0, _l0, _g0, _m0, z0, thickness), nxt in zip(
        conductors, conductors[1:], strict=False
    ):
        assert z0 + thickness == pytest.approx(nxt[5], abs=1e-9)


def test_curated_gf180mcu_dielectrics_partition_the_stack():
    dielectrics = pdk_stackup._GF180MCU_STACKUP["dielectrics"]
    assert dielectrics[0][2] == 0.0
    for current, nxt in zip(dielectrics, dielectrics[1:], strict=False):
        assert current[3] == pytest.approx(nxt[2], abs=1e-9)

    for _n, _k, _l, _g, _m, z0, thickness in pdk_stackup._GF180MCU_STACKUP[
        "conductors"
    ]:
        containing = [
            name
            for name, _material, d0, d1, _eps, _note in dielectrics
            if d0 <= z0 and z0 + thickness <= d1 + 1e-9
        ]
        assert len(containing) == 1, (z0, containing)


def test_curated_gf180mcu_has_no_local_interconnect_layer():
    """gf180mcu's first conductor is met1 itself -- no li1/mcon equivalent,
    unlike sky130 (see the curated table's provenance note)."""
    names = [entry[0] for entry in pdk_stackup._GF180MCU_STACKUP["conductors"]]
    assert names[0] == "met1"
    assert "li1" not in names
    assert "mcon" not in names


@pytest.mark.parametrize(
    ("area_cap_af_per_um2", "z0_um"),
    _GF180MCU_NOMINAL_AREACAP,
)
def test_curated_gf180mcu_permittivity_is_corroborated_by_the_install(
    area_cap_af_per_um2, z0_um
):
    """The curated ε_r = 4.0 is not a bare assertion: it is what the same
    install's own area-capacitance coefficients imply, to within 10%."""
    derived = area_cap_af_per_um2 * z0_um / pdk_stackup.VACUUM_PERMITTIVITY_AF_PER_UM
    assert derived == pytest.approx(4.0, rel=0.1)


def test_curated_gf180mcu_ild_permittivity_is_reported_as_4_0():
    for name in ("pmd", "ild2", "ild3", "ild4", "ild5", "ild6"):
        entry = next(
            e for e in pdk_stackup._GF180MCU_STACKUP["dielectrics"] if e[0] == name
        )
        assert entry[4] == 4.0


def test_curated_gf180mcu_top_dielectric_stops_at_met5_top_not_a_guessed_overcoat():
    """No open gf180mcu source states a passivation/overglass thickness above
    met5, so the top slab's upper boundary is met5's own top -- never an
    invented elevation."""
    met5 = next(
        e for e in pdk_stackup._GF180MCU_STACKUP["conductors"] if e[0] == "met5"
    )
    met5_top = met5[5] + met5[6]
    ild6 = next(
        e for e in pdk_stackup._GF180MCU_STACKUP["dielectrics"] if e[0] == "ild6"
    )
    assert ild6[3] == pytest.approx(met5_top)


def test_gf180mcu_stackup_json_reports_the_curated_stack(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "gf180mcuD")

    report = pdk_stackup.stackup(root=str(root))

    assert report["family"] == "gf180mcu"
    assert report["pdk"] == "gf180mcuD"
    assert len(report["conductors"]) == 9
    met1 = _conductor(report, "met1")
    assert met1["gds_layer"] == "34/0"
    assert met1["z0_um"] == 1.23
    ild6 = _dielectric(report, "ild6")
    assert ild6["permittivity"] == 4.0
    assert ild6["z1_um"] == pytest.approx(6.8325)


# --------------------------------------------------------------------------- #
# 1c. Variant-level curated tables (issue #10063): sky130B's ReRAM via1
# and the gf180mcuA/B/C/D BEOL metal-count split. A family prefix is not
# one stack -- each of these variants has its own magic `height` stanza,
# and each is asserted against an independent transcription of its own.
# --------------------------------------------------------------------------- #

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

#: Per-variant gf180mcu facts, each transcribed independently of the module
#: under test from the variant's own files at open_pdks ``f6eeac7``:
#: ``libs.tech/magic/<variant>.tech`` (its ``height`` stanza and first
#: nominal ``defaultareacap`` rows) and
#: ``libs.ref/gf180mcu_fd_sc_mcu7t5v0/techlef/gf180mcu_fd_sc_mcu7t5v0__nom.tlef``
#: (the top metal's ``THICKNESS``). The four variants share the lower-metal
#: elevations and differ in how many metals exist and how thick the tech
#: LEF declares the top one.
_GF180MCU_VARIANTS = {
    "gf180mcuA": {
        "table": "_GF180MCUA_STACKUP",
        "metals": 3,
        "stanza": {
            "allm1": (1.23, 0.55),
            "via": (1.78, 0.60),
            "allm2": (2.38, 0.55),
            "via2": (2.93, 0.60),
            "allm3": (3.53, 0.55),
        },
        "top_lef": 3.035,  # tlef line 201 -- a thick top metal
        "top_rpersq": 0.040,
        "areacap": [(29.304, 1.23), (15.016, 2.38), (10.094, 3.53)],
        "dielectrics": {"pmd", "ild2", "ild3", "ild4"},
    },
    "gf180mcuB": {
        "table": "_GF180MCUB_STACKUP",
        "metals": 4,
        "stanza": {
            "allm1": (1.23, 0.55),
            "via": (1.78, 0.60),
            "allm2": (2.38, 0.55),
            "via2": (2.93, 0.60),
            "allm3": (3.53, 0.55),
            "via3": (4.08, 0.60),
            "allm4": (4.68, 0.55),
        },
        "top_lef": 1.19,  # tlef line 254
        "top_rpersq": 0.060,
        "areacap": [(29.304, 1.23), (15.016, 2.38), (10.094, 3.53), (7.602, 4.68)],
        "dielectrics": {"pmd", "ild2", "ild3", "ild4", "ild5"},
    },
    "gf180mcuC": {
        "table": "_GF180MCUC_STACKUP",
        "metals": 5,
        "stanza": _GF180MCU_HEIGHT_STANZA,  # C's height block equals D's
        "top_lef": 0.99,  # tlef line 307
        "top_rpersq": 0.060,
        "areacap": _GF180MCU_NOMINAL_AREACAP,
        "dielectrics": {"pmd", "ild2", "ild3", "ild4", "ild5", "ild6"},
    },
    "gf180mcuD": {
        "table": "_GF180MCU_STACKUP",
        "metals": 5,
        "stanza": _GF180MCU_HEIGHT_STANZA,
        "top_lef": 1.19,  # tlef line 306
        "top_rpersq": 0.060,
        "areacap": _GF180MCU_NOMINAL_AREACAP,
        "dielectrics": {"pmd", "ild2", "ild3", "ild4", "ild5", "ild6"},
    },
}

#: GDS layer per gf180mcu level, from the ``calma`` statements every
#: variant's ``<variant>-GDS.tech`` shares (lines 379-411): the map lists
#: all five metals even on A/B, which is exactly why the metal inventory
#: must come from the ``height`` stanza, not the GDS map.
_GF180MCU_GDS = {
    "met1": "34/0",
    "via1": "35/0",
    "met2": "36/0",
    "via2": "38/0",
    "met3": "42/0",
    "via3": "40/0",
    "met4": "46/0",
    "via4": "41/0",
    "met5": "81/0",
}


def _curated_conductors(table):
    """``name -> (z0_um, thickness_um)`` for a curated table."""
    return {
        name: (z0, thickness)
        for name, _kind, _lef, _gds, _material, z0, thickness in table["conductors"]
    }


def _expected_gf180mcu_names(metals):
    names = []
    for index in range(1, metals + 1):
        if index > 1:
            names.append(f"via{index - 1}")
        names.append(f"met{index}")
    return names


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


# --------------------------------------------------------------------------- #
# 2. Live tech-LEF derivation, independent of the curated table.
# --------------------------------------------------------------------------- #


def test_tech_lef_sheet_resistance_and_thickness_are_derived_live(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root))

    met1 = _conductor(report, "met1")
    assert met1["sheet_resistance_ohm_per_sq"] == 0.125  # the `nom` tech LEF
    assert met1["lef_thickness_um"] == 0.35  # the tech LEF's own THICKNESS
    assert met1["curated_thickness_um"] == 0.36  # ... vs. the curated stack
    assert met1["agrees"]["sheet_resistance_ohm_per_sq"] is True


def test_via_layers_report_per_cut_resistance_not_sheet_resistance(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root))

    via = _conductor(report, "via")
    assert via["kind"] == "via"
    assert via["via_resistance_ohm"] == 4.50
    assert via["sheet_resistance_ohm_per_sq"] is None
    assert via["conductivity_S_per_m"] is None


def test_conductivity_reproduces_the_pdk_sheet_resistance(tmp_path):
    """sigma is paired with the *emitted* thickness, so a solver meshing the
    emitted geometry recovers the PDK's own RESISTANCE RPERSQ exactly."""
    root = tmp_path / "install"
    _sky130_install(root)

    met1 = _conductor(pdk_stackup.stackup(root=str(root)), "met1")

    recovered = 1.0 / (met1["conductivity_S_per_m"] * met1["thickness_um"] * 1e-6)
    assert recovered == pytest.approx(met1["sheet_resistance_ohm_per_sq"])


@pytest.mark.parametrize("corner", ["min", "nom", "max"])
def test_corner_selects_which_tech_lef_resistance_is_reported(tmp_path, corner):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root), corner=corner)

    assert report["corner"] == corner
    assert report["available_corners"] == ["max", "min", "nom"]
    assert (
        _conductor(report, "met1")["sheet_resistance_ohm_per_sq"]
        == (_MET1_RPERSQ[corner])
    )
    assert [source["corner"] for source in report["sources"]] == [corner]


def test_unknown_corner_warns_and_falls_back_to_curated(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root, corners=("nom",))

    report = pdk_stackup.stackup(root=str(root), corner="typical")

    met1 = _conductor(report, "met1")
    assert met1["sheet_resistance_ohm_per_sq"] is None
    assert met1["thickness_source"] == "curated"
    assert met1["thickness_um"] == 0.36
    assert any("corner 'typical'" in warning for warning in report["warnings"])


def test_install_with_no_tech_lef_still_emits_the_curated_stack(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "sky130A")

    report = pdk_stackup.stackup(root=str(root))

    assert report["sources"] == []
    assert len(report["conductors"]) == 11
    assert _conductor(report, "met1")["z0_um"] == 1.3761
    assert _conductor(report, "met1")["sheet_resistance_ohm_per_sq"] is None
    assert any("no tech LEF found" in warning for warning in report["warnings"])


def test_disagreeing_tech_lefs_report_agrees_false_and_the_resistive_pick(tmp_path):
    root = tmp_path / "install"
    variant_dir = _sky130_install(root, corners=("nom",))
    # A second library, same corner, disagreeing on met1's sheet resistance.
    _write_tech_lef(
        variant_dir,
        "sky130_fd_sc_hvl",
        "nom",
        _sky130_layers("nom").replace(
            "RESISTANCE RPERSQ 0.125", "RESISTANCE RPERSQ 0.2"
        ),
    )

    report = pdk_stackup.stackup(root=str(root))

    met1 = _conductor(report, "met1")
    assert met1["agrees"]["sheet_resistance_ohm_per_sq"] is False
    assert met1["sheet_resistance_ohm_per_sq"] == 0.2  # the more resistive pick
    assert any("disagree on RESISTANCE RPERSQ" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# 2b. Live tech-LEF derivation for gf180mcu -- exercises the mixed-case
# ``Metal1``/``Via1`` layer names a real gf180mcu tech LEF uses (issue
# #1616), which sky130's lowercase ``met1``/``via`` fixtures never do.
# --------------------------------------------------------------------------- #


def _gf180mcu_layers():
    """A gf180mcu-shaped tech LEF body, verbatim field values from a real
    ``volare``-fetched ``gf180mcu_fd_sc_mcu9t5v0__nom.tlef``: mixed-case
    ``Metal1``/``Via1`` layer names (unlike sky130's lowercase ``met1``),
    one ROUTING layer stating THICKNESS + RESISTANCE RPERSQ, one CUT layer
    stating a per-cut RESISTANCE."""
    return """\
LAYER Metal1
  TYPE ROUTING ;
  THICKNESS 0.54 ;
  RESISTANCE RPERSQ 0.090 ;
END Metal1

LAYER Via1
  TYPE CUT ;
  RESISTANCE 4.5 ;
END Via1
"""


def _gf180mcu_install(root, cell_library="gf180mcu_fd_sc_mcu9t5v0"):
    variant_dir = _make_install(root, "gf180mcuD")
    _write_tech_lef(variant_dir, cell_library, "nom", _gf180mcu_layers())
    return variant_dir


def test_gf180mcu_tech_lef_layer_names_are_matched_case_sensitively(tmp_path):
    """gf180mcu's tech LEF names its layers ``Metal1``/``Via1`` (mixed case);
    the curated table's ``lef_layer`` must match that exactly for the live
    derivation to find them at all."""
    root = tmp_path / "install"
    _gf180mcu_install(root)

    report = pdk_stackup.stackup(root=str(root))

    met1 = _conductor(report, "met1")
    assert met1["sheet_resistance_ohm_per_sq"] == 0.090
    assert met1["lef_thickness_um"] == 0.54
    assert met1["curated_thickness_um"] == 0.55  # curated vs. tech-LEF differ

    via1 = _conductor(report, "via1")
    assert via1["kind"] == "via"
    assert via1["via_resistance_ohm"] == 4.5
    assert via1["sheet_resistance_ohm_per_sq"] is None


def test_gf180mcu_install_with_no_tech_lef_still_emits_the_curated_stack(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "gf180mcuD")

    report = pdk_stackup.stackup(root=str(root))

    assert report["sources"] == []
    assert len(report["conductors"]) == 9
    assert _conductor(report, "met1")["z0_um"] == 1.23
    assert any("no tech LEF found" in warning for warning in report["warnings"])


# --------------------------------------------------------------------------- #
# thickness source selection
# --------------------------------------------------------------------------- #


def test_thickness_defaults_to_the_gap_free_curated_value(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root))

    assert report["thickness_source"] == "curated"
    met1 = _conductor(report, "met1")
    assert met1["thickness_source"] == "curated"
    assert met1["thickness_um"] == 0.36
    # ... and the stack stays flush: met1's top is exactly via's bottom.
    assert met1["z1_um"] == pytest.approx(_conductor(report, "via")["z0_um"])
    assert any(
        "differs from the curated stack thickness" in w for w in report["warnings"]
    )


def test_thickness_tech_lef_uses_the_installs_own_declared_value(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    report = pdk_stackup.stackup(root=str(root), thickness="tech-lef")

    met1 = _conductor(report, "met1")
    assert met1["thickness_source"] == "tech-lef"
    assert met1["thickness_um"] == 0.35
    assert met1["z1_um"] == pytest.approx(1.3761 + 0.35)
    assert any("not flush with the next curated z0_um" in w for w in report["warnings"])


def test_thickness_tech_lef_falls_back_per_layer_when_undeclared(tmp_path):
    """A cut layer states no THICKNESS at all, so `--thickness tech-lef` must
    keep that layer's curated value rather than emit a null-thickness slab."""
    root = tmp_path / "install"
    _sky130_install(root)

    via = _conductor(pdk_stackup.stackup(root=str(root), thickness="tech-lef"), "via")

    assert via["lef_thickness_um"] is None
    assert via["thickness_source"] == "curated"
    assert via["thickness_um"] == 0.27


def test_unknown_thickness_source_raises(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    with pytest.raises(ValueError, match="unknown thickness source"):
        pdk_stackup.stackup(root=str(root), thickness="magic")


# --------------------------------------------------------------------------- #
# Error paths
# --------------------------------------------------------------------------- #


def test_uncurated_variant_raises_rather_than_emitting_a_partial_stack(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "ihp-sg13g2")

    with pytest.raises(pdk_stackup.PdkStackupError) as excinfo:
        pdk_stackup.stackup(root=str(root))

    message = str(excinfo.value)
    assert "ihp-sg13g2" in message
    assert "gf180mcu" in message  # names what *is* curated
    assert "sky130" in message  # names what *is* curated


def test_no_install_raises_pdk_not_found(tmp_path):
    with pytest.raises(pdk.PdkNotFoundError):
        pdk_stackup.stackup(root=str(tmp_path / "does-not-exist"))


def test_future_same_family_variant_is_covered_by_prefix_match(tmp_path):
    root = tmp_path / "install"
    _make_install(root, "sky130C")

    assert pdk_stackup.stackup(root=str(root))["family"] == "sky130"


# --------------------------------------------------------------------------- #
# 3. Variant resolution (issue #10063): the curated geometry and the live
# tech-LEF overlay come from the *same* resolved variant, a bare selector
# needs an install with that exact name, and the omitted-selector path
# ($PDK, then first sorted variant) is unchanged.
# --------------------------------------------------------------------------- #


def _sky130_ab_install(root):
    """sky130A and sky130B side by side. sky130B's tech LEFs mirror a real
    install's: the `nom` corner's `via` still states 4.50 ohm per cut, and
    a separate `rram__nom` corner (`sky130_fd_sc_hd__rram__nom.tlef`) states
    the ReRAM module's 9.00."""
    variant_dirs = {}
    for variant in ("sky130A", "sky130B"):
        variant_dir = _make_install(root, variant)
        for corner in ("min", "nom", "max"):
            _write_tech_lef(
                variant_dir, "sky130_fd_sc_hd", corner, _sky130_layers(corner)
            )
        variant_dirs[variant] = variant_dir
    _write_tech_lef(
        variant_dirs["sky130B"],
        "sky130_fd_sc_hd",
        "rram__nom",
        _sky130_layers("nom").replace("RESISTANCE 4.50", "RESISTANCE 9.00"),
    )
    return variant_dirs


def _gf180mcu_variant_layers(variant):
    """A gf180mcu-shaped tech LEF body carrying the variant's own metal
    inventory, with field values verbatim from the real
    ``gf180mcu_fd_sc_mcu7t5v0__nom.tlef`` of each variant: ``Metal1`` ..
    ``Metal(N-1)`` at ``THICKNESS 0.54`` / ``RPERSQ 0.090``, ``Via1`` ..
    ``Via(N-1)`` at ``RESISTANCE 4.5``, and the top metal at the variant's
    own top-metal THICKNESS."""
    facts = _GF180MCU_VARIANTS[variant]
    blocks = []
    for index in range(1, facts["metals"] + 1):
        if index > 1:
            blocks.append(
                f"LAYER Via{index - 1}\n  TYPE CUT ;\n  RESISTANCE 4.5 ;\n"
                f"END Via{index - 1}"
            )
        if index == facts["metals"]:
            thickness, rpersq = facts["top_lef"], facts["top_rpersq"]
        else:
            thickness, rpersq = 0.54, 0.090
        blocks.append(
            f"LAYER Metal{index}\n  TYPE ROUTING ;\n  THICKNESS {thickness} ;\n"
            f"  RESISTANCE RPERSQ {rpersq} ;\nEND Metal{index}"
        )
    return "\n\n".join(blocks) + "\n"


def _gf180mcu_variant_install(root, variant):
    variant_dir = _make_install(root, variant)
    _write_tech_lef(
        variant_dir,
        "gf180mcu_fd_sc_mcu7t5v0",
        "nom",
        _gf180mcu_variant_layers(variant),
    )
    return variant_dir


def _assert_curated_stack_is_contiguous(report):
    """The three invariants a field solver relies on, on an *emitted*
    report in the default curated mode: conductor adjacency
    (``z0[n+1] == z1[n]``), dielectric adjacency (a contiguous partition
    from ``z = 0``), and conductor containment (each conductor lies inside
    exactly one slab)."""
    conductors = report["conductors"]
    for current, nxt in zip(conductors, conductors[1:], strict=False):
        assert current["z1_um"] == pytest.approx(nxt["z0_um"], abs=1e-9), current[
            "name"
        ]
    dielectrics = report["dielectrics"]
    assert dielectrics[0]["z0_um"] == 0.0
    for current, nxt in zip(dielectrics, dielectrics[1:], strict=False):
        assert current["z1_um"] == pytest.approx(nxt["z0_um"], abs=1e-9), current[
            "name"
        ]
    for conductor in conductors:
        containing = [
            slab["name"]
            for slab in dielectrics
            if slab["z0_um"] <= conductor["z0_um"]
            and conductor["z1_um"] <= slab["z1_um"] + 1e-9
        ]
        assert len(containing) == 1, (conductor["name"], containing)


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


#: LEF/GDS layer name -> the magic type name, the inverse of
#: ``_GF180MCU_MAGIC_TO_LAYER``.
_GF180MCU_LAYER_TO_MAGIC = {
    layer: magic for magic, layer in _GF180MCU_MAGIC_TO_LAYER.items()
}


def _top_curated_thickness(variant, top_name):
    facts = _GF180MCU_VARIANTS[variant]
    return facts["stanza"][_GF180MCU_LAYER_TO_MAGIC[top_name]][1]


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


def test_family_surface_is_unchanged_by_the_variant_split():
    assert pdk_stackup.supported_families() == ["gf180mcu", "sky130"]
    with pytest.raises(
        pdk_stackup.PdkStackupError, match="Curated families: gf180mcu, sky130"
    ):
        pdk_stackup._resolve_family("ihp-sg13g2")


# --------------------------------------------------------------------------- #
# CLI surface / JSON envelope (docs/json-contract.md)
# --------------------------------------------------------------------------- #


def test_cli_json_payload_on_stdout(tmp_path, capsys):
    root = tmp_path / "install"
    _sky130_install(root)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["pdk"] == "sky130A"
    assert payload["family"] == "sky130"
    assert payload["corner"] == "nom"
    assert payload["curated_source"]["references"]
    met1 = next(c for c in payload["conductors"] if c["name"] == "met1")
    assert met1["gds_layer"] == "68/20"
    assert met1["z0_um"] == 1.3761
    assert met1["sheet_resistance_ohm_per_sq"] == 0.125
    assert {d["name"] for d in payload["dielectrics"]} >= {"pmd", "ild2", "ild6"}
    assert payload["substrate"]["z0_um"] < 0.0
    assert payload["substrate"]["resistivity_ohm_cm"] > 0.0


def test_cli_json_payload_for_gf180mcu(tmp_path, capsys):
    """Acceptance criterion: `klt pdk stackup --pdk gf180mcuD --format json`
    succeeds and reports a complete conductor + dielectric stack (issue
    #1616)."""
    root = tmp_path / "install"
    _make_install(root, "gf180mcuD")

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            "gf180mcuD",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["pdk"] == "gf180mcuD"
    assert payload["family"] == "gf180mcu"
    assert payload["curated_source"]["references"]
    met1 = next(c for c in payload["conductors"] if c["name"] == "met1")
    assert met1["gds_layer"] == "34/0"
    assert met1["z0_um"] == 1.23
    assert "li1" not in {c["name"] for c in payload["conductors"]}
    assert {d["name"] for d in payload["dielectrics"]} == {
        "pmd",
        "ild2",
        "ild3",
        "ild4",
        "ild5",
        "ild6",
    }
    assert payload["substrate"]["z0_um"] < 0.0
    assert payload["substrate"]["resistivity_ohm_cm"] > 0.0


def test_cli_corner_flag_is_threaded_through(tmp_path, capsys):
    root = tmp_path / "install"
    _sky130_install(root)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--corner",
            "max",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    met1 = next(c for c in payload["conductors"] if c["name"] == "met1")
    assert met1["sheet_resistance_ohm_per_sq"] == 0.145


def test_cli_text_renders_both_tables(tmp_path, capsys):
    root = tmp_path / "install"
    _sky130_install(root)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root)])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "pdk: sky130A (sky130)" in out
    assert "met1" in out
    assert "epsilon_r" in out
    assert "3.9" in out
    assert "curated fields" in out


def test_cli_uncurated_variant_emits_the_error_envelope(tmp_path, capsys):
    root = tmp_path / "install"
    _make_install(root, "ihp-sg13g2")

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "pdk stackup"
    assert "no curated stackup" in error["error"]["message"]


def test_cli_no_install_emits_the_error_envelope(tmp_path, capsys):
    exit_code = main(
        ["pdk", "stackup", "--pdk-root", str(tmp_path / "nope"), "--format", "json"]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == "pdk stackup"


# --------------------------------------------------------------------------- #
# 3b. CLI surface for the variant split (issue #10063)
# --------------------------------------------------------------------------- #


def test_cli_json_payload_for_sky130b(tmp_path, capsys):
    """Acceptance criterion: `klt pdk stackup --pdk sky130B` reports the
    0.565 um ReRAM via1 and met2-met5 lifted 0.295 um, in a stack that is
    still contiguous."""
    root = tmp_path / "install"
    _sky130_ab_install(root)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            "sky130B",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["pdk"] == "sky130B"
    assert payload["family"] == "sky130"
    assert payload["thickness_source"] == "curated"
    assert payload["curated_source"]["references"]
    assert "sky130B/libs.tech/magic/sky130B.tech" in " ".join(
        payload["curated_source"]["references"]
    )
    assert len(payload["conductors"]) == 11
    via = next(c for c in payload["conductors"] if c["name"] == "via")
    assert via["thickness_um"] == 0.565
    assert via["z1_um"] == pytest.approx(2.3011)
    met5 = next(c for c in payload["conductors"] if c["name"] == "met5")
    assert met5["z0_um"] == pytest.approx(5.6661)
    passivation = next(d for d in payload["dielectrics"] if d["name"] == "passivation")
    assert passivation["z0_um"] == pytest.approx(5.6661)
    assert passivation["z1_um"] == pytest.approx(7.5261)
    _assert_curated_stack_is_contiguous(payload)


@pytest.mark.parametrize(
    ("variant", "conductor_count", "top", "top_gds", "top_lef"),
    [
        ("gf180mcuA", 5, "met3", "42/0", 3.035),
        ("gf180mcuB", 7, "met4", "46/0", 1.19),
        ("gf180mcuC", 9, "met5", "81/0", 0.99),
        ("gf180mcuD", 9, "met5", "81/0", 1.19),
    ],
)
def test_cli_json_payload_for_each_gf180mcu_variant(
    tmp_path, capsys, variant, conductor_count, top, top_gds, top_lef
):
    """Acceptance criterion: `klt pdk stackup` for each gf180mcu variant
    emits that variant's true metal count, GDS mapping and both
    top-metal thickness readings."""
    root = tmp_path / "install"
    _gf180mcu_variant_install(root, variant)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            variant,
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["pdk"] == variant
    assert payload["family"] == "gf180mcu"
    references = " ".join(payload["curated_source"]["references"])
    assert "libs.tech/magic/" in references
    if variant != "gf180mcuD":
        # gf180mcuD's table is the family default and keeps its `<variant>`
        # placeholder; the variant-specific tables name their own file.
        assert f"{variant}/libs.tech/magic/{variant}.tech" in references
    conductors = payload["conductors"]
    assert len(conductors) == conductor_count
    assert [c["gds_layer"] for c in conductors] == [
        _GF180MCU_GDS[name]
        for name in _expected_gf180mcu_names((conductor_count + 1) // 2)
    ]
    top_entry = conductors[-1]
    assert top_entry["name"] == top
    assert top_entry["gds_layer"] == top_gds
    assert top_entry["curated_thickness_um"] == _top_curated_thickness(variant, top)
    assert top_entry["lef_thickness_um"] == top_lef
    assert top_entry["thickness_source"] == "curated"
    assert any(
        f"{top}: tech LEF THICKNESS {top_lef:g} um differs" in w
        for w in payload["warnings"]
    )
    _assert_curated_stack_is_contiguous(payload)


def test_cli_explicit_pdk_overrides_env_pdk(tmp_path, capsys, monkeypatch):
    root = tmp_path / "install"
    for variant in ("gf180mcuA", "gf180mcuD"):
        _gf180mcu_variant_install(root, variant)
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.setenv("PDK", "gf180mcuA")

    assert main(["pdk", "stackup", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["pdk"] == "gf180mcuA"

    exit_code = main(["pdk", "stackup", "--pdk", "gf180mcuD", "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuD"
    assert len(payload["conductors"]) == 9


def test_cli_omitted_selector_defaults_to_the_first_sorted_gf180mcu_variant(
    tmp_path, capsys, monkeypatch
):
    root = tmp_path / "install"
    for variant in _GF180MCU_VARIANTS:
        _gf180mcu_variant_install(root, variant)
    monkeypatch.setenv("PDK_ROOT", str(root))

    exit_code = main(["pdk", "stackup", "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuA"
    assert len(payload["conductors"]) == 5
    assert payload["conductors"][-1]["lef_thickness_um"] == 3.035
    assert all(
        source["tech_lef"].startswith(str(root / "gf180mcuA"))
        for source in payload["sources"]
    )


def test_cli_explicit_pdk_root_restricts_discovery(tmp_path, capsys, monkeypatch):
    other = tmp_path / "other"
    _sky130_install(other)
    root = tmp_path / "install"
    _gf180mcu_variant_install(root, "gf180mcuC")
    monkeypatch.setenv("PDK_ROOT", str(other))

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuC"
    assert payload["root"] == str(root)


@pytest.mark.parametrize(
    ("selector", "installed"),
    [("sky130", "sky130B"), ("gf180mcu", "gf180mcuD")],
)
def test_cli_bare_selector_without_an_exact_install_emits_the_error_envelope(
    tmp_path, capsys, selector, installed
):
    """A bare family-name selector is an install name, not an alias: against
    a pinned root holding only suffixed variants it is the usual
    `PdkNotFoundError` envelope (exit 1), never a guessed variant."""
    root = tmp_path / "install"
    _make_install(root, installed)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            selector,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "pdk stackup"
    assert f"variant '{selector}'" in error["error"]["message"]


@pytest.mark.parametrize("selector", ["sky130", "gf180mcu"])
def test_cli_exact_bare_named_install_resolves(tmp_path, capsys, selector):
    root = tmp_path / "install"
    _make_install(root, selector)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == selector
    assert payload["family"] == selector
    assert len(payload["conductors"]) == (11 if selector == "sky130" else 9)


def test_cli_text_renders_sky130b(tmp_path, capsys):
    root = tmp_path / "install"
    _sky130_ab_install(root)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--pdk", "sky130B"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "pdk: sky130B (sky130)" in out
    via_line = next(line for line in out.splitlines() if line.startswith("via "))
    assert "0.565" in via_line
    assert "5.6661" in out  # met5's shifted z0
    assert "7.5261" in out  # ... and the shifted passivation top


def test_cli_rejects_an_unknown_thickness_source(tmp_path):
    root = tmp_path / "install"
    _sky130_install(root)

    with pytest.raises(SystemExit) as excinfo:
        main(["pdk", "stackup", "--pdk-root", str(root), "--thickness", "magic"])

    assert excinfo.value.code == 2  # argparse usage error, per json-contract.md


# --------------------------------------------------------------------------- #
# The additive `lef_header` field this command needed
# --------------------------------------------------------------------------- #


def test_lef_header_reads_per_cut_resistance_without_confusing_rpersq():
    header = parse_lef_header(_sky130_layers("nom"))
    layers = {layer["name"]: layer for layer in header["layers"]}

    assert layers["via"]["resistance_ohms"] == 4.50
    assert layers["via"]["resistance_rpersq"] is None
    assert layers["met1"]["resistance_rpersq"] == 0.125
    assert layers["met1"]["resistance_ohms"] is None
    assert layers["nwell"]["resistance_ohms"] is None
