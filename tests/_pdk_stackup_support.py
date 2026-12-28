"""Shared fixtures for the ``tests/test_pdk_stackup*.py`` modules (issue #10063 split).

Fabricated hermetic installs (sky130A/B and the gf180mcu variants, the same
pattern as ``tests/test_pdk.py``) and the published-source reference data --
magic ``height`` stanzas, the calma GDS layer map, ``defaultareacap``
coefficients -- that more than one module reads. Nothing here is a test.
"""

from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install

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


#: LEF/GDS layer name -> the magic type name, the inverse of
#: ``_GF180MCU_MAGIC_TO_LAYER``.
_GF180MCU_LAYER_TO_MAGIC = {
    layer: magic for magic, layer in _GF180MCU_MAGIC_TO_LAYER.items()
}


def _top_curated_thickness(variant, top_name):
    facts = _GF180MCU_VARIANTS[variant]
    return facts["stanza"][_GF180MCU_LAYER_TO_MAGIC[top_name]][1]
