"""Curated ASAP7 BEOL stack-up table for ``klt pdk stackup`` (issue #10062).

ASAP7 is a *predictive* PDK: its BEOL is stated by its authors' papers rather
than by an install file, and the pinned upstream tree -- the ``asap7``
superproject of ``The-OpenROAD-Project`` at commit
``d24f8b857ff74cf5b21ab18a7e1b11a3954c449b``, which records
``asap7_pdk_r1p7`` at ``58d72c9d291e186a77468586ab0c43d8a21eda6a`` and
``asap7sc7p5t_28`` at ``f970bd3c3292b79ae4d022a3ec80533534614066``, the two
checkouts ``scripts/assemble-asap7-pdk-root.py`` consumes -- ships the first
of them. Every path below is relative to that commit's tree.

The data half of :mod:`klayout_tools.pdk_stackup`, which imports this table
and owns all logic. Pure data: nothing is imported from :mod:`klayout_tools`
here. The sky130/gf180mcu tables live in
:mod:`klayout_tools.pdk_stackup_sky130` and
:mod:`klayout_tools.pdk_stackup_gf180mcu`, the IHP ones in
:mod:`klayout_tools.pdk_stackup_ihp`.
"""

from __future__ import annotations

from typing import Any

#: ASAP7 predictive 7 nm FinFET BEOL stack-up, M1 through M9 (issue #10062).
#:
#: **Thickness source** -- ``asap7_pdk_r1p7/docs/mej_paper_asap7.pdf`` (L. T.
#: Clark et al., "ASAP7: A 7-nm FinFET predictive process design kit",
#: Microelectronics Journal 53 (2016) 105-115, shipped in the PDK tree):
#: "Metal and via aspect ratios follow [13] at 2:1" (section 4.4) over the
#: widths of its Table 1, so every metal is twice its minimum width:
#:
#:     M1-M3   18 nm wide -> 36 nm thick     (pitch 36 nm)
#:     M4, M5  24 nm wide -> 48 nm thick     (pitch 48 nm)
#:     M6, M7  32 nm wide -> 64 nm thick     (pitch 64 nm)
#:     M8, M9  40 nm wide -> 80 nm thick     (pitch 80 nm)
#:
#: **Isolator (via) height source** -- V. Vashishtha, A. Dosi, L. Masand and
#: L. T. Clark, "Design technology co-optimization of back end of line design
#: rules for a 7 nm predictive process design kit", IEEE ISQED 2017, pp.
#: 149-154, Table II: "1.1x IMD/via heights". Read as 1.1x the thickness of
#: the metal a via lands on -- which is also the paper's own via grouping,
#: V1-V3 / V4-V5 / V6-V7 / V8 -- so a via is 39.6 / 52.8 / 70.4 / 88 nm tall.
#: The reading is fixed by the MEJ paper's "via aspect ratios ... at 2:1":
#: 1.1 x 36 nm / 18 nm = 2.2:1 agrees with it, whereas the alternative (1.1x
#: the via's own width) would make every via 1.1:1. The effective plug
#: resistivity the Table II via resistances then imply, ``R * A / h``, is
#: 14.1 / 12.9 / 11.9 / 11.5 uohm-cm for 18 / 24 / 32 / 40 nm plugs --
#: monotone and a factor 3-4 above the metal values below -- against
#: 28.1 / 25.7 / 23.9 / 22.9 uohm-cm on the other reading (re-derived in
#: ``tests/test_pdk_stackup_asap7.py``).
#:
#: The ISQED paper is not open access and is not shipped in the PDK tree; its
#: Table II values are transcribed as quoted in issue #10062, and each one is
#: marked below with the open artifact that independently states it, where one
#: exists.
#:
#: **Resistance source** -- the same Table II: sheet resistance 1.20 / 0.77 /
#: 0.50 / 0.36 ohm/sq for M1-M3 / M4-M5 / M6-M7 / M8-M9, i.e. an effective
#: Cu resistivity ``R_s * t`` of 4.32 / 3.70 / 3.20 / 2.88 uohm-cm -- above
#: bulk Cu's 1.68 and falling with line width, the size-effect trend the MEJ
#: paper assumes ("The Cu resistivity tracks with the grain sizes"). Via
#: resistance 17.2 / 11.8 / 8.2 / 6.3 ohm for V1-V3 / V4-V5 / V6-V7 / V8,
#: corroborated exactly by OpenROAD-flow-scripts'
#: ``flow/platforms/asap7/setRC.tcl`` at
#: ``bf9f1d2b54e0a34cd87dc9c09b47aa2719a8d15b``
#: (``-via V1 .. V3 -resistance 1.72E-02``, ``V4 .. V5 1.18E-02``, ``V6 ..
#: V7 8.20E-03``, ``V8 .. V9 6.30E-03`` kOhm). That file's *wire*
#: resistances imply other sheet resistances for M2-M9 (``M2``: 2.97127E-02
#: kOhm/um x 18 nm = 0.535 ohm/sq against Table II's 1.20); they are
#: OpenROAD's extraction-derived flow values, not the PDK's published table,
#: and are recorded here only as the discrepancy they are. These figures are
#: the table's ``curated_resistance``: the 1x tech LEF states no resistance
#: at all, so ``stackup()`` always reports them for asap7.
#:
#: **Permittivity source** -- the same Table II: low-k ILD ``epsilon_r =
#: 2.9``. Stated by no other open artifact examined; uncorroborated, and
#: recorded as such rather than dressed up.
#:
#: **Material source** -- MEJ paper section 4.4: "self-forming barriers (SFB)
#: with Cu interconnects ... a 1.5 nm TaN barrier layer with Ru liner (seed
#: layer)". Both metals and vias are copper.
#:
#: **GDS layer/datatype source** --
#: ``asap7_pdk_r1p7/cdslib/asap7_TechLib_10/asap7_fromAPR.layermap``, a
#: symlink to ``asap7_fromAPR_08b.layermap`` (BSD-3-Clause) -- the map
#: ``scripts/assemble-asap7-pdk-root.py`` stages -- cross-checked against
#: ``asap7_TechLib_08.layermap`` in the same directory (``M1 drawing 19 0``,
#: ...). Both agree: M1 19, V1 21, M2 20, V2 25, M3 30, V3 35, M4 40, V4 45,
#: M5 50, V5 55, M6 60, V6 65, M7 70, V7 75, M8 80, V8 85, M9 90, V9 95,
#: all datatype 0.
#:
#: **Tech-LEF layer names** -- ``asap7sc7p5t_28/techlef_misc/
#: asap7_tech_1x_201209.lef`` (BSD-3-Clause; OpenROAD-flow-scripts ships the
#: same text plus its `IMPLANT` layer declarations as
#: ``flow/platforms/asap7/lef/asap7_tech_1x_201209.lef``): the ``lef_layer``
#: values below, exactly. It is pure geometry -- it states no ``THICKNESS``,
#: ``RESISTANCE`` or ``CAPACITANCE`` on any layer -- so for asap7 the live
#: overlay contributes nothing and every reported number is curated.
#:
#: **Elevation origin** -- no open ASAP7 source states the pre-metal + MOL
#: height (``LISD``, ``LIG``, ``V0``) between the silicon surface and M1, so
#: z = 0 here is the *bottom of M1*, the top of the pre-metal dielectric: the
#: lowest interface the papers place. Every elevation is therefore exact
#: relative to every other one and unquantified relative to the true silicon
#: surface -- recorded, not guessed, and the reason the ``substrate`` entry's
#: ``z0_um`` (wafer thickness) and ``resistivity_ohm_cm`` (doping) are
#: ``null``: no open source states either.
#:
#: **Deliberately out of scope** -- ``V9`` and ``Pad``. Table 1 lists via
#: widths only through ``VIA8``, and the LEF's default ``VIA9Pad`` draws
#: ``V9`` 0.1 um square where ``VIA89`` draws ``V8`` 0.04 um, so no aspect
#: ratio can be applied to either level. Likewise no passivation thickness
#: over M9 is published, so the top slab stops at M9's top.
ASAP7_STACKUP: dict[str, Any] = {
    "family": "asap7",
    "description": "ASAP7 predictive 7 nm FinFET BEOL stack-up (M1 through M9)",
    "variant_prefixes": ("asap7",),
    "references": [
        "The-OpenROAD-Project/asap7 d24f8b85 submodule asap7_pdk_r1p7 ="
        " 58d72c9d, docs/mej_paper_asap7.pdf -- Clark et al., Microelectronics"
        " Journal 53 (2016) 105-115: Table 1 widths, section 4.4 aspect ratios"
        " (thickness) and Cu/TaN/Ru materials",
        "Vashishtha, Dosi, Masand, Clark, ISQED 2017 pp. 149-154 Table II --"
        " 1.1x IMD/via heights (isolator thickness), low-k ILD epsilon_r ="
        " 2.9 (permittivity), sheet and via resistances; transcribed as"
        " quoted in issue #10062 (not open access)",
        "OpenROAD-flow-scripts bf9f1d2b flow/platforms/asap7/setRC.tcl -- via"
        " resistances 17.2 / 11.8 / 8.2 / 6.3 ohm (corroboration)",
        "asap7_pdk_r1p7 58d72c9d cdslib/asap7_TechLib_10/"
        "asap7_fromAPR_08b.layermap -- GDS layer/datatype per routing and"
        " cut layer",
        "The-OpenROAD-Project/asap7 d24f8b85 submodule asap7sc7p5t_28 ="
        " f970bd3c, techlef_misc/asap7_tech_1x_201209.lef -- layer names"
        " (states no thickness or resistance)",
    ],
    "substrate": {
        "name": "substrate",
        "material": "silicon",
        "z0_um": None,
        "z1_um": 0.0,
        "resistivity_ohm_cm": None,
        "permittivity": 11.9,
        "loss_tangent": None,
        "source": (
            "material: silicon -- a bulk FinFET process (the MEJ paper's Fig."
            " 3 shows the STI defining fins and sub-fins). permittivity: 11.9,"
            " the relative permittivity of crystalline silicon at 300 K"
            " (textbook value, not asap7-specific). resistivity_ohm_cm:"
            " null -- neither ASAP7 paper nor the PDK tree states a substrate"
            " doping or resistivity; no typical value is substituted (compare"
            " the sky130/gf180mcu entries, which label a textbook figure as"
            " such), so `klt extract`'s spreading-resistance estimate reports"
            " no resistance for asap7 rather than one built on a guess."
            " z0_um: null -- the wafer thickness is likewise unstated, and the"
            " SEMI M1 figure the sky130/gf180mcu entries assume for a 200 mm"
            " wafer is not transferred to a predictive 7 nm node. z1_um = 0"
            " is this table's elevation origin: the bottom of M1, the top of"
            " the pre-metal dielectric -- NOT the silicon surface, because"
            " the PMD + MOL height between them is unpublished; the substrate"
            " is modelled as ending at the lowest published interface, and"
            " the offset to the real surface is unquantified, not zero."
            " loss_tangent: null, not stated"
        ),
    },
    # (name, kind, lef_layer, gds_layer, material, z0_um, thickness_um)
    #
    # z = 0 is the bottom of M1; each via is 1.1x the thickness of the metal
    # it lands on and fills the isolator up to the next metal's bottom, so
    # the stack is gap-free by construction (asserted in
    # tests/test_pdk_stackup_asap7.py).
    "conductors": [
        ("M1", "conductor", "M1", "19/0", "copper", 0.0, 0.036),
        ("V1", "via", "V1", "21/0", "copper", 0.036, 0.0396),
        ("M2", "conductor", "M2", "20/0", "copper", 0.0756, 0.036),
        ("V2", "via", "V2", "25/0", "copper", 0.1116, 0.0396),
        ("M3", "conductor", "M3", "30/0", "copper", 0.1512, 0.036),
        ("V3", "via", "V3", "35/0", "copper", 0.1872, 0.0396),
        ("M4", "conductor", "M4", "40/0", "copper", 0.2268, 0.048),
        ("V4", "via", "V4", "45/0", "copper", 0.2748, 0.0528),
        ("M5", "conductor", "M5", "50/0", "copper", 0.3276, 0.048),
        ("V5", "via", "V5", "55/0", "copper", 0.3756, 0.0528),
        ("M6", "conductor", "M6", "60/0", "copper", 0.4284, 0.064),
        ("V6", "via", "V6", "65/0", "copper", 0.4924, 0.0704),
        ("M7", "conductor", "M7", "70/0", "copper", 0.5628, 0.064),
        ("V7", "via", "V7", "75/0", "copper", 0.6268, 0.0704),
        ("M8", "conductor", "M8", "80/0", "copper", 0.6972, 0.08),
        ("V8", "via", "V8", "85/0", "copper", 0.7772, 0.088),
        ("M9", "conductor", "M9", "90/0", "copper", 0.8652, 0.08),
    ],
    # (name, material, z0_um, z1_um, permittivity, note)
    #
    # A contiguous z partition from the bottom of M1 to the top of M9; slab
    # `ildN` spans M(N-1) plus the via above it, so every conductor is
    # embedded in exactly one slab (same invariant as the other families).
    "dielectrics": [
        (
            "ild2",
            "low-k dielectric",
            0.0,
            0.0756,
            2.9,
            "z = 0 is the bottom of M1, the top of the pre-metal dielectric,"
            " not the silicon surface: no open ASAP7 source states the PMD +"
            " MOL height, so the lowest published interface is the origin and"
            " there is no `pmd` slab",
        ),
        ("ild3", "low-k dielectric", 0.0756, 0.1512, 2.9, None),
        ("ild4", "low-k dielectric", 0.1512, 0.2268, 2.9, None),
        ("ild5", "low-k dielectric", 0.2268, 0.3276, 2.9, None),
        ("ild6", "low-k dielectric", 0.3276, 0.4284, 2.9, None),
        ("ild7", "low-k dielectric", 0.4284, 0.5628, 2.9, None),
        ("ild8", "low-k dielectric", 0.5628, 0.6972, 2.9, None),
        ("ild9", "low-k dielectric", 0.6972, 0.8652, 2.9, None),
        (
            "ild10",
            "low-k dielectric",
            0.8652,
            0.9452,
            2.9,
            "spans only the M9 level (0.8652-0.9452): no open ASAP7 source"
            " states a passivation thickness over M9, and this module never"
            " invents an unstated elevation",
        ),
    ],
    # Curated published resistance, keyed by LEF layer (ISQED 2017 Table II).
    # The 1x tech LEF states none, so `stackup()` reports these.
    "curated_resistance": {
        "M1": {"sheet_resistance_ohm_per_sq": 1.20},
        "M2": {"sheet_resistance_ohm_per_sq": 1.20},
        "M3": {"sheet_resistance_ohm_per_sq": 1.20},
        "M4": {"sheet_resistance_ohm_per_sq": 0.77},
        "M5": {"sheet_resistance_ohm_per_sq": 0.77},
        "M6": {"sheet_resistance_ohm_per_sq": 0.50},
        "M7": {"sheet_resistance_ohm_per_sq": 0.50},
        "M8": {"sheet_resistance_ohm_per_sq": 0.36},
        "M9": {"sheet_resistance_ohm_per_sq": 0.36},
        "V1": {"via_resistance_ohm": 17.2},
        "V2": {"via_resistance_ohm": 17.2},
        "V3": {"via_resistance_ohm": 17.2},
        "V4": {"via_resistance_ohm": 11.8},
        "V5": {"via_resistance_ohm": 11.8},
        "V6": {"via_resistance_ohm": 8.2},
        "V7": {"via_resistance_ohm": 8.2},
        "V8": {"via_resistance_ohm": 6.3},
    },
}
